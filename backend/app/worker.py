"""Background worker: runs queued jobs side by side, one job per project.

Planning, editing by prompt, music briefs and TTS are network-bound chat
calls, so several of them run at once (``SAV_JOB_THREADS``). What the phone
server cannot take several of is video generation: every clip request goes
through :class:`VideoGate`, whose size is the admin's "max video workers"
setting (default 1), and ffmpeg composing runs one at a time.

Preview jobs ("render sementara": compose the clips that are ready so far)
have their own lane so they never wait behind a long render.

On start, jobs left ``running`` by a previous process are queued again; the
engine skips finished scenes, so they resume instead of starting over.
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time

from app.engine import Engine, JobCanceled, JobFailed
from app.pipeline.media import MediaError
from app.pipeline.planner import PlanError
from app.providers import ProviderError
from app.publishing.youtube import YouTubeError
from app.repo import Repo

log = logging.getLogger("sav.worker")
IDLE_SECONDS = 2.0
JOB_THREADS = max(1, int(os.environ.get("SAV_JOB_THREADS", "6")))
class Worker:
    def __init__(self, repo: Repo, engine: Engine, threads: int = JOB_THREADS):
        self.repo = repo
        self.engine = engine
        self.threads = threads
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._running: dict[int, int] = {}  # job id → project id
        self._thread: threading.Thread | None = None
        self._preview_thread: threading.Thread | None = None

    def start(self) -> None:
        resumed = self.repo.requeue_interrupted()
        if resumed:
            log.info("resuming %s interrupted job(s)", resumed)
        self._thread = threading.Thread(target=self._dispatch, name="sav-worker", daemon=True)
        self._thread.start()
        self._preview_thread = threading.Thread(target=self._preview_loop, name="sav-worker-preview", daemon=True)
        self._preview_thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def notify(self) -> None:
        self._wake.set()

    def _next_job(self) -> dict | None:
        """Oldest queued main-lane job whose project has no job running here."""
        with self._lock:
            if len(self._running) >= self.threads:
                return None
            busy = set(self._running.values())
        return next((j for j in self.repo.queued_jobs() if j["project_id"] not in busy), None)

    def _dispatch(self) -> None:
        while not self._stop.is_set():
            job = self._next_job()
            if job is None:
                self._wake.wait(IDLE_SECONDS)
                self._wake.clear()
                continue
            self.repo.update_job(job["id"], status="running", message="Mulai…")  # claimed: never picked twice
            with self._lock:
                self._running[job["id"]] = job["project_id"]
            threading.Thread(target=self._run_and_release, args=(job,), name=f"sav-job-{job['id']}",
                             daemon=True).start()

    def _run_and_release(self, job: dict) -> None:
        try:
            self.run_one(job)
            self._clean_deleted(job)
        finally:
            with self._lock:
                self._running.pop(job["id"], None)
            self._wake.set()

    def _clean_deleted(self, job: dict) -> None:
        """A job that was still running when its project was deleted may have
        written files afterwards: they go too."""
        if job.get("project_id") and not self.repo.project_exists(job["project_id"]):
            shutil.rmtree(self.engine.settings.projects_dir / str(job["project_id"]), ignore_errors=True)

    def _preview_loop(self) -> None:
        while not self._stop.is_set():
            job = self.repo.next_queued_job(preview=True)
            if job is None:
                time.sleep(1.0)
                continue
            self.run_one(job)
            self._clean_deleted(job)

    def run_one(self, job: dict) -> None:
        self.repo.update_job(job["id"], status="running", message="Mulai…")
        try:
            result = self.engine.run(job)
        except JobCanceled:
            self.repo.update_job(job["id"], status="canceled", message="Dibatalkan")
            return
        except (JobFailed, PlanError, ProviderError, MediaError, YouTubeError, ValueError) as exc:
            message = getattr(exc, "message", None) or str(exc) or type(exc).__name__
            self.repo.update_job(job["id"], status="failed", message=message[:500])
            return
        except Exception:  # noqa: BLE001 — never let one job kill the worker
            log.exception("job %s crashed", job["id"])
            self.repo.update_job(job["id"], status="failed", message="Kesalahan internal (lihat log server)")
            return
        current = self.repo.job(job["id"]) or {}
        merged = {**(current.get("result") or {}), **(result or {})}
        self.repo.update_job(job["id"], status="succeeded", progress=1.0, message="Selesai", result=merged)
