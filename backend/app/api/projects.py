"""Projects, storyboard scenes, jobs, music upload and output files."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app import backups
from app.api.deps import current_user, services
from app.pipeline import genres, media, planner, presets
from app.providers import ProviderError

router = APIRouter()
MUSIC_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
MUSIC_MAX_BYTES = 30 * 1024 * 1024
# a clip may be a retake: "_retake" (second take), "_retake2" … "_retake9" (third to tenth take)
_FILE_RE = re.compile(r"^((final|preview)\.(mp4|srt)|clips/scene_\d+_v\d+(_retake\d*)?\.mp4|music\.(mp3|wav|m4a|aac|ogg|flac))$")
_MEDIA_TYPES = {".srt": "text/plain; charset=utf-8", ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
                ".aac": "audio/aac", ".ogg": "audio/ogg", ".flac": "audio/flac"}


class Options(BaseModel):
    continuity: bool | None = None
    burn_subtitles: bool | None = None
    keep_clip_audio: bool | None = None
    music_volume: float | None = Field(default=None, ge=0, le=1)
    voice: str | None = Field(default=None, max_length=120)
    music_mode: str | None = Field(default=None, pattern="^(none|external|generate)$")
    music_prompt: str | None = Field(default=None, max_length=6000)
    music_style: str | None = Field(default=None, pattern="^(instrumental|song)$")
    lyrics: str | None = Field(default=None, max_length=6000)
    bible_character: str | None = Field(default=None, max_length=planner.CHARACTER_MAX)
    bible_world: str | None = Field(default=None, max_length=1200)
    bible_style: str | None = Field(default=None, max_length=600)
    bible_locations: str | None = Field(default=None, max_length=planner.LOCATIONS_MAX)
    genre: str | None = Field(default=None, pattern="^(" + "|".join([genres.DEFAULT, *genres.GENRES]) + ")$")
    episodes: int | None = Field(default=None, ge=0, le=planner.SERIES_MAX_EPISODES)
    transition: float | None = Field(default=None, ge=0, le=1.5)
    parallel_clips: bool | None = None
    auto_post_youtube: bool | None = None
    export_resolution: int | None = None
    enhance_video: bool | None = None
    reference_video: str | None = Field(default=None, max_length=6000)


class ProjectBody(BaseModel):
    title: str = Field(default="", max_length=120)
    prompt: str = Field(default="", max_length=8000)
    preset: str = "tiktok"
    target_seconds: int = Field(default=30, ge=5, le=3600)
    language: str = Field(default="id-ID", max_length=20)
    profile_id: int | None = None
    options: Options | None = None


class ProjectPatch(BaseModel):
    title: str | None = Field(default=None, max_length=120)
    prompt: str | None = Field(default=None, max_length=8000)
    preset: str | None = None
    target_seconds: int | None = Field(default=None, ge=5, le=3600)
    language: str | None = Field(default=None, max_length=20)
    profile_id: int | None = None
    options: Options | None = None


class SceneBody(BaseModel):
    visual_prompt: str = Field(min_length=1, max_length=2000)
    narration: str = Field(default="", max_length=2000)
    duration: float = Field(ge=1, le=30)
    continues: bool = False  # starts from the previous clip's last frame (same place & moment)
    location: str = Field(default="", max_length=planner.LOCATION_NAME_MAX)  # bible location the shot is set in


class ScenesBody(BaseModel):
    scenes: list[SceneBody] = Field(min_length=1, max_length=200)


class RenderBody(BaseModel):
    confirm: bool = False


class EditBody(BaseModel):
    instruction: str = Field(min_length=3, max_length=2000)


class ComposeBody(BaseModel):
    partial: bool = False  # preview.mp4 from the clips that are ready
    export_resolution: int | None = None
    enhance_video: bool | None = None


class MusicPromptBody(BaseModel):
    hint: str = Field(default="", max_length=500)


class PromptReviewBody(BaseModel):
    prompt: str = Field(min_length=1, max_length=8000)
    genre: str = Field(default="auto", max_length=40)
    preset: str = Field(default="tiktok", max_length=40)
    target_seconds: int = Field(default=30, ge=5, le=3600)
    language: str = Field(default="id-ID", max_length=20)
    profile_id: int | None = None


def _project(svc, user: dict, project_id: int) -> dict:
    project = svc.repo.project(user["id"], project_id)
    if not project:
        raise HTTPException(404, "project tidak ditemukan")
    return project


def _validate(svc, user: dict, data: dict) -> dict:
    if data.get("preset") is not None and data["preset"] not in presets.PRESETS:
        raise HTTPException(400, "preset tidak dikenal")
    if data.get("profile_id") is not None and not svc.repo.profile(user["id"], data["profile_id"]):
        raise HTTPException(400, "profil tidak ditemukan")
    if data.get("options") is not None:
        data["options"] = {k: v for k, v in data["options"].items() if v is not None}
        if "export_resolution" in data["options"] and data["options"]["export_resolution"] not in presets.EXPORT_RESOLUTIONS:
            raise HTTPException(400, f"resolusi ekspor tidak didukung (pilih {', '.join(str(r) for r in presets.EXPORT_RESOLUTIONS if r)})")
        if "transition" in data["options"]:
            data["options"]["transition_set"] = True  # the genre's default no longer applies
    return data


_SONG_SECONDS: dict[str, tuple[int, float]] = {}  # music file -> (mtime, audible seconds); the editor polls


def _song_seconds(root: Path, project: dict) -> float | None:
    """Where the song's last sound ends (the video ends there too); ``None``
    without a song file."""
    opts = project["options"]
    if not planner.is_song(opts) or not opts.get("music_file"):
        return None
    path = root / opts["music_file"]
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return None
    hit = _SONG_SECONDS.get(str(path))
    if hit and hit[0] == stamp:
        return hit[1]
    try:
        seconds = round(media.audible_end(path), 1)
    except (media.MediaError, OSError, ValueError):
        return None
    _SONG_SECONDS[str(path)] = (stamp, seconds)
    return seconds


def song_off_target(song_seconds: float | None, target_seconds: int) -> bool:
    """Whether the song is far from the length the user asked for. Seen live
    (project 19): a 60 s target kept a 44 s song made for the old 42 s target."""
    return bool(song_seconds) and abs(song_seconds - target_seconds) > max(3.0, 0.1 * target_seconds)


def _detail(svc, user: dict, project: dict) -> dict:
    scenes = svc.repo.scenes(project["id"])
    root = svc.settings.projects_dir / str(project["id"])
    files = [name for name in ("final.mp4", "final.srt", "preview.mp4", "preview.srt") if (root / name).exists()]
    active = svc.repo.active_job(project["id"])
    if active and active["status"] == "queued":
        active["queue_ahead"] = svc.repo.jobs_ahead(active["id"])
    clips_ready = sum(1 for s in scenes if s["clip_status"] == "done" and s["clip_version"] == s["version"])
    limit = _prompt_limit(svc, user, project)
    by_idx = sorted(scenes, key=lambda s: s["idx"])
    for scene, (full, essential) in zip(by_idx, planner.scene_prompt_sizes(project["options"], by_idx)):
        # What the render adds around the visual prompt, so the editor can count while typing.
        own = len(scene["visual_prompt"].strip())
        scene.update(prompt_overhead=full - own, prompt_min_overhead=essential - own)
    song_seconds = _song_seconds(root, project)
    profile = svc.repo.profile(user["id"], project["profile_id"]) if project.get("profile_id") else None
    publish_posts = svc.repo.social_posts_for_project(user["id"], project["id"])
    return {**project, "scenes": scenes, "files": files, "clips_ready": clips_ready, "prompt_limit": limit,
            "song_seconds": song_seconds, "music_model": (profile or {}).get("music_model") or "",
            "song_off_target": song_off_target(song_seconds, int(project["target_seconds"])),
            "active_job": active, "preview_job": svc.repo.latest_preview_job(project["id"]),
            "publish_posts": publish_posts,
            "stats": _stats(svc, user, project, scenes),
            "jobs": [j for j in svc.repo.jobs_for_project(user["id"], project["id"], limit=8)
                     if j["kind"] != "preview"][:5]}


def _prompt_limit(svc, user: dict, project: dict) -> int | None:
    """Longest clip prompt the project's video model accepts (``None``: no known cap)."""
    profile = svc.repo.profile(user["id"], project["profile_id"]) if project.get("profile_id") else None
    return planner.prompt_limit(profile["video_model"]) if profile else None


def _check_prompt_sizes(svc, user: dict, project: dict, scenes: list[dict]) -> None:
    """Refuse a storyboard whose clip prompt stays over the model cap even with every
    optional piece dropped: the video model would never start that clip."""
    limit = _prompt_limit(svc, user, project)
    if not limit:
        return
    indexed = [{**s, "idx": i} for i, s in enumerate(scenes)]
    for i, (_, essential) in enumerate(planner.scene_prompt_sizes(project["options"], indexed)):
        if essential > limit:
            raise HTTPException(400, f"Scene {i + 1}: prompt akhir {essential} karakter, model video maksimal "
                                     f"{limit} — persingkat prompt visual scene ini.")


def _stats(svc, user: dict, project: dict, scenes: list[dict]) -> dict:
    """Production summary for the "Ringkasan" card: time spent per job kind,
    clip generation times and the final video. Credits are tracked elsewhere."""
    jobs = svc.repo.jobs_for_project(user["id"], project["id"], limit=500)
    finished = [j for j in jobs if j["status"] in ("succeeded", "failed", "canceled")]
    by_kind: dict[str, dict] = {}
    for job in finished:
        entry = by_kind.setdefault(job["kind"], {"count": 0, "seconds": 0, "failed": 0})
        entry["count"] += 1
        entry["seconds"] += max(0, int(job["updated_at"]) - int(job["created_at"]))
        entry["failed"] += job["status"] != "succeeded"
    timed = [float(s["clip_gen_seconds"]) for s in scenes
             if s["clip_status"] == "done" and s["clip_version"] == s["version"] and s.get("clip_gen_seconds") is not None]
    last_final = next((j for j in jobs if j["status"] == "succeeded" and j["kind"] in ("render", "edit", "regenerate", "compose")
                       and "final.mp4" in ((j.get("result") or {}).get("files") or [])), None)
    return {
        "jobs": by_kind,
        "job_seconds": sum(e["seconds"] for e in by_kind.values()),
        "failed_jobs": sum(e["failed"] for e in by_kind.values()),
        "clips": {"count": len(timed), "total": round(sum(timed), 1),
                  "avg": round(sum(timed) / len(timed), 1) if timed else None,
                  "min": round(min(timed), 1) if timed else None, "max": round(max(timed), 1) if timed else None,
                  "retried": sum(1 for s in scenes if (s.get("clip_attempts") or 1) > 1)},
        "first_at": min((int(j["created_at"]) for j in jobs), default=None),
        "final_at": int(last_final["updated_at"]) if last_final else None,
        "final": (last_final or {}).get("result") or None,
    }


def _queue(svc, user: dict, project: dict, kind: str, payload: dict | None = None) -> dict:
    if svc.repo.active_job(project["id"]):
        raise HTTPException(409, "masih ada job berjalan untuk project ini")
    if not project["profile_id"]:
        raise HTTPException(400, "pilih profil provider dulu")
    job_id = svc.repo.create_job(user["id"], project["id"], kind, payload)
    svc.worker.notify()
    return svc.repo.job(job_id, user["id"])


@router.get("/presets")
def list_presets(svc=Depends(services)):
    return presets.public_list(svc.settings.render_width)


@router.get("/projects")
def list_projects(user: dict = Depends(current_user), svc=Depends(services)):
    """Projects plus a small summary (thumbnail clip, progress) for the dashboard cards."""
    out = []
    publish_map = svc.repo.latest_publish_by_project(user["id"])
    for project in svc.repo.projects(user["id"]):
        scenes = svc.repo.scenes(project["id"])
        root = svc.settings.projects_dir / str(project["id"])
        ready = [s for s in scenes if s["clip_status"] == "done" and s["clip_version"] == s["version"]]
        active = svc.repo.active_job(project["id"])
        out.append({**project,
                    "files": [n for n in ("final.mp4", "preview.mp4") if (root / n).exists()],
                    "scene_count": len(scenes), "clips_ready": len(ready),
                    "total_seconds": round(sum(float(s["duration"]) for s in scenes), 1),
                    "thumb_clip": ready[0]["clip_file"] if ready and ready[0]["clip_file"] else None,
                    "publish_summary": publish_map.get(project["id"]),
                    "active_job": {k: active[k] for k in ("id", "kind", "status", "progress", "message")} if active else None})
    return out


@router.get("/genres")
def list_genres():
    """Genre templates (labels live in the UI): whether one can be a series and its default transition."""
    return genres.public_list()


def _prompt_client(svc, user: dict, profile_id: int | None):
    """(client, chat model) of the chosen profile, or the user's first one with a chat model."""
    profile = None
    if profile_id is not None:
        profile = svc.repo.profile(user["id"], profile_id)
        if not profile:
            raise HTTPException(400, "profil tidak ditemukan")
    else:
        profiles = svc.repo.profiles(user["id"])
        profile = next((p for p in profiles if p.get("chat_model")), None)
    if not profile or not profile.get("chat_model"):
        raise HTTPException(400, "profil provider / model chat belum diatur")
    client = svc.client_factory(profile["base_url"], svc.box.decrypt(profile["api_key_enc"]))
    if hasattr(client, "http"):
        client.chat_timeout = 300  # allow high-reasoning chat models + failover to finish thinking
    return client, profile


@router.post("/projects/enhance-prompt")
def enhance_project_prompt(body: PromptReviewBody, user: dict = Depends(current_user), svc=Depends(services)):
    """Expand a short idea into a structured brief (look, camera, timed beats, priorities)."""
    client, profile = _prompt_client(svc, user, body.profile_id)
    try:
        return planner.enhance_prompt(client, profile["chat_model"], prompt=body.prompt, genre=body.genre,
                                      preset=body.preset, target_seconds=int(body.target_seconds),
                                      language=body.language)
    except (ProviderError, planner.PlanError) as exc:
        raise HTTPException(502, getattr(exc, "message", None) or str(exc)) from exc


@router.post("/projects/review-prompt")
def review_project_prompt(body: PromptReviewBody, user: dict = Depends(current_user), svc=Depends(services)):
    """Review a video prompt before planning/creating and suggest concrete AI-video fixes."""
    client, profile = _prompt_client(svc, user, body.profile_id)
    try:
        return planner.review_prompt(
            client,
            profile["chat_model"],
            prompt=body.prompt,
            genre=body.genre,
            preset=body.preset,
            target_seconds=int(body.target_seconds),
            language=body.language,
        )
    except (ProviderError, planner.PlanError) as exc:
        raise HTTPException(502, getattr(exc, "message", None) or str(exc)) from exc


@router.post("/projects")
def create_project(body: ProjectBody, user: dict = Depends(current_user), svc=Depends(services)):
    data = _validate(svc, user, body.model_dump())
    options = data.get("options") or {}
    picked = genres.get(options.get("genre"))
    if picked and "transition" not in options:
        options["transition"] = picked.transition
    if picked and picked.id == "music_video" and "music_style" not in options:
        options["music_style"] = "song"  # the scenes follow a sung song
    if not genres.series_capable(options.get("genre")) and options.get("genre") not in (None, genres.DEFAULT):
        options["episodes"] = 1
    data["options"] = options
    project_id = svc.repo.create_project(user["id"], data)
    return _detail(svc, user, svc.repo.project(user["id"], project_id))


# Carried from one episode to the next: the series' look, cast, places and the render switches.
_EPISODE_KEEP = ("continuity", "burn_subtitles", "keep_clip_audio", "music_volume", "voice", "music_mode",
                 "music_style", "bible_character", "bible_world", "bible_style", "bible_locations", "genre",
                 "episodes", "series_outline", "transition", "transition_set", "parallel_clips", "reference_video")


@router.post("/projects/{project_id}/next-episode")
def next_episode(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    """Create the series' next episode as a new project with the same cast, places
    and look, and queue its storyboard."""
    project = _project(svc, user, project_id)
    opts = project["options"]
    outline = opts.get("series_outline") or {}
    number = int(opts.get("episode") or 1)
    total = len(outline.get("episodes") or [])
    if not total:
        raise HTTPException(400, "project ini bukan series — buat storyboard episode 1 dulu")
    if number >= total:
        raise HTTPException(400, "ini sudah episode terakhir")
    series_id = opts.get("series_id") or project["id"]
    for other in svc.repo.projects(user["id"]):  # never two projects for the same episode
        o = other["options"]
        if (o.get("series_id") or other["id"]) == series_id and int(o.get("episode") or 1) == number + 1:
            return _detail(svc, user, other)
    options = {k: opts[k] for k in _EPISODE_KEEP if k in opts}
    options.update(episode=number + 1, series_id=series_id)
    new_id = svc.repo.create_project(user["id"], {
        "title": "", "prompt": project["prompt"], "preset": project["preset"],
        "target_seconds": project["target_seconds"], "language": project["language"],
        "profile_id": project["profile_id"], "options": options})
    new = svc.repo.project(user["id"], new_id)
    if new["profile_id"]:
        _queue(svc, user, new, "plan")
    return _detail(svc, user, svc.repo.project(user["id"], new_id))


@router.get("/projects/{project_id}")
def get_project(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    return _detail(svc, user, _project(svc, user, project_id))


@router.patch("/projects/{project_id}")
def update_project(project_id: int, body: ProjectPatch, user: dict = Depends(current_user), svc=Depends(services)):
    _project(svc, user, project_id)
    svc.repo.update_project(user["id"], project_id, _validate(svc, user, body.model_dump(exclude_unset=True)))
    return _detail(svc, user, _project(svc, user, project_id))


@router.delete("/projects/{project_id}")
def delete_project(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    """Delete the project completely: its scenes, jobs, clips, backups, song and
    final video. A job still running is stopped first (a router job it waits for
    keeps running there; nothing new is submitted). The worker removes whatever a
    stopping job writes afterwards."""
    project = _project(svc, user, project_id)
    stopped = svc.repo.cancel_project_jobs(project["id"])
    svc.repo.delete_project(user["id"], project_id)
    shutil.rmtree(svc.settings.projects_dir / str(project_id), ignore_errors=True)
    return {"ok": True, "jobs_stopped": stopped}


@router.put("/projects/{project_id}/scenes")
def put_scenes(project_id: int, body: ScenesBody, user: dict = Depends(current_user), svc=Depends(services)):
    project = _project(svc, user, project_id)
    if svc.repo.active_job(project["id"]):
        raise HTTPException(409, "storyboard tidak bisa diubah saat job berjalan")
    scenes = [s.model_dump() for s in body.scenes]
    _check_prompt_sizes(svc, user, project, scenes)
    diff = svc.repo.replace_scenes(project_id, scenes)
    if project["status"] == "draft":
        svc.repo.update_project(user["id"], project_id, {"status": "planned"})
    return {**_detail(svc, user, _project(svc, user, project_id)), "diff": diff}


class PlanBody(BaseModel):
    reset: bool = False   # rebuild: clear every scene and result first (idea, lyrics and song stay)
    backup: bool = False  # with reset: snapshot the current result before clearing it
    # with reset in song mode: write new lyrics for the target length and drop the old song; the
    # storyboard waits for the new song (scenes are cut to the real song, not to a guess)
    rewrite_song: bool = False


def _music_resume_payload(svc, user: dict, project_id: int, model: str) -> dict:
    """Reuse an unfinished router music job instead of paying for a second song."""
    last = next((j for j in svc.repo.jobs_for_project(user["id"], project_id, limit=20) if j["kind"] == "music"), None)
    if last and last["status"] in ("canceled", "failed"):
        old = last.get("payload") or {}
        if old.get("provider_job_id") and not old.get("saved") and not old.get("provider_failed") \
                and old.get("music_model") == model:
            return {"provider_job_id": old["provider_job_id"], "music_model": model}
    return {}


@router.post("/projects/{project_id}/plan")
def plan(project_id: int, body: PlanBody | None = None, user: dict = Depends(current_user),
         svc=Depends(services)):
    project = _project(svc, user, project_id)
    if not project["prompt"].strip():
        raise HTTPException(400, "isi prompt / ide video dulu")
    body = body or PlanBody()
    if body.reset and body.rewrite_song:
        return _rewrite_song(svc, user, project, backup=body.backup)
    if body.reset:
        if svc.repo.active_job(project["id"]):
            raise HTTPException(409, "masih ada job berjalan untuk project ini")
        root = svc.settings.projects_dir / str(project_id)
        if body.backup and svc.repo.scenes(project_id):
            _backup(svc, user, project_id, "Sebelum rebuild")
        svc.repo.clear_scenes(project_id)
        backups.clear_results(root)
        svc.repo.update_project(user["id"], project_id, {"status": "draft"})
    if (planner.is_song(project["options"])
            and project["options"].get("music_mode") == "generate"
            and not project["options"].get("music_file")):
        model = _music_model(svc, user, project)
        if model:
            # Auto-song: make lyrics + song first; the music job queues storyboard planning next.
            payload = _music_resume_payload(svc, user, project_id, model)
            job = _queue(svc, user, project, "music", payload)
            return {**job, "music_started": True}
    job = _queue(svc, user, project, "plan")
    if project["options"].get("plan_after_song"):  # planned by hand: the upload no longer has to
        svc.repo.update_project(user["id"], project_id, {"options": {"plan_after_song": False}})
    return job


def _rewrite_song(svc, user: dict, project: dict, *, backup: bool) -> dict:
    """Rebuild from a new song: lyrics for the target length first (nothing is
    cleared when they cannot be written), then the old result and song go."""
    project_id = project["id"]
    if not planner.is_song(project["options"]):
        raise HTTPException(400, "project ini tidak memakai lagu")
    if svc.repo.active_job(project_id):
        raise HTTPException(409, "masih ada job berjalan untuk project ini")
    song = _song_from_idea(svc, user, project)
    root = svc.settings.projects_dir / str(project_id)
    if backup and svc.repo.scenes(project_id):
        _backup(svc, user, project_id, "Sebelum tulis ulang lagu")
    svc.repo.clear_scenes(project_id)
    backups.clear_results(root)
    for old in root.glob("music.*"):
        old.unlink(missing_ok=True)
    auto = project["options"].get("music_mode") == "generate" and _music_model(svc, user, project)
    svc.repo.update_project(user["id"], project_id, {"status": "draft", "options": {
        **project["options"], "music_style": "song", "music_mode": "generate" if auto else "external",
        "music_file": "", "lyrics": song["lyrics"], "music_prompt": song["music_prompt"], "plan_after_song": not auto}})
    if auto:  # the router makes the song, and the music job plans the storyboard after it
        _queue(svc, user, _project(svc, user, project_id), "music")
    return {**_detail(svc, user, _project(svc, user, project_id)), "song_rewritten": True, "music_started": bool(auto)}


def _music_model(svc, user: dict, project: dict) -> str:
    profile = svc.repo.profile(user["id"], project["profile_id"]) if project["profile_id"] else None
    return ((profile or {}).get("music_model") or "").strip()


@router.post("/projects/{project_id}/music-generate")
def generate_music(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    """Job: the profile's music model makes the song (or score) through the router.
    The model is checked against the router's catalog first; without a usable one
    the project stays on the manual upload. A canceled or lost wait picks up the
    same router job instead of paying for a new song."""
    project = _project(svc, user, project_id)
    if project["options"].get("music_mode") == "none":
        raise HTTPException(400, "musik dimatikan untuk project ini")
    profile = svc.repo.profile(user["id"], project["profile_id"]) if project["profile_id"] else None
    if not profile:
        raise HTTPException(400, "pilih profil provider dulu")
    model = (profile.get("music_model") or "").strip()
    if not model:
        raise HTTPException(400, "profil belum memilih model musik; pilih di Settings atau upload lagu manual")
    client = svc.client_factory(profile["base_url"], svc.box.decrypt(profile["api_key_enc"]))
    try:
        catalog = client.list_models()
    except ProviderError as exc:
        raise HTTPException(502, exc.message) from exc
    if not any(m["id"] == model and (m["kind"] == "music" or "music" in m.get("capabilities", ()))
               for m in catalog):
        raise HTTPException(400, f"model musik {model} tidak tersedia di router; pilih ulang di Settings "
                                 "atau upload lagu manual")
    if svc.repo.active_job(project_id):
        raise HTTPException(409, "masih ada job berjalan untuk project ini")
    svc.repo.update_project(user["id"], project_id, {"options": {"music_mode": "generate"}})
    payload = _music_resume_payload(svc, user, project_id, model)
    _queue(svc, user, _project(svc, user, project_id), "music", payload)
    return _detail(svc, user, _project(svc, user, project_id))


def _song_from_idea(svc, user: dict, project: dict, hint: str = "") -> dict:
    """Timed lyrics + a song prompt written from the idea for the target length."""
    profile = svc.repo.profile(user["id"], project["profile_id"]) if project["profile_id"] else None
    if not profile or not profile["chat_model"]:
        raise HTTPException(400, "profil provider / model chat belum diatur")
    client = svc.client_factory(profile["base_url"], svc.box.decrypt(profile["api_key_enc"]))
    try:
        return planner.song_from_idea(client, profile["chat_model"], idea=project["prompt"],
                                      language=project["language"], seconds=int(project["target_seconds"]),
                                      hint=hint)
    except (ProviderError, planner.PlanError) as exc:
        raise HTTPException(502, getattr(exc, "message", None) or str(exc)) from exc


# ── backups ────────────────────────────────────────────────────────────
class BackupBody(BaseModel):
    label: str = Field(default="", max_length=80)


def _backup(svc, user: dict, project_id: int, label: str) -> dict:
    try:
        return backups.create(svc.settings.projects_dir / str(project_id), svc.repo.raw_project(user["id"], project_id),
                              svc.repo.raw_scenes(project_id), label=label)
    except OSError as exc:
        raise HTTPException(507, "backup gagal disimpan (ruang disk?)") from exc


@router.get("/projects/{project_id}/backups")
def list_backups(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    _project(svc, user, project_id)
    return backups.list_backups(svc.settings.projects_dir / str(project_id))


@router.post("/projects/{project_id}/backups")
def create_backup(project_id: int, body: BackupBody | None = None, user: dict = Depends(current_user),
                  svc=Depends(services)):
    project = _project(svc, user, project_id)
    if svc.repo.active_job(project["id"]):
        raise HTTPException(409, "tunggu job yang berjalan selesai dulu")
    if not svc.repo.scenes(project_id):
        raise HTTPException(400, "belum ada scene untuk dibackup")
    return _backup(svc, user, project_id, (body or BackupBody()).label)


@router.post("/projects/{project_id}/backups/{backup_id}/restore")
def restore_backup(project_id: int, backup_id: str, user: dict = Depends(current_user), svc=Depends(services)):
    """Put the backup back: the current scenes and results are replaced by it."""
    project = _project(svc, user, project_id)
    if svc.repo.active_job(project["id"]):
        raise HTTPException(409, "masih ada job berjalan untuk project ini")
    root = svc.settings.projects_dir / str(project_id)
    try:
        manifest = backups.load(root, backup_id)
        backups.restore_files(root, backup_id)
    except backups.BackupError as exc:
        raise HTTPException(404, str(exc)) from exc
    svc.repo.restore_project(user["id"], project_id, manifest["project"], manifest["scenes"])
    return _detail(svc, user, _project(svc, user, project_id))


@router.delete("/projects/{project_id}/backups/{backup_id}")
def delete_backup(project_id: int, backup_id: str, user: dict = Depends(current_user), svc=Depends(services)):
    _project(svc, user, project_id)
    try:
        backups.delete(svc.settings.projects_dir / str(project_id), backup_id)
    except backups.BackupError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True}


def _wrong_seeds(project: dict, scenes: list[dict]) -> dict[int, list[int]]:
    """Finished scenes whose row ended on the wrong count while the next scene
    starts from their last frame, each with the continuing scenes after it. Seen
    live (project 19): a render stopped on "balls 5, seharusnya 4", Resume skipped
    the finished scene and every later shot started from the wrong count."""
    if not project["options"].get("continuity"):
        return {}
    ordered = sorted(scenes, key=lambda s: s["idx"])
    out: dict[int, list[int]] = {}
    for i, scene in enumerate(ordered[:-1]):
        done = scene["clip_status"] == "done" and scene["clip_version"] == scene["version"]
        if not done or not ordered[i + 1]["continues"] or planner.count_right(scene["clip_error"]):
            continue
        if not planner.row_wrong(planner.findings_of(scene["clip_error"])):
            continue
        chain = []
        for later in ordered[i + 1:]:
            if not later["continues"]:
                break
            chain.append(later["idx"])
        out[scene["idx"]] = chain
    return out


@router.post("/projects/{project_id}/render")
def render(project_id: int, body: RenderBody, user: dict = Depends(current_user), svc=Depends(services)):
    """``{}`` → estimate; ``{"confirm": true}`` → the render job. A finished scene
    that ended on the wrong count and seeds the next one is made again first (with
    what went wrong in its prompt), together with the scenes built on it."""
    project = _project(svc, user, project_id)
    scenes = svc.repo.scenes(project_id)
    if not scenes:
        raise HTTPException(400, "storyboard kosong — jalankan Plan dulu")
    wrong = _wrong_seeds(project, scenes)
    again = set(wrong) | {i for chain in wrong.values() for i in chain}
    pending = sorted({s["idx"] for s in scenes if not (s["clip_status"] == "done" and s["clip_version"] == s["version"])}
                     | again)
    estimate = {"clips_to_generate": len(pending), "scenes": len(scenes), "pending_idx": pending,
                "redo_idx": sorted(wrong), "total_seconds": round(sum(float(s["duration"]) for s in scenes), 1)}
    if not body.confirm:
        return {"estimate": estimate}
    if svc.repo.active_job(project_id):
        raise HTTPException(409, "masih ada job berjalan untuk project ini")
    by_idx = {s["idx"]: s for s in scenes}
    for idx, chain in wrong.items():
        scene = by_idx[idx]
        svc.repo.bump_scene(project_id, idx, planner.correction_note(scene["clip_error"], scene["visual_prompt"]))
        for later in chain:
            if by_idx[later]["clip_status"] == "done":
                svc.repo.bump_scene(project_id, later)
    return {"estimate": estimate, "job": _queue(svc, user, project, "render")}


@router.post("/projects/{project_id}/edit")
def edit(project_id: int, body: EditBody, user: dict = Depends(current_user), svc=Depends(services)):
    project = _project(svc, user, project_id)
    if not svc.repo.scenes(project_id):
        raise HTTPException(400, "storyboard kosong — jalankan Plan dulu")
    return _queue(svc, user, project, "edit", {"instruction": body.instruction})


@router.post("/projects/{project_id}/compose")
def compose(project_id: int, body: ComposeBody | None = None, user: dict = Depends(current_user),
            svc=Depends(services)):
    """Re-mix without new clips: ``final.mp4`` (all clips ready) or, with
    ``partial``, ``preview.mp4`` from the clips that are ready so far."""
    project = _project(svc, user, project_id)
    partial = bool(body and body.partial)
    scenes = svc.repo.scenes(project_id)
    ready = [s for s in scenes if s["clip_status"] == "done" and s["clip_version"] == s["version"]]
    if partial and not ready:
        raise HTTPException(400, "belum ada clip yang jadi")
    if not partial and (not scenes or len(ready) != len(scenes)):
        raise HTTPException(400, "semua clip harus sudah jadi — pakai Lanjutkan render atau preview")
    opt_updates: dict = {}
    if body and body.export_resolution is not None:
        if body.export_resolution not in presets.EXPORT_RESOLUTIONS:
            raise HTTPException(400, "resolusi ekspor tidak didukung")
        opt_updates["export_resolution"] = body.export_resolution
    if body and body.enhance_video is not None:
        opt_updates["enhance_video"] = body.enhance_video
    if opt_updates:
        svc.repo.update_project(user["id"], project_id, {"options": opt_updates})
    return _queue(svc, user, project, "compose", {"partial": partial})


@router.post("/projects/{project_id}/preview")
def preview(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    """"Render sementara": compose the clips that are ready into ``preview.mp4``.
    Runs in its own worker lane, so it also works while a render is going."""
    project = _project(svc, user, project_id)
    if not project["profile_id"]:
        raise HTTPException(400, "pilih profil provider dulu")
    scenes = svc.repo.scenes(project_id)
    if not any(s["clip_status"] == "done" and s["clip_version"] == s["version"] for s in scenes):
        raise HTTPException(400, "belum ada clip yang jadi")
    last = svc.repo.latest_preview_job(project_id)
    if last and last["status"] in ("queued", "running"):
        raise HTTPException(409, "render sementara sedang dibuat")
    job_id = svc.repo.create_job(user["id"], project_id, "preview", {"partial": True})
    svc.worker.notify()
    return svc.repo.job(job_id, user["id"])


@router.post("/projects/{project_id}/music-prompt")
def regenerate_music_prompt(project_id: int, body: MusicPromptBody, user: dict = Depends(current_user),
                            svc=Depends(services)):
    """Write a new music brief now (one chat call, ~30 s). Runs outside the job
    queue so it works while a long render is in progress."""
    project = _project(svc, user, project_id)
    scenes = svc.repo.scenes(project_id)
    if not scenes:
        raise HTTPException(400, "storyboard kosong — jalankan Plan dulu")
    profile = svc.repo.profile(user["id"], project["profile_id"]) if project["profile_id"] else None
    if not profile or not profile["chat_model"]:
        raise HTTPException(400, "profil provider / model chat belum diatur")
    client = svc.client_factory(profile["base_url"], svc.box.decrypt(profile["api_key_enc"]))
    try:
        prompt = planner.music_prompt(client, profile["chat_model"], title=project["title"], scenes=scenes,
                                      hint=body.hint.strip())
    except (ProviderError, planner.PlanError) as exc:
        raise HTTPException(502, getattr(exc, "message", None) or str(exc)) from exc
    svc.repo.update_project(user["id"], project_id, {"options": {"music_prompt": prompt}})
    return _detail(svc, user, _project(svc, user, project_id))


@router.post("/projects/{project_id}/song")
def generate_song(project_id: int, body: MusicPromptBody, user: dict = Depends(current_user),
                  svc=Depends(services)):
    """Write timed lyrics + a song prompt (sync, works during a render): from the
    scenes when they exist, else from the idea, and the scenes will follow them."""
    project = _project(svc, user, project_id)
    scenes = svc.repo.scenes(project_id)
    if not scenes and not project["prompt"].strip():
        raise HTTPException(400, "isi prompt / ide video dulu")
    profile = svc.repo.profile(user["id"], project["profile_id"]) if project["profile_id"] else None
    if not profile or not profile["chat_model"]:
        raise HTTPException(400, "profil provider / model chat belum diatur")
    client = svc.client_factory(profile["base_url"], svc.box.decrypt(profile["api_key_enc"]))
    try:
        if scenes:
            song = planner.song_plan(client, profile["chat_model"], title=project["title"], scenes=scenes,
                                     language=project["language"], hint=body.hint.strip())
        else:
            song = planner.song_from_idea(client, profile["chat_model"], idea=project["prompt"],
                                          language=project["language"], seconds=int(project["target_seconds"]),
                                          hint=body.hint.strip())
    except (ProviderError, planner.PlanError) as exc:
        raise HTTPException(502, getattr(exc, "message", None) or str(exc)) from exc
    svc.repo.update_project(user["id"], project_id, {"options": {
        "music_style": "song", "music_mode": "external", "lyrics": song["lyrics"], "music_prompt": song["music_prompt"],
    }})
    return _detail(svc, user, _project(svc, user, project_id))


class RegenerateBody(BaseModel):
    # only this scene: no other unfinished scene is made and the final video is not merged; the
    # scenes that continue from it still go back to "needs rebuild" (they start from its last frame)
    only: bool = False


@router.post("/projects/{project_id}/scenes/{idx}/regenerate")
def regenerate(project_id: int, idx: int, body: RegenerateBody | None = None, user: dict = Depends(current_user),
               svc=Depends(services)):
    """Make the scene again. What its last take got wrong goes into the next take's
    prompt, and the shots continuing from it are made again too: each starts from
    the last frame of the one before, so they would keep the old mistake."""
    project = _project(svc, user, project_id)
    if svc.repo.active_job(project["id"]):
        raise HTTPException(409, "masih ada job berjalan untuk project ini")
    scenes = sorted(svc.repo.scenes(project_id), key=lambda s: s["idx"])
    scene = next((s for s in scenes if s["idx"] == idx), None)
    if scene is None:
        raise HTTPException(404, "scene tidak ditemukan")
    svc.repo.bump_scene(project_id, idx, planner.correction_note(scene["clip_error"], scene["visual_prompt"]))
    chain = [idx]
    if project["options"].get("continuity"):
        for later in scenes[scenes.index(scene) + 1:]:
            if not later["continues"]:
                break
            svc.repo.bump_scene(project_id, later["idx"])
            chain.append(later["idx"])
    return _queue(svc, user, project, "regenerate", {"idx": idx, "scenes": chain, "only": bool(body and body.only)})


@router.post("/projects/{project_id}/music")
async def upload_music(project_id: int, file: UploadFile = File(...), user: dict = Depends(current_user),
                       svc=Depends(services)):
    project = _project(svc, user, project_id)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in MUSIC_EXTS:
        raise HTTPException(400, f"format musik harus salah satu dari {', '.join(sorted(MUSIC_EXTS))}")
    data = await file.read(MUSIC_MAX_BYTES + 1)
    if len(data) > MUSIC_MAX_BYTES:
        raise HTTPException(413, "file musik maksimal 30 MB")
    root = svc.settings.projects_dir / str(project_id)
    root.mkdir(parents=True, exist_ok=True)
    for old in root.glob("music.*"):
        old.unlink(missing_ok=True)
    (root / f"music{ext}").write_bytes(data)
    svc.repo.update_project(user["id"], project_id, {"options": {**project["options"], "music_file": f"music{ext}", "music_mode": "external"}})
    started = _plan_after_song(svc, user, project_id)
    return {**_detail(svc, user, _project(svc, user, project_id)), "plan_started": started}


def _plan_after_song(svc, user: dict, project_id: int) -> bool:
    """A rebuild that wrote new lyrics left the storyboard for the new song: the
    upload of that song plans it. Nothing is queued while a job runs or without a
    profile (the user can still plan by hand)."""
    project = _project(svc, user, project_id)
    if not project["options"].get("plan_after_song"):
        return False
    if svc.repo.scenes(project_id) or svc.repo.active_job(project_id) or not project["profile_id"]:
        return False
    svc.repo.update_project(user["id"], project_id, {"options": {"plan_after_song": False}})
    _queue(svc, user, project, "plan")
    return True


@router.delete("/projects/{project_id}/music")
def delete_music(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    project = _project(svc, user, project_id)
    root = svc.settings.projects_dir / str(project_id)
    for old in root.glob("music.*"):
        old.unlink(missing_ok=True)
    svc.repo.update_project(user["id"], project_id, {"options": {**project["options"], "music_file": ""}})
    return _detail(svc, user, _project(svc, user, project_id))


@router.get("/projects/{project_id}/files/{name:path}")
def get_file(project_id: int, name: str, user: dict = Depends(current_user), svc=Depends(services)):
    _project(svc, user, project_id)
    if not _FILE_RE.match(name):
        raise HTTPException(404, "file tidak ditemukan")
    root = (svc.settings.projects_dir / str(project_id)).resolve()
    path = (root / name).resolve()
    if root not in path.parents or not path.is_file():
        raise HTTPException(404, "file tidak ditemukan")
    media = _MEDIA_TYPES.get(path.suffix.lower(), "video/mp4")
    return FileResponse(path, media_type=media, filename=f"project{project_id}-{Path(name).name}")


@router.get("/projects/{project_id}/jobs")
def project_jobs(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    _project(svc, user, project_id)
    return svc.repo.jobs_for_project(user["id"], project_id)


@router.get("/jobs/{job_id}")
def get_job(job_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    job = svc.repo.job(job_id, user["id"])
    if not job:
        raise HTTPException(404, "job tidak ditemukan")
    return job


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    job = svc.repo.job(job_id, user["id"])
    if not job:
        raise HTTPException(404, "job tidak ditemukan")
    if job["status"] in ("queued", "running"):
        svc.repo.update_job(job_id, status="canceled", message="Dibatalkan pengguna")
    return svc.repo.job(job_id, user["id"])
