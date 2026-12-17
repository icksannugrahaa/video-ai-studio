"""Prompt inspiration from a reference video (upload or platform link).

The work (download, frames, transcription, two model calls) takes one to a few
minutes, longer than a proxy in front of the app keeps a silent request open,
so it runs in a background thread and the UI polls the task. Tasks live in
memory only: they cost no clip credits and a restart just asks the user to try
again. The video and its frames are deleted when the task ends.
"""

from __future__ import annotations

import logging
import shutil
import threading
import time
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from app.api.deps import current_user, services
from app.pipeline import inspire
from app.providers import ProviderError

log = logging.getLogger(__name__)
router = APIRouter()

TASK_TTL = 3600  # finished tasks are kept this long for the UI to read
UPLOAD_CHUNK = 1024 * 1024


class Tasks:
    """In-memory inspiration tasks, scoped by user. One analysis runs at a time
    (the server may be a phone); the others wait their turn."""

    def __init__(self):
        self.lock = threading.Lock()
        self.items: dict[str, dict] = {}
        self.turn = threading.Semaphore(1)

    def create(self, user_id: int) -> dict:
        with self.lock:
            cutoff = time.time() - TASK_TTL
            for key in [k for k, v in self.items.items() if v["status"] in ("done", "failed") and v["updated"] < cutoff]:
                del self.items[key]
            if any(v["user_id"] == user_id and v["status"] in ("queued", "running") for v in self.items.values()):
                raise HTTPException(409, "masih ada analisis video yang berjalan")
            task = {"id": uuid.uuid4().hex, "user_id": user_id, "status": "queued", "progress": 0.0,
                    "message": "Menunggu antrean…", "result": None, "error": "", "updated": time.time()}
            self.items[task["id"]] = task
            return dict(task)

    def update(self, task_id: str, **fields) -> None:
        with self.lock:
            if task_id in self.items:
                self.items[task_id].update(fields, updated=time.time())

    def get(self, user_id: int, task_id: str) -> dict | None:
        with self.lock:
            task = self.items.get(task_id)
            return dict(task) if task and task["user_id"] == user_id else None


def _public(task: dict) -> dict:
    return {k: task[k] for k in ("id", "status", "progress", "message", "result", "error")}


def _profile(svc, user: dict, profile_id: int | None) -> dict:
    if profile_id is not None:
        profile = svc.repo.profile(user["id"], profile_id)
        if not profile:
            raise HTTPException(400, "profil tidak ditemukan")
    else:
        profile = next((p for p in svc.repo.profiles(user["id"]) if p.get("chat_model")), None)
    if not profile or not profile.get("chat_model"):
        raise HTTPException(400, "profil provider / model chat belum diatur")
    return profile


def _work_root(svc) -> Path:
    return svc.settings.data_dir / "inspire"


def _clear_stale(root: Path) -> None:
    """Folders left by a task that a restart cut short."""
    if not root.is_dir():
        return
    cutoff = time.time() - TASK_TTL
    for item in root.iterdir():
        try:
            if item.is_dir() and item.stat().st_mtime < cutoff:
                shutil.rmtree(item, ignore_errors=True)
        except OSError:
            continue


async def _save_upload(file: UploadFile, dst_dir: Path) -> Path:
    ext = Path(file.filename or "").suffix.lower()
    if ext not in inspire.VIDEO_EXTS:
        raise HTTPException(400, f"format video harus salah satu dari {', '.join(sorted(inspire.VIDEO_EXTS))}")
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / f"upload{ext}"
    size = 0
    with dst.open("wb") as out:  # streamed to disk: a 200 MB video must not sit in a phone's memory
        while chunk := await file.read(UPLOAD_CHUNK):
            size += len(chunk)
            if size > inspire.MAX_VIDEO_BYTES:
                out.close()
                shutil.rmtree(dst_dir, ignore_errors=True)
                raise HTTPException(413, f"file video maksimal {inspire.MAX_VIDEO_BYTES // (1024 * 1024)} MB")
            out.write(chunk)
    if not size:
        shutil.rmtree(dst_dir, ignore_errors=True)
        raise HTTPException(400, "file video kosong")
    return dst


def _run_task(tasks: Tasks, svc, task_id: str, profile: dict, work: Path, *, url: str, video: Path | None,
              hint: str, language: str, seconds: int) -> None:
    def progress(fraction: float, message: str) -> None:
        tasks.update(task_id, progress=round(fraction, 2), message=message)

    try:
        with tasks.turn:
            tasks.update(task_id, status="running", progress=0.05, message="Memulai…")
            meta: dict = {}
            if video is None:
                progress(0.1, "Mengunduh video…")
                video, meta = inspire.download(url, work / "download")
            client = svc.client_factory(profile["base_url"], svc.box.decrypt(profile["api_key_enc"]))
            if hasattr(client, "http"):
                client.chat_timeout = 300
            result = inspire.run(client, profile, video, work, meta=meta, hint=hint, language=language,
                                 seconds=seconds, progress=progress)
            tasks.update(task_id, status="done", progress=1.0, message="Selesai", result=result)
    except inspire.InspireError as exc:
        tasks.update(task_id, status="failed", message="Gagal", error=str(exc))
    except ProviderError as exc:
        tasks.update(task_id, status="failed", message="Gagal", error=exc.message)
    except Exception as exc:  # never a traceback to the client
        log.exception("inspiration task failed", exc_info=exc)
        tasks.update(task_id, status="failed", message="Gagal", error="kesalahan internal saat menganalisis video")
    finally:
        shutil.rmtree(work, ignore_errors=True)


@router.post("/inspire")
async def start_inspiration(request: Request, url: str = Form(default="", max_length=2000),
                            file: UploadFile | None = File(default=None),
                            profile_id: int | None = Form(default=None), hint: str = Form(default="", max_length=1000),
                            language: str = Form(default="id-ID", max_length=20),
                            target_seconds: int = Form(default=30, ge=5, le=3600),
                            user: dict = Depends(current_user), svc=Depends(services)):
    """Start analysing a reference video: a multipart ``file`` or a platform ``url``."""
    url = url.strip()
    if not url and not file:
        raise HTTPException(400, "isi tautan video atau upload file video")
    profile = _profile(svc, user, profile_id)
    if url and not file:
        try:
            inspire.check_url(url)
        except inspire.InspireError as exc:
            raise HTTPException(400, str(exc)) from exc
    tasks: Tasks = request.app.state.inspire
    root = _work_root(svc)
    _clear_stale(root)
    task = tasks.create(user["id"])
    work = root / task["id"]
    try:
        video = await _save_upload(file, work) if file else None
    except HTTPException:
        tasks.update(task["id"], status="failed", message="Gagal", error="upload ditolak")
        raise
    thread = threading.Thread(target=_run_task, name=f"inspire-{task['id'][:8]}", daemon=True,
                              args=(tasks, svc, task["id"], profile, work),
                              kwargs={"url": url, "video": video, "hint": hint.strip(), "language": language,
                                      "seconds": int(target_seconds)})
    thread.start()
    return _public(tasks.get(user["id"], task["id"]) or task)


@router.get("/inspire/{task_id}")
def inspiration_status(task_id: str, request: Request, user: dict = Depends(current_user)):
    task = request.app.state.inspire.get(user["id"], task_id)
    if not task:
        raise HTTPException(404, "analisis tidak ditemukan (mungkin server baru dimulai ulang)")
    return _public(task)
