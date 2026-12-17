"""Job execution: plan, edit-by-prompt, render, regenerate.

Every step persists its result per scene (clip file + version, narration
audio + timings), so a job interrupted by a restart resumes and skips work
that is already done. Upstream/ffmpeg errors surface as job messages; API
keys never appear in them.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import math
import os
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.config import Settings
from app.gates import COMPOSE_LOCK, VIDEO_WORKERS_KEY, VideoGate
from app.pipeline import genres, media, planner, presets, rig, subtitles
from app.pipeline.text import split_sentences
from app.providers import ProviderClient, ProviderError
from app.publishing import service as pub_service
from app.publishing.youtube import YouTubeClient, YouTubeError
from app.db import dumps
from app.repo import Repo
from app.security import SecretBox

log = logging.getLogger("sav.engine")
# Quality first (agreed with the user, 2026-11-29: development spends what a right video needs).
CLIP_ATTEMPTS = 5  # provider failures (no clip came back); a wrong clip is retaken up to MAX_TAKES
# Takes of one clip (the first included) while any check still finds something wrong: at most 3 retakes
# (4 takes total) for blocking issues, and at most 1 retake (2 takes total) when only a container count is off.
MAX_TAKES = 4
NON_BLOCKING_MAX_TAKES = 2
KEYFRAME_PROVIDER_FAILS = 2  # consecutive image-provider errors (e.g. 524 bursts) before skipping keyframe
# Back-off before retry 2 and 3: upstream rate limits / busy queues need time,
# instant retries just fail the same way (seen live: CodeBuddy 429 bursts).
CLIP_RETRY_DELAYS = (30, 90, 180, 300)  # an unstable router connection can stay down for minutes (project 24)
# Back-off before asking the chat model about a last frame again: a skipped check let a
# wrong first clip seed a whole chain (router accounts in cooldown, seen live).
END_CHECK_DELAYS = (15, 30, 60, 90)  # the vision model failing (seen: 403/404 bursts) is asked again
STEP_CHECK_DELAYS = (5, 15, 30)
KEYFRAME_TRIES = 10  # image-model attempts per keyframe before the clip goes without it
UNCHECKED_NOTE = ("Frame terakhir belum dicek: model chat tidak menjawab. Periksa clip ini, "
                  "scene berikutnya dimulai dari frame terakhirnya.")
NARRATION_TAIL = 0.4  # seconds of breathing room after the last sentence
SEAM_DISSOLVE = 0.2  # seconds, continuing shots
GAIN_LIMIT = 0.15  # most a chain's colour may be corrected
MAX_SLOWDOWN = 1.15  # more than this is noticeable
MIN_STILL_TAIL = 0.5  # seconds; a shorter hold reads as a natural beat
MIN_CUT_TAIL = 0.12  # seconds; before a continuing cut even a short hold reads as a stop


def _image_size(width: int, height: int) -> str:
    """OpenAI / Muse-compatible aspect size string for image generation and edits."""
    return "1792x1024" if width > height else "1024x1792" if height > width else "1024x1024"


def clip_chains(scenes: list[dict], *, continuity: bool, bible: bool) -> list[list[dict]]:
    """Split scenes into chains that must be generated in order.

    A scene joins the previous scene's chain when it is seeded with that clip's
    last frame (continuity on and the scene ``continues`` — or, for projects
    planned before the bible existed, every scene). Different chains have no
    dependency and can be generated in parallel.
    """
    chains: list[list[dict]] = []
    for scene in sorted(scenes, key=lambda s: s["idx"]):
        linked = continuity and chains and (scene.get("continues") or not bible)
        if linked:
            chains[-1].append(scene)
        else:
            chains.append([scene])
    return chains


def render_fps(clips: list[Path], default: int) -> float:
    """Keep the clips' own motion rate when they share one at or below the
    configured rate: converting 24 fps motion to 30 fps repeats every 5th frame,
    which shows as a steady stutter."""
    rates = {round(media.motion_fps(c), 3) for c in clips if c.exists()}
    rate = rates.pop() if len(rates) == 1 else 0.0
    return rate if 0 < rate <= default else float(default)


def scene_transitions(scenes: list[dict], lengths: list[float], options: dict,
                      broken: frozenset | set = frozenset()) -> list[float]:
    """Crossfade seconds after each scene (last is 0). A shot that continues the
    previous one starts from its last frame, but models re-render that frame, so
    it gets just a short dissolve to hide the twitch; a full fade when the seam
    after scene ``i`` is in ``broken`` (the clip left its seed). Fades are capped
    at a third of the shorter neighbouring scene."""
    try:
        wanted = max(0.0, min(1.5, float(options.get("transition", 0.5) or 0)))
    except (TypeError, ValueError):
        wanted = 0.5
    fades = []
    for i in range(len(scenes)):
        if i == len(scenes) - 1 or not wanted:
            fades.append(0.0)
            continue
        fade = min(wanted, SEAM_DISSOLVE) if scenes[i + 1].get("continues") and i not in broken else wanted
        fades.append(round(min(fade, lengths[i] / 3, lengths[i + 1] / 3), 3))
    return fades


STOPPED = ("canceled", "missing")  # a job row is gone when its project was deleted
MUSIC_EXPECTED_SECONDS = 240  # how long a song usually takes on the router (progress bar only)
MUSIC_MAX_BYTES = 30 * 1024 * 1024  # same cap as an upload
FLEX_SPEED = (0.93, 1.07)  # playback speed range a song-timed clip may get; more reads as slow-motion or rush
MIN_FLEX_SCENE = 1.0  # seconds; a plan squeezing a scene below this is not used
FLEX_DRIFT = 0.5  # seconds a cut may land off its lyric line (agreed with the user, 2026-11-12)
# Past this lag the clip's tail is cut instead. Seen live (project 19, 2026-11-30): fixed 10 s muse clips in
# 8 s slots kept their whole length, the picture fell 4-12 s behind the song ("Tiga" sung over two balls)
# and the closing scene was squeezed to 1.6 s.
FLEX_MAX_LAG = 1.0


def flex_plan(slots: list[float], fades: list[float], clips: list[tuple[float, float]]) -> list[dict] | None:
    """Song mode: where each cut falls and how fast each clip plays.

    Forcing every clip to fill its lyric slot exactly slowed some down (seen live:
    11 %, heavy and blurred) and cut others short (a 4 s clip in a 3 s slot lost its
    last second, so the next shot jumped). Here each clip plays at nearly its own
    speed and ends where its motion stops (``clips`` gives (duration, usable
    seconds) — usable leaves out a held end before a continuing shot, whose held
    frames then only cover the outgoing fade); the cut moves off the lyric line by
    what that leaves over, and the next scenes and finally the closing one take the
    difference back. Returns per scene ``length`` (seconds on the timeline),
    ``active`` (source seconds used) and ``speed`` (timeline / source), or ``None``
    when the plan would squeeze a scene too far."""
    count = len(slots)
    total = sum(slots)
    plan, start, boundary = [], 0.0, 0.0
    for i, (seconds, usable) in enumerate(clips):
        fade_in = fades[i - 1] / 2 if i else 0.0
        fade_out = fades[i] / 2 if i < count - 1 else 0.0
        boundary += slots[i]
        edges = fade_in + fade_out
        active = min(seconds, usable + fade_out)
        if i == count - 1:
            length = total - start
            speed = (length + fade_in) / active if active else 1.0
            if speed < FLEX_SPEED[0]:  # the closing clip is longer than the song: end it with the song
                active, speed = length + fade_in, 1.0
            elif speed > FLEX_SPEED[1]:
                # seen live: a 10 s closing clip stretched over a 14 s outro played 1.4x slower and
                # set its balls down seconds after their sung numbers; it keeps its timing and
                # holds its last frame over the rest of the song instead
                speed = FLEX_SPEED[1]
        else:
            # as close to the clip's own speed as keeps the cut within FLEX_DRIFT of
            # the lyric line; past that, as close as the speed range allows
            low = (boundary - FLEX_DRIFT - start + edges) / active if active else 1.0
            high = (boundary + FLEX_DRIFT - start + edges) / active if active else 1.0
            speed = min(max(1.0, low), high) if low <= high else 1.0
            speed = min(FLEX_SPEED[1], max(FLEX_SPEED[0], speed))
            length = speed * active - edges
            if start + length > boundary + FLEX_MAX_LAG:
                # too long even played faster: cut its tail so the cut lands just after the line
                speed = 1.0
                active = max(0.1, boundary + FLEX_DRIFT - start + edges)
                length = active - edges
            elif start + length < boundary - FLEX_MAX_LAG and seconds > active:
                # too early even played slower (seen live, project 22: an 8 s scene 1 in a 7 s slot
                # was trimmed to 5.25 s active, starting scene 2 1.75 s before its lyric): keep more
                # of the clip's own frames so the cut stays within FLEX_DRIFT of the lyric line
                speed = 1.0
                active = min(seconds, boundary - start + edges)
                length = active - edges
        if length < MIN_FLEX_SCENE:
            return None
        plan.append({"length": round(length, 3), "active": round(active, 3), "speed": round(speed, 4)})
        start += plan[-1]["length"]
    return plan


def trimmed_end(clip_seconds: float, active: float, target: float,
                min_tail: float = MIN_STILL_TAIL) -> float | None:
    """Where to end a clip that holds its pose after ``active`` seconds so the rest,
    slowed down at most ``MAX_SLOWDOWN``, still fills ``target``. ``None`` = keep it."""
    end = max(active, target / MAX_SLOWDOWN)
    return round(end, 3) if end < target and clip_seconds - end >= min_tail else None


def chain_gains(seams: list[tuple[float, float, float] | None]) -> list[tuple[float, float, float]]:
    """Colour gain per scene from the gain each seam needs (``None`` = the next
    scene is not seeded, so its chain starts clean). A chain is carried along so
    every clip lands on the colour of the one before it; capped because a larger
    difference is a real change of picture, not a colour shift."""
    gains = [(1.0, 1.0, 1.0)]
    for seam in seams:
        gains.append(tuple(max(1 - GAIN_LIMIT, min(1 + GAIN_LIMIT, g * s))
                           for g, s in zip(gains[-1], seam)) if seam else (1.0, 1.0, 1.0))
    return gains


def _bible_options(board: dict, current: dict | None = None) -> dict:
    """Project option updates for a planner result's bible (empty fields skipped,
    so an edit that drops the bible keeps the stored one), its genre and series.

    A later episode of a series keeps the series' character, world and style word
    for word (``current``: the stored options); new places are added to its
    locations, never rewritten."""
    current = current or {}
    bible = board.get("bible") or {}
    options = {f"bible_{key}": bible[key] for key in planner.BIBLE_KEYS if bible.get(key)}
    if int(current.get("episode") or 1) > 1:
        for key in planner.BIBLE_KEYS:
            if key != "locations" and (current.get(f"bible_{key}") or "").strip():
                options.pop(f"bible_{key}", None)
        if bible.get("locations"):
            options["bible_locations"] = planner.merge_locations(current.get("bible_locations") or "",
                                                                 bible["locations"])
    if board.get("concept"):  # what the video promises: edits keep building on it
        options["concept"] = board["concept"]
    if board.get("genre") and (current.get("genre") or genres.DEFAULT) == genres.DEFAULT:
        options["genre"] = board["genre"]  # what "auto" picked: later episodes and edits keep it
    wants_series = int(current["episodes"]) != 1 if current.get("episodes") is not None else False
    if board.get("series", {}).get("episodes") and int(current.get("episode") or 1) <= 1 and wants_series:
        options["series_outline"] = board["series"]
        options["episodes"] = len(board["series"]["episodes"])
    return options


def episode_context(options: dict) -> dict | None:
    """What the planner needs to plan this project as an episode (``None``: one video)."""
    episodes, number = int(options.get("episodes") or 0), int(options.get("episode") or 1)
    outline = options.get("series_outline") or {}
    if episodes == 1 and not outline.get("episodes"):
        return None
    return {"number": number, "of": episodes, "outline": outline}


def fixed_bible(options: dict) -> dict | None:
    """A later episode plans with the series' bible as it is."""
    if int(options.get("episode") or 1) <= 1:
        return None
    return {key: options.get(f"bible_{key}") or "" for key in planner.BIBLE_KEYS}


class JobCanceled(Exception):
    pass


class JobFailed(Exception):
    pass


_NARRATION_LOCKS: dict[int, threading.Lock] = {}
_NARRATION_LOCKS_GUARD = threading.Lock()


def _narration_lock(project_id: int) -> threading.Lock:
    """One TTS pass per project at a time (a preview may run next to a render)."""
    with _NARRATION_LOCKS_GUARD:
        return _NARRATION_LOCKS.setdefault(project_id, threading.Lock())


class Workspace:
    def __init__(self, root: Path, project_id: int):
        self.root = Path(root) / str(project_id)
        for sub in ("clips", "frames", "narration", "norm", "tmp", "tmp_preview"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

    def path(self, *parts: str) -> Path:
        return self.root.joinpath(*parts)


class Engine:
    def __init__(self, settings: Settings, repo: Repo, box: SecretBox, client_factory=ProviderClient,
                 youtube_client: YouTubeClient | None = None):
        self.settings = settings
        self.repo = repo
        self.box = box
        self.client_factory = client_factory
        self.youtube_client = youtube_client or YouTubeClient()
        self._vision_ok: dict[int, str] = {}  # job id -> the vision model that answered last
        # every clip of every job goes through here: at most the admin's "max video workers" at once
        self.video_gate = VideoGate(lambda: self.repo.db.get_setting(VIDEO_WORKERS_KEY, "1"))

    # ── plumbing ───────────────────────────────────────────────────────
    def _progress(self, job: dict, progress: float, message: str) -> None:
        if self.repo.job_status(job["id"]) in STOPPED:  # "missing": its project was deleted
            raise JobCanceled()
        self.repo.update_job(job["id"], progress=round(progress, 3), message=message)

    def _context(self, job: dict) -> tuple[dict, dict, ProviderClient, dict]:
        project = self.repo.project(job["user_id"], job["project_id"])
        if not project:
            raise JobFailed("project tidak ditemukan")
        profile = self.repo.profile(job["user_id"], project["profile_id"]) if project["profile_id"] else None
        if not profile:
            raise JobFailed("project belum memilih profil provider")
        client = self.client_factory(profile["base_url"], self.box.decrypt(profile["api_key_enc"]))
        preset = presets.resolve(project["preset"], self.settings.render_width)
        return project, profile, client, preset

    def run(self, job: dict) -> dict:
        handlers = {"plan": self.run_plan, "edit": self.run_edit, "render": self.run_render,
                    "regenerate": self.run_regenerate, "compose": self.run_compose,
                    "music_prompt": self.run_music_prompt, "preview": self.run_preview, "music": self.run_music,
                    "publish": self.run_publish}
        if job["kind"] not in handlers:
            raise JobFailed(f"jenis job tidak dikenal: {job['kind']}")
        try:
            return handlers[job["kind"]](job)
        finally:
            self._vision_ok.pop(job["id"], None)

    # ── plan / edit ────────────────────────────────────────────────────
    def run_plan(self, job: dict) -> dict:
        project, profile, client, preset = self._context(job)
        if not profile["chat_model"]:
            raise JobFailed("profil belum memilih model chat")
        project = self._song_first(job, project, profile, client)
        self._progress(job, 0.3, "Menyusun storyboard…")
        ws = Workspace(self.settings.projects_dir, project["id"])
        music = self._music_path(project, ws) if self._is_song(project) else None
        lyrics = project["options"].get("lyrics") or "" if self._is_song(project) else ""
        board = planner.plan_storyboard(
            client, profile["chat_model"], prompt=project["prompt"], language=project["language"],
            clip_seconds=self._clip_limit(profile), target_seconds=int(project["target_seconds"]),
            limit_seconds=int(preset["max_seconds"]), aspect=preset["aspect"], song=self._is_song(project),
            lyrics=lyrics, song_seconds=media.audible_end(music) if music else None,
            genre=project["options"].get("genre") or genres.DEFAULT,
            episode=episode_context(project["options"]), bible=fixed_bible(project["options"]),
            fixed_clip=planner.fixed_clip(profile.get("video_model") or ""),
            reference=project["options"].get("reference_video") or "",
        )
        context = episode_context(project["options"])
        if context and context["number"] <= 1 and not (context["outline"] or {}).get("episodes") \
                and context["of"] != 1 and not board.get("series"):
            board["series"] = self._season(job, project, profile, client, board, context["of"])
        diff = self.repo.replace_scenes(project["id"], board["scenes"])
        update = {"status": "planned"}
        if board["title"] and not project["title"]:
            update["title"] = board["title"]
        update["options"] = _bible_options(board, project["options"])
        if update["options"].get("series_outline") and not project["options"].get("series_id"):
            update["options"]["series_id"] = project["id"]
        picked = genres.get(update["options"].get("genre"))
        if picked and not project["options"].get("transition_set"):
            update["options"]["transition"] = picked.transition
        if board.get("music_prompt") and not lyrics:  # a song prompt carries the lyrics: keep it
            update["options"]["music_prompt"] = board["music_prompt"]
        self.repo.update_project(job["user_id"], project["id"], update)
        music_queued = False
        if (project["options"].get("music_mode") == "generate"
                and not self._is_song(project)
                and not project["options"].get("music_file")
                and (profile.get("music_model") or "").strip()):
            self.repo.create_job(job["user_id"], project["id"], "music", {})
            music_queued = True
        return {"scenes": len(board["scenes"]), "music_queued": music_queued, **diff}

    def _season(self, job, project, profile, client, board: dict, episodes: int) -> dict:
        """Season outline for a new series when the storyboard reply had none. The
        episode is planned either way: without an outline it stays one video."""
        self._progress(job, 0.8, "Menyusun outline season…")
        try:
            return planner.season_plan(client, profile["chat_model"], idea=project["prompt"],
                                       language=project["language"], episodes=episodes, title=board.get("title") or "",
                                       concept=board.get("concept"), bible=board.get("bible"))
        except (ProviderError, planner.PlanError) as exc:
            log.warning("project %s season outline not written: %s", project["id"], type(exc).__name__)
            return {}

    def _song_first(self, job, project, profile, client) -> dict:
        """Song mode: the scenes follow the lyrics, so missing lyrics come first. If
        they cannot be written the storyboard is still planned from the idea and
        the button (or the render) writes them later."""
        if not self._is_song(project) or (project["options"].get("lyrics") or "").strip():
            return project
        self._progress(job, 0.1, "Menulis lirik & prompt musik…")
        try:
            song = planner.song_from_idea(client, profile["chat_model"], idea=project["prompt"],
                                          language=project["language"], seconds=int(project["target_seconds"]))
        except (ProviderError, planner.PlanError) as exc:
            log.warning("project %s lyrics not written: %s", project["id"], type(exc).__name__)
            return project
        self.repo.update_project(job["user_id"], project["id"], {"options": song})
        return self.repo.project(job["user_id"], project["id"]) or project

    def run_music_prompt(self, job: dict) -> dict:
        project, profile, client, _preset = self._context(job)
        scenes = self.repo.scenes(project["id"])
        if not scenes:
            raise JobFailed("storyboard kosong — jalankan Plan dulu")
        self._progress(job, 0.2, "Menyusun prompt musik…")
        prompt = planner.music_prompt(client, profile["chat_model"], title=project["title"], scenes=scenes,
                                      hint=(job["payload"].get("hint") or "").strip(),
                                      genre=project["options"].get("genre") or "")
        self.repo.update_project(job["user_id"], project["id"], {"options": {"music_prompt": prompt}})
        return {"music_prompt": prompt}

    # ── music made by the router ──────────────────────────────────────
    def run_music(self, job: dict) -> dict:
        """The project's song (or score) from the profile's music model, saved as
        ``music.<ext>``. The router job id goes into the job payload the moment it
        exists: after a restart (or a canceled wait) the same router job is polled
        again instead of paying for a second song, and a submit whose answer was
        lost is never sent again. A song project without scenes is planned next,
        cut to the real length of the song."""
        project, profile, client, _preset = self._context(job)
        model = (profile.get("music_model") or "").strip()
        if not model:
            raise JobFailed("profil belum memilih model musik; pilih di Settings atau upload lagu manual")
        payload = dict(job.get("payload") or {})
        ws = Workspace(self.settings.projects_dir, project["id"])
        canceled = lambda: self.repo.job_status(job["id"]) in STOPPED  # noqa: E731

        def heard(status: str, seconds: float) -> None:
            label = {"queued": "mengantre", "running": "sedang dibuat"}.get(status, status or "menunggu")
            self._progress(job, 0.25 + 0.6 * min(1.0, seconds / MUSIC_EXPECTED_SECONDS),
                           f"Model musik: lagu {label} ({int(seconds)} dtk)…")

        try:
            if payload.get("provider_job_id"):
                self._progress(job, 0.25, "Menunggu lagu dari router…")
                result = client.wait_music(payload["provider_job_id"], should_cancel=canceled, on_poll=heard)
            elif payload.get("submitting"):
                raise JobFailed("pengiriman lagu ke router terputus sebelum ada jawaban; lagu mungkin tetap dibuat. "
                                "Cek router, lalu generate lagi atau upload lagu manual.")
            else:
                project = self._music_brief(job, project, profile, client)
                opts = project["options"]
                song = self._is_song(project)
                payload.update(submitting=True, music_model=model)
                self.repo.update_job(job["id"], payload_json=dumps(payload))

                def keep(job_id: str) -> None:
                    payload["provider_job_id"] = job_id
                    self.repo.update_job(job["id"], payload_json=dumps(payload))

                self._progress(job, 0.2, "Mengirim lagu ke model musik…")
                result = client.generate_music(model, opts.get("music_prompt") or "",
                                               lyrics=(opts.get("lyrics") or "") if song else "",
                                               instrumental=not song, on_job=keep, should_cancel=canceled,
                                               on_poll=heard)
        except ProviderError as exc:
            if exc.status == 499:
                raise JobCanceled() from exc
            if exc.status != 504 and payload.get("provider_job_id"):  # the router itself failed the song
                payload["provider_failed"] = True
                self.repo.update_job(job["id"], payload_json=dumps(payload))
            raise
        self._progress(job, 0.9, "Menyimpan lagu…")
        name = self._save_song(job, ws, result.data)
        payload["saved"] = True
        self.repo.update_job(job["id"], payload_json=dumps(payload))
        options = {"music_file": name, "music_mode": "generate", "plan_after_song": False}
        self.repo.update_project(job["user_id"], project["id"], {"options": options})
        seconds = media.audible_end(ws.path(name))
        planned = False
        if self._is_song(project) and not self.repo.scenes(project["id"]):
            self.repo.create_job(job["user_id"], project["id"], "plan", {})
            planned = True
        log.info("project %s: song from %s saved (%.1fs)", project["id"], model, seconds)
        return {"music_file": name, "music_model": model, "song_seconds": round(seconds, 1), "plan_queued": planned}

    def _music_brief(self, job, project, profile, client) -> dict:
        """The project with what the music model needs: lyrics + song prompt for a
        song (written by the chat model when missing), a prompt for a score."""
        opts = project["options"]
        scenes = self.repo.scenes(project["id"])
        if self._is_song(project):
            if (opts.get("lyrics") or "").strip() and (opts.get("music_prompt") or "").strip():
                return project
            if not profile["chat_model"]:
                raise JobFailed("profil belum memilih model chat untuk menulis lirik")
            self._progress(job, 0.05, "Menulis lirik & prompt lagu…")
            if scenes:
                song = planner.song_plan(client, profile["chat_model"], title=project["title"], scenes=scenes,
                                         language=project["language"])
            else:
                song = planner.song_from_idea(client, profile["chat_model"], idea=project["prompt"],
                                              language=project["language"], seconds=int(project["target_seconds"]))
            update = {"lyrics": song["lyrics"], "music_prompt": song["music_prompt"]}
        else:
            if (opts.get("music_prompt") or "").strip():
                return project
            if not scenes:
                raise JobFailed("susun storyboard dulu: prompt musik instrumental dibuat dari scene")
            self._progress(job, 0.05, "Menyusun prompt musik…")
            update = {"music_prompt": planner.music_prompt(client, profile["chat_model"], title=project["title"],
                                                           scenes=scenes, genre=opts.get("genre") or "")}
        self.repo.update_project(job["user_id"], project["id"], {"options": update})
        return {**project, "options": {**opts, **update}}

    @staticmethod
    def _save_song(job: dict, ws, data: bytes) -> str:
        """Check the song and swap it in atomically; nothing is left behind on failure."""
        if len(data) > MUSIC_MAX_BYTES:
            raise JobFailed("file lagu dari router terlalu besar (maks 30 MB)")
        part = ws.path("tmp", f"music_{job['id']}.part")
        part.parent.mkdir(parents=True, exist_ok=True)
        try:
            part.write_bytes(data)
            try:
                ext = media.audio_ext(part)
            except media.MediaError as exc:
                raise JobFailed(f"lagu dari router tidak bisa dipakai: {exc}") from exc
            name = f"music{ext}"
            for old in ws.root.glob("music.*"):
                if old.name != name:
                    old.unlink(missing_ok=True)
            os.replace(part, ws.path(name))
            return name
        finally:
            part.unlink(missing_ok=True)

    def run_compose(self, job: dict) -> dict:
        """Re-mix only (new music / volume / subtitle option): no clip is generated.

        ``payload.partial`` builds ``preview.mp4`` from the scenes whose clip is
        ready (e.g. while provider credits are exhausted); otherwise every clip
        must exist and the result is ``final.mp4``.
        """
        project, profile, client, preset = self._context(job)
        scenes = self.repo.scenes(project["id"])
        ready = [s for s in scenes if s["clip_status"] == "done" and s["clip_version"] == s["version"]
                 and s["clip_file"]]
        partial = bool(job["payload"].get("partial"))
        if partial:
            if not ready:
                raise JobFailed("belum ada clip yang jadi")
        elif len(ready) != len(scenes):
            missing = [s["idx"] + 1 for s in scenes if s not in ready]
            raise JobFailed(f"clip scene {missing[:5]} belum jadi — pakai Lanjutkan render")
        ws = Workspace(self.settings.projects_dir, project["id"])
        if not self._is_song(project):
            self._narrate(job, project, profile, client, ready, ws, 0.0, 0.3)
        ids = {s["id"] for s in ready}
        chosen = [s for s in self.repo.scenes(project["id"]) if s["id"] in ids]
        result = self._compose(job, project, preset, chosen, ws, out_name="preview" if partial else "final",
                               tmp_dir="tmp_preview" if job["kind"] == "preview" else "tmp")
        if not partial:
            self.repo.update_project(job["user_id"], project["id"], {"status": "done"})
            self._maybe_queue_auto_post(job, project)
        return {**result, "partial": partial, "scenes_used": [s["idx"] + 1 for s in chosen]}

    def run_preview(self, job: dict) -> dict:
        """"Render sementara": ``preview.mp4`` from the clips ready right now.
        Runs in the preview lane, so it works while a render is still going."""
        job["payload"] = {**(job.get("payload") or {}), "partial": True}
        return self.run_compose(job)

    def run_edit(self, job: dict) -> dict:
        project, profile, client, preset = self._context(job)
        instruction = (job["payload"].get("instruction") or "").strip()
        if not instruction:
            raise JobFailed("instruksi edit kosong")
        if job["result"].get("edited"):  # resumed after restart: never apply the edit twice
            diff = job["result"]["edited"]
            return {**diff, **self._render(job, project, profile, client, preset, start=0.1)}
        opts = project["options"]
        current = {"title": project["title"],
                   "concept": opts.get("concept") or {},
                   "bible": {key: opts.get(f"bible_{key}") or "" for key in planner.BIBLE_KEYS},
                   "scenes": [{"location": s.get("location") or "", "visual_prompt": s["visual_prompt"],
                               "continues": s["continues"], "narration": s["narration"], "duration": s["duration"]}
                              for s in self.repo.scenes(project["id"])]}
        self._progress(job, 0.05, "Menerapkan instruksi edit…")
        board = planner.edit_storyboard(
            client, profile["chat_model"], storyboard=current, instruction=instruction,
            language=project["language"], clip_seconds=self._clip_limit(profile),
            limit_seconds=int(preset["max_seconds"]), aspect=preset["aspect"], song=self._is_song(project),
            genre=opts.get("genre") or genres.DEFAULT,
            fixed_clip=planner.fixed_clip(profile.get("video_model") or ""),
        )
        diff = self.repo.replace_scenes(project["id"], board["scenes"])
        # an edit instruction may change the bible on purpose, also in a later episode
        options = _bible_options({**board, "series": {}}, {**opts, "episode": 1, "episodes": 1})
        if board.get("music_prompt"):
            options["music_prompt"] = board["music_prompt"]
        if options:
            self.repo.update_project(job["user_id"], project["id"], {"options": options})
        self.repo.update_job(job["id"], result={"edited": diff})
        project = self.repo.project(job["user_id"], project["id"]) or project
        result = self._render(job, project, profile, client, preset, start=0.1)
        return {**diff, **result}

    # ── render ─────────────────────────────────────────────────────────
    def run_render(self, job: dict) -> dict:
        project, profile, client, preset = self._context(job)
        return self._render(job, project, profile, client, preset, start=0.0)

    def run_regenerate(self, job: dict) -> dict:
        # The API bumps the scene version when queuing, so a resumed job does
        # not regenerate twice; rendering skips every up-to-date scene.
        project, profile, client, preset = self._context(job)
        if job["payload"].get("only"):
            return self._regenerate_only(job, project, profile, client, preset, int(job["payload"]["idx"]))
        return self._render(job, project, profile, client, preset, start=0.0)

    def _regenerate_only(self, job, project, profile, client, preset, idx: int) -> dict:
        """Make one scene's clip again and stop: no other unfinished scene is made,
        nothing is narrated or merged (the final video waits for a render)."""
        if not profile["video_model"]:
            raise JobFailed("profil belum memilih model video")
        scenes = self.repo.scenes(project["id"])
        target = next((s for s in scenes if s["idx"] == idx), None)
        if target is None:
            raise JobFailed(f"scene {idx + 1} tidak ditemukan")
        ws = Workspace(self.settings.projects_dir, project["id"])
        self.repo.update_project(job["user_id"], project["id"], {"status": "rendering"})
        try:
            project = self._ensure_song(job, project, profile, client, scenes)
            self._generate_clips(job, project, profile, client, preset, scenes, ws, 0.0, 0.95, only={target["id"]})
        except Exception:
            self.repo.update_project(job["user_id"], project["id"], {"status": "error"})
            raise
        self.repo.update_project(job["user_id"], project["id"], {"status": "planned"})
        return {"scene": idx, "only": True}

    def _render(self, job, project, profile, client, preset, *, start: float) -> dict:
        if not profile["video_model"]:
            raise JobFailed("profil belum memilih model video")
        scenes = self.repo.scenes(project["id"])
        if not scenes:
            raise JobFailed("storyboard kosong — jalankan Plan dulu")
        ws = Workspace(self.settings.projects_dir, project["id"])
        self.repo.update_project(job["user_id"], project["id"], {"status": "rendering"})
        try:
            project = self._ensure_song(job, project, profile, client, scenes)
            self._generate_clips(job, project, profile, client, preset, scenes, ws, start, 0.65)
            scenes = self.repo.scenes(project["id"])
            if not self._is_song(project):  # song mode: the lyrics are the voice, no TTS
                self._narrate(job, project, profile, client, scenes, ws, 0.65, 0.8)
            scenes = self.repo.scenes(project["id"])
            # Re-read options: music may have been uploaded (or the volume /
            # subtitle switches changed) while the clips were generating.
            project = self.repo.project(job["user_id"], project["id"]) or project
            result = self._compose(job, project, preset, scenes, ws)
        except Exception:
            self.repo.update_project(job["user_id"], project["id"], {"status": "error"})
            raise
        self.repo.update_project(job["user_id"], project["id"], {"status": "done"})
        self._maybe_queue_auto_post(job, project)
        return result

    def _maybe_queue_auto_post(self, job: dict, project: dict) -> None:
        """If auto-post to YouTube is enabled on this project, queue a publish job automatically."""
        opts = project.get("options") or {}
        if not opts.get("auto_post_youtube"):
            return
        user_id, project_id = job["user_id"], project["id"]
        posts = self.repo.social_posts_for_project(user_id, project_id, platform="youtube")
        draft = next((p for p in posts if not p.get("external_id") and p.get("status") in ("draft", "failed")), None)
        if draft is None:
            if any(p.get("external_id") for p in posts):
                return
            default_acc = self.repo.default_social_account(user_id, "youtube")
            if not default_acc:
                return
            defaults = pub_service.get_user_youtube_defaults(self.repo.db, user_id)
            payload = pub_service.normalize_post_payload(
                defaults,
                fallback_title=project.get("title") or f"Video #{project_id}",
                default_lang=project.get("language") or "id-ID",
            )
            draft = self.repo.create_social_post(
                user_id, project_id, account_id=default_acc["id"], platform="youtube", status="draft", payload=payload,
            )
        if not draft.get("account_id"):
            default_acc = self.repo.default_social_account(user_id, "youtube")
            if not default_acc:
                return
            self.repo.update_social_post(user_id, draft["id"], account_id=default_acc["id"])
        self.repo.create_job(user_id, project_id, "publish", {"post_id": draft["id"], "platform": "youtube"})

    def run_publish(self, job: dict) -> dict:
        post_id = int((job.get("payload") or {}).get("post_id") or 0)
        if not post_id:
            raise JobFailed("post_id publish tidak ditemukan")
        try:
            updated = pub_service.publish_youtube_post(
                self.repo,
                self.box,
                self.youtube_client,
                self.settings.projects_dir,
                job["user_id"],
                post_id,
                on_progress=lambda pct, msg: self._progress(job, pct, msg),
                is_canceled=lambda: self.repo.job_status(job["id"]) in STOPPED,
            )
        except InterruptedError as exc:
            raise JobCanceled() from exc
        except YouTubeError as exc:
            raise JobFailed(exc.message) from exc
        return {
            "post_id": updated["id"],
            "status": updated["status"],
            "external_id": updated.get("external_id") or "",
            "external_url": updated.get("external_url") or "",
            "studio_url": updated.get("studio_url") or "",
        }

    def _ensure_song(self, job, project, profile, client, scenes) -> dict:
        """Song mode: fill in missing lyrics / music prompt before any clip is billed,
        since each clip is directed by the lines sung during it. Lyrics the user
        already has are kept."""
        opts = project["options"]
        if not self._is_song(project):
            return project
        lyrics, prompt = (opts.get("lyrics") or "").strip(), (opts.get("music_prompt") or "").strip()
        if lyrics and prompt:
            return project
        if lyrics:
            total = int(round(sum(float(s["duration"]) for s in scenes)))
            update = {"music_prompt": planner.song_prompt(
                style=f'Song for the video "{project["title"] or project["prompt"][:80]}"', vocal="",
                lyrics=lyrics, total=total)}
        else:
            if not profile["chat_model"]:
                raise JobFailed("profil belum memilih model chat (dibutuhkan untuk membuat lirik)")
            self._progress(job, self.repo.job(job["id"])["progress"], "Menulis lirik & prompt musik…")
            update = planner.song_plan(client, profile["chat_model"], title=project["title"], scenes=scenes,
                                       language=project["language"])
        self.repo.update_project(job["user_id"], project["id"], {"options": update})
        return self.repo.project(job["user_id"], project["id"]) or project

    # clips ------------------------------------------------------------
    def _generate_clips(self, job, project, profile, client, preset, scenes, ws, p0, p1, only: set | None = None) -> None:
        todo_ids = {s["id"] for s in scenes if not (s["clip_status"] == "done" and s["clip_version"] == s["version"]
                                                     and s["clip_file"] and self._real_clip(ws, s))}
        if only is not None:  # one scene on its own: the scenes after it wait for a render
            todo_ids &= only
        if not todo_ids:
            return
        continuity = bool(project["options"].get("continuity"))
        # With a story bible the planner marks which shots continue the previous
        # one; only those start from its last frame (a new location must not
        # inherit the old background). Older projects seed every scene.
        bible = planner.has_bible(project["options"])
        chains = clip_chains(scenes, continuity=continuity, bible=bible)
        # Chains are independent and run side by side; scenes inside a chain wait
        # for the previous clip (its last frame seeds the next one).
        work_chains = [c for c in chains if any(s["id"] in todo_ids for s in c)]
        state = {"done": 0, "running": 0, "total": len(todo_ids)}
        lock = threading.Lock()
        stop = threading.Event()  # first failure: no chain starts a new (billed) clip

        def report(note: str) -> None:
            with lock:
                n, running, total = state["done"], state["running"], state["total"]
            extra = f" · {running} berjalan paralel" if running > 1 else ""
            self._progress(job, p0 + (p1 - p0) * n / total, f"{note}{extra}")

        def run_chain(chain: list[dict]) -> None:
            remade = False  # the previous clip of this chain changed in this job
            counting: dict = {}  # rig per counted noun, built once a clip of the chain ends right
            anchor: bytes | None = None  # chain[0]'s last frame: colour/exposure anchor for all continuing hops

            def chain_anchor() -> bytes | None:
                nonlocal anchor
                if anchor is not None or not chain:
                    return anchor
                head = next((s for s in self.repo.scenes(project["id"]) if s["id"] == chain[0]["id"]), None)
                if head and head.get("clip_file") and ws.path(head["clip_file"]).exists():
                    try:
                        frame = media.last_frame_png(ws.path(head["clip_file"]),
                                                     ws.path("frames", f"scene_{head['idx']}_last.png"))
                        anchor = frame.read_bytes()
                    except media.MediaError:
                        pass
                return anchor

            for scene in chain:
                if stop.is_set():
                    return
                if only is not None and scene["id"] not in only:
                    remade = False  # never remade along with it: that is what "only this scene" means
                    continue
                if scene["id"] not in todo_ids:
                    if not remade or not self._seed_went_stale(project, scene, ws):
                        remade = False
                        continue
                    # Its seed was replaced and it no longer connects. Bumping the
                    # version first lets a resumed job finish the remake.
                    scene = {**scene, "version": scene["version"] + 1}
                    self.repo.update_scene(scene["id"], version=scene["version"])
                    with lock:
                        state["total"] += 1
                remade = True
                seed = None
                ref = chain_anchor() if continuity and chain and scene["idx"] > chain[0]["idx"] else None
                if continuity and scene["idx"] > 0 and (scene.get("continues") or not bible):
                    prev = next((s for s in self.repo.scenes(project["id"]) if s["idx"] == scene["idx"] - 1), None)
                    if prev and prev.get("clip_file") and ws.path(prev["clip_file"]).exists():
                        frame = media.last_frame_png(ws.path(prev["clip_file"]),
                                                     ws.path("frames", f"scene_{prev['idx']}_last.png"))
                        seed = frame.read_bytes()
                        if ref is not None:
                            seed = media.match_image_colour(seed, ref)
                with lock:
                    state["running"] += 1
                try:
                    # A continuing counting shot starts and ends on frames drawn with
                    # the exact count, so one wrong clip is not carried into the next.
                    compact = seed is not None and self._uses_counting_prompt(project, scene, ws)
                    drawn = (self._rig_frames(job, project, profile, client, chain, scene, ws, counting)
                             if seed is not None else None)
                    if drawn:
                        seed, last = drawn
                        if ref is not None:
                            if seed is not None:
                                seed = media.match_image_colour(seed, ref)
                            if last is not None:
                                last = media.match_image_colour(last, ref)
                    elif compact:
                        last = None  # its own last frame is a hug, not a drawn row: no end frame to aim at
                    else:
                        seed, last = self._keyframes(job, project, profile, client, preset, scene, ws, seed,
                                                     anchor=ref)
                    if compact:
                        last = None
                    self._generate_one(job, project, profile, client, preset, scene, ws, seed, last)
                    self._retake_broken(job, project, profile, client, preset, scene, ws, seed, last)
                except BaseException:
                    stop.set()
                    raise
                finally:
                    with lock:
                        state["running"] -= 1
                with lock:
                    state["done"] += 1
                    n, total = state["done"], state["total"]
                report(f"Clip {n}/{total} selesai")

        # One clip at a time unless the project opts in: the phone server cannot
        # take several video jobs at once. SAV_CLIP_CONCURRENCY caps the opt-in.
        limit = self.settings.clip_concurrency if project["options"].get("parallel_clips") else 1
        lanes = max(1, min(limit, len(work_chains)))
        report(f"Generate {len(todo_ids)} clip" + (f" ({lanes} jalur paralel)" if lanes > 1 else "") + "…")
        if lanes == 1:
            for chain in work_chains:
                run_chain(chain)
            return
        errors: list[BaseException] = []
        with ThreadPoolExecutor(lanes) as pool:
            for future in [pool.submit(run_chain, c) for c in work_chains]:
                try:
                    future.result()
                except BaseException as exc:  # noqa: BLE001 — re-raised below, cancel wins
                    errors.append(exc)
        if errors:
            raise next((e for e in errors if isinstance(e, JobCanceled)), errors[0])

    def _generate_one(self, job, project, profile, client, preset, scene, ws, seed, last=None) -> None:
        self.repo.update_scene(scene["id"], clip_status="running", clip_error=None)
        last_error = None
        started = time.monotonic()  # generation time shown per clip (includes retries/back-off)
        for attempt in range(1, CLIP_ATTEMPTS + 1):
            try:
                video = self._request_clip(job, project, profile, client, preset, scene, ws, seed, last)
                name = f"clips/scene_{scene['idx']}_v{scene['version']}.{video.ext}"
                ws.path(name).write_bytes(video.data)
                self._keep_prompt(ws, name, video)
                got = media.video_seconds(ws.path(name))  # a real video, not a still or an empty file
                asked = self._clip_seconds(project, profile, scene, ws)
                if abs(got - asked) > 1.0:
                    # seen live: muse made 10 s clips for 6 s slots and the song ran 7 s ahead of the picture
                    log.warning("scene %s: video model returned %.1fs, asked %ss", scene["idx"], got, asked)
                self.repo.update_scene(scene["id"], clip_status="done", clip_file=name,
                                       clip_version=scene["version"], clip_error=None,
                                       clip_gen_seconds=round(time.monotonic() - started, 1), clip_attempts=attempt)
                log.info("scene %s clip done in %.0fs (attempt %s)", scene["idx"], time.monotonic() - started, attempt)
                return
            except ProviderError as exc:
                last_error = exc.message
                if exc.status == 499:
                    raise JobCanceled() from exc
                if not exc.retryable:
                    break
            except media.MediaError as exc:
                last_error = f"file video tidak valid: {exc}"
            log.warning("scene %s attempt %s failed: %s", scene["idx"], attempt,
                        " ".join((last_error or "").split())[:300])
            if attempt < CLIP_ATTEMPTS:
                delay = CLIP_RETRY_DELAYS[min(attempt, len(CLIP_RETRY_DELAYS)) - 1]
                snippet = " ".join((last_error or "").split())[:220]
                self._progress(job, self.repo.job(job["id"])["progress"],
                               f"Scene {scene['idx'] + 1} gagal ({snippet}), coba lagi dalam {delay} detik…")
                self._sleep(job, delay)
        self.repo.update_scene(scene["id"], clip_status="failed", clip_error=(last_error or "gagal")[:300])
        raise JobFailed(f"Scene {scene['idx'] + 1} gagal: {last_error}")

    def _request_clip(self, job, project, profile, client, preset, scene, ws, seed, last=None):
        seconds = self._clip_seconds(project, profile, scene, ws)
        placings = []
        if self._is_song(project):
            start, end = self._scene_span(project, scene, ws)
            placings = planner.placing_times(project["options"].get("lyrics") or "", start, end)
        parts = planner.clip_prompt_parts(project["options"], scene["visual_prompt"],
                                          sung=self._sung_during(project, scene, ws), seeded=seed is not None,
                                          previous=self._previous_shot(project, scene),
                                          correction=scene.get("correction") or "",
                                          ends_on_image=last is not None and seed is not None,
                                          location=scene.get("location") or "", placings=placings, seconds=seconds)
        limit = planner.prompt_limit(profile["video_model"])
        prompt = planner.fit_prompt(parts, limit)
        compact = self._counting_prompt(project, scene, ws, seed, placings, seconds)
        if compact:
            prompt = compact
            log.info("scene %s: compact counting prompt (%s chars)", scene["idx"], len(prompt))
        sent = {"prompt": prompt, "compact": bool(compact)}
        full = planner.prompt_sizes(parts)[0]
        if len(prompt) < full:
            log.info("scene %s prompt trimmed %s -> %s chars (model limit %s)", scene["idx"], full, len(prompt), limit)

        def waiting(busy: int, again: bool) -> None:
            self._progress(job, self.repo.job(job["id"])["progress"],
                           f"Scene {scene['idx'] + 1}: menunggu giliran generate video "
                           f"({busy}/{self.video_gate.capacity()} slot dipakai)…")

        with self.video_gate.slot(on_wait=waiting) as waited:
            if waited:
                self._progress(job, self.repo.job(job["id"])["progress"], f"Scene {scene['idx'] + 1}: generate video…")
            video = self._generate_video(job, project, profile, client, preset, prompt, seconds, seed, last)
        video.sent = sent  # what was asked, kept next to the clip (see _keep_prompt)
        return video

    @staticmethod
    def _keep_prompt(ws, name: str, video) -> None:
        """The prompt a clip was made from, beside it: what the next shot starts from
        depends on it (a compact counting clip ends in a hug), and it shows what was asked."""
        sent = getattr(video, "sent", None)
        if sent:
            ws.path(f"{name}.json").write_text(json.dumps(sent, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def _made_compact(ws, clip_file: str | None) -> bool:
        if not clip_file:
            return False
        try:
            data = json.loads(ws.path(f"{clip_file}.json").read_text(encoding="utf-8"))
            if not data.get("compact"):
                return False
            prompt = data.get("prompt") or ""
            return (not prompt) or ("kneels between" in prompt) or ("kneels beside" in prompt)
        except (OSError, ValueError):
            return False

    def _counting_prompt(self, project, scene, ws, seed, placings, seconds) -> str | None:
        """The short song-timed counting prompt (see :func:`planner.counting_clip_prompt`)
        for a counting shot that starts on the previous clip; it ends in a hug, so the
        next counting shot starts from one."""
        if seed is None or not self._is_song(project) or not placings:
            return None
        start, end = self._scene_span(project, scene, ws)
        words = planner.sung_numbers(project["options"].get("lyrics") or "", start, end)
        prev = next((s for s in self.repo.scenes(project["id"]) if s["idx"] == scene["idx"] - 1), None)
        from_hug = bool(prev and self._made_compact(ws, prev.get("clip_file")))  # how that clip really ended
        return planner.counting_clip_prompt(project["options"], scene["visual_prompt"], placings=placings,
                                            sung_numbers=words, from_hug=from_hug,
                                            correction=scene.get("correction") or "", seconds=seconds)

    def _uses_counting_prompt(self, project, scene, ws) -> bool:
        """Whether a scene was (or will be) made with the compact counting prompt."""
        if not (scene.get("continues") and project["options"].get("continuity") and self._is_song(project)):
            return False
        start, end = self._scene_span(project, scene, ws)
        lyrics = project["options"].get("lyrics") or ""
        placings = planner.placing_times(lyrics, start, end)
        return bool(placings) and planner.counting_clip_prompt(
            project["options"], scene["visual_prompt"], placings=placings,
            sung_numbers=planner.sung_numbers(lyrics, start, end)) is not None

    def _generate_video(self, job, project, profile, client, preset, prompt, seconds, seed, last):
        return client.generate_video(
            profile["video_model"], prompt,
            seconds=seconds,
            aspect_ratio=preset["model_aspect"], image_png=seed, last_png=last if seed is not None else None,
            enable_audio=bool(project["options"].get("keep_clip_audio")),
            should_cancel=lambda: self.repo.job_status(job["id"]) in STOPPED,
        )

    def _previous_shot(self, project: dict, scene: dict) -> str:
        prev = next((s for s in self.repo.scenes(project["id"]) if s["idx"] == scene["idx"] - 1), None)
        return prev["visual_prompt"] if prev else ""

    def _previous_clip(self, project: dict, scene: dict, ws) -> Path | None:
        prev = next((s for s in self.repo.scenes(project["id"]) if s["idx"] == scene["idx"] - 1), None)
        return ws.path(prev["clip_file"]) if prev and prev.get("clip_file") else None

    def _seed_went_stale(self, project: dict, scene: dict, ws) -> bool:
        prev = self._previous_clip(project, scene, ws)
        try:
            return bool(prev) and media.seam_gap(prev, ws.path(scene["clip_file"])) > media.SEAM_BREAK
        except media.MediaError:
            return False

    def _end_state_problems(self, job, profile, client, scene, clip: Path, checks: dict | None) -> list[str] | None:
        """What the clip's last frame lacks compared to its END. It seeds the next
        clip, so whatever is lost here stays lost. ``None`` when the chat model gave
        no usable answer after a few tries: unknown, never "fine"."""
        if not checks or not self._vision_models(profile):
            return []
        frame = clip.with_name(f"{clip.stem}_end.jpg")
        try:
            media.last_frame_png(clip, frame)
        except media.MediaError:
            log.warning("scene %s end state check skipped: last frame unreadable", scene["idx"])
            frame.unlink(missing_ok=True)
            return None
        try:
            found = self._frame_problems(job, profile, client, scene, frame, checks)
            if found is None and checks.get("count") and (checks.get("visible") or checks.get("held")):
                # seen live: the full question timed out three times while a count-only one, the
                # same as the mid-clip checks, was answered; the row is what the next shot starts from
                log.info("scene %s end check: asking for the row count only", scene["idx"])
                found = self._frame_problems(job, profile, client, scene, frame,
                                             {"count": checks["count"], "noun": checks["noun"], "visible": []})
            return found
        finally:
            frame.unlink(missing_ok=True)

    def _step_problems(self, job, project, profile, client, scene, clip: Path, ws) -> list[str]:
        """Frames between the placings of a shot that places several counted objects
        (song mode): a wrong count there is two objects placed at once or one lost,
        even when the end comes out right. Unanswered checks count as fine: a retake
        is never billed on a guess."""
        if not self._is_song(project) or not self._vision_models(profile):
            return []
        start, end = self._scene_span(project, scene, ws)
        placings = planner.placing_times(project["options"].get("lyrics") or "", start, end)
        try:
            checks = planner.step_checks(scene["visual_prompt"], placings, media.duration(clip))
        except media.MediaError:
            return []
        found: list[str] = []
        for at, want, noun in checks:
            frame = clip.with_name(f"{clip.stem}_at{int(at * 100)}.jpg")
            try:
                media.frame_at(clip, at, frame)
                reply = self._ask_frame(job, profile, client, scene, frame,
                                        planner.end_question({"count": want, "noun": noun, "visible": []}),
                                        delays=STEP_CHECK_DELAYS)
            except media.MediaError:
                continue
            finally:
                frame.unlink(missing_ok=True)
            if reply is not None:
                found += planner.step_problems(at, want, noun, reply)
        if checks:
            log.info("scene %s step checks at %s: %s", scene["idx"], [c[0] for c in checks], found or "ok")
        return found

    def _frame_problems(self, job, profile, client, scene, frame: Path, checks: dict | None) -> list[str] | None:
        """Ask the vision model (else the chat model) what one frame shows against
        ``checks``; ``None`` when it gave no usable answer after a few tries."""
        if not checks or not self._vision_models(profile):
            return []
        reply = self._ask_frame(job, profile, client, scene, frame, planner.end_question(checks))
        return None if reply is None else planner.end_problems(checks, reply)

    @staticmethod
    def _vision_models(profile: dict) -> list[str]:
        """Models that read frames, in the order they are tried: the vision model
        (else the chat model), then the profile's fallbacks."""
        out = []
        for name in [profile.get("vision_model") or profile.get("chat_model") or "",
                     *(profile.get("vision_fallbacks") or "").split(",")]:
            name = name.strip()
            if name and name not in out:
                out.append(name)
        return out

    def _ask_frame(self, job, profile, client, scene, frame: Path, question: str,
                   delays: tuple = None) -> dict | None:
        """A vision model's JSON answer about one frame; ``None`` when none gave a
        usable answer after a few rounds. Each round tries every vision model in
        turn, starting with the one that answered last in this job. Seen live
        (project 19): 115 checks failed with 404/500/403 from one model while
        another answered every frame right within seconds."""
        models = self._vision_models(profile)
        if not models:
            return None
        good = self._vision_ok.get(job["id"])
        if good in models:
            models = [good] + [m for m in models if m != good]
        delays = END_CHECK_DELAYS if delays is None else delays
        mime = "image/png" if frame.suffix == ".png" else "image/jpeg"
        image = f"data:{mime};base64," + base64.b64encode(frame.read_bytes()).decode("ascii")
        for attempt in range(len(delays) + 1):
            if attempt:
                self._sleep(job, delays[attempt - 1])
            for model in models:
                try:
                    reply = client.chat(model, [{"role": "user", "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": image}}]}], temperature=0)
                    answer = planner.extract_json(reply)
                    self._vision_ok[job["id"]] = model
                    return answer
                except ProviderError as exc:
                    if exc.status == 499:
                        raise
                    reason = f"provider {exc.status}"
                except planner.PlanError:
                    reason = "no JSON answer"
                log.warning("scene %s frame check attempt %s failed (%s, %s)", scene["idx"], attempt + 1, model, reason)
        return None

    # counting rig -------------------------------------------------------
    def _rig_frames(self, job, project, profile, client, chain, scene, ws, state: dict):
        """(first, last) frames drawn by :mod:`rig` for a continuing counting shot,
        from the latest clip of the sequence that was checked to end right (so
        usually the previous clip itself: its own last frame, never an older pose).
        ``None`` → the usual frames.

        A last frame is drawn only for a single placing: seen live, a drawn row
        spaced unlike the one the model laid out made it drag five apples into new
        spots in the last second. It is skipped too when the shot counts what is
        left in the container, which the rig cannot take out."""
        counts = planner.row_counts(scene["visual_prompt"]) if self._counts_objects(project) else None
        if not counts or not self._vision_models(profile):
            return None
        if planner.row_kinds(scene["visual_prompt"]):
            # The rig copies the newest object into the next spots, which only works when every
            # object is the same. Seen live (project 24, scenes 16-22): a row of different animal
            # figurines got cloned elephants where a tiger and an iguana belonged.
            log.info("scene %s: no rig frames, the row holds different objects", scene["idx"])
            return None
        first, final, noun = counts
        made = self._build_rig(job, project, profile, client, chain, scene, ws, state, noun)
        if made is None or not made.count <= first <= final <= made.capacity:
            return None
        held = bool((planner.end_checks(scene["visual_prompt"]) or {}).get("held"))
        if held and made.count != first:
            return None  # its container would still show the older count
        out = []
        for kind, count in (("start", first), ("end", final)):
            if kind == "end" and (final - first != 1 or held):
                out.append(None)
                continue
            path = ws.path("keyframes", f"scene_{scene['idx']}_v{scene['version']}_rig_{kind}.png")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(rig.compose(made, count))
            out.append(path.read_bytes())
        log.info("scene %s: rig frames %s -> %s %s%s", scene["idx"], first, final, noun,
                 "" if out[1] else " (no drawn end)")
        return out[0], out[1]

    def _build_rig(self, job, project, profile, client, chain, scene, ws, state: dict, noun: str):
        """A rig from the latest earlier clip of the chain whose end was checked and
        counted right (a container the vision model did not recognise does not
        matter here) with a row of ``noun``; each clip is looked at once per job."""
        total = max((c[1] for s in chain if (c := planner.row_counts(s["visual_prompt"])) and c[2] == noun),
                    default=0)
        current = {s["id"]: s for s in self.repo.scenes(project["id"])}
        rigs = state.setdefault("_rigs", {})
        for s in reversed([current[c["id"]] for c in chain if c["idx"] < scene["idx"] and c["id"] in current]):
            checks = planner.end_checks(s["visual_prompt"])
            if (s["clip_status"] != "done" or not planner.count_right(s.get("clip_error")) or not s.get("clip_file")
                    or not ws.path(s["clip_file"]).exists() or not checks or checks["noun"] != noun
                    or not checks["count"]):
                continue
            if s["clip_file"] not in rigs:
                self._progress(job, self.repo.job(job["id"])["progress"],
                               f"Scene {scene['idx'] + 1}: menyiapkan frame hitungan dari scene {s['idx'] + 1}…")
                rigs[s["clip_file"]] = self._rig_from(job, profile, client, s, ws, checks, total)
            if rigs[s["clip_file"]] is not None:
                return rigs[s["clip_file"]]
        return None

    def _rig_from(self, job, profile, client, scene, ws, checks: dict, total: int):
        clip = ws.path(scene["clip_file"])
        try:
            after = media.last_frame_png(clip, ws.path("frames", f"scene_{scene['idx']}_last.png"))
            before = media.first_frame_png(clip, ws.path("frames", f"scene_{scene['idx']}_first.png"))
            width, height = media.image_size(after)
        except media.MediaError:
            return None
        container = next(iter(checks.get("visible") or []), None)
        reply = self._ask_frame(job, profile, client, scene, after, planner.boxes_question(checks["noun"], container),
                                delays=STEP_CHECK_DELAYS)
        if reply is None:
            return None
        boxes = rig.parse_boxes(reply.get("objects"), width, height)
        if len(boxes) != checks["count"]:
            log.info("scene %s rig: %s boxes for %s %s", scene["idx"], len(boxes), checks["count"], checks["noun"])
            return None
        holder = rig.parse_boxes([reply.get("container")], width, height)
        surface = rig.parse_boxes([reply.get("surface")], width, height)
        try:
            made = rig.build(after.read_bytes(), before.read_bytes(), boxes, holder[0] if holder else None,
                             total=total, surface=surface[0] if surface else None,
                             toward=planner.row_side(scene["visual_prompt"]))
            sample = ws.path("keyframes", f"rig_scene_{scene['idx']}_full.png")
            sample.parent.mkdir(parents=True, exist_ok=True)
            sample.write_bytes(rig.compose(made, made.capacity))
        except rig.RigError as exc:
            log.info("scene %s rig not usable: %s", scene["idx"], exc)
            return None
        # the fullest row it can draw must read right too (a wrong box shows here)
        found = self._frame_problems(job, profile, client, scene, sample,
                                     {"count": made.capacity, "noun": checks["noun"], "visible": []})
        if found:
            log.info("scene %s rig rejected: %s", scene["idx"], ", ".join(found))
            return None
        log.info("scene %s rig ready: %s -> %s %s", scene["idx"], made.count, made.capacity, checks["noun"])
        return made

    # keyframes ----------------------------------------------------------
    def _location_reference(self, project: dict, scene: dict, ws) -> tuple[bytes, bool] | None:
        """Visual reference frame from an earlier finished clip in the SAME named
        location AND same camera framing (``same_angle=True``, e.g. returning to
        the opening wide shot for the closing celebration, or resetting a locked
        high-angle table to bare between Round 1 and Round 2).

        Different camera angles (e.g. front eye-level -> 50-degree high-angle)
        are intentionally skipped: image editors repaint faces from scratch when
        rotating the viewpoint, drifting stylized 3D characters toward
        photorealism and misplacing furniture."""
        loc = (scene.get("location") or "").strip().lower()
        if not loc or not project["options"].get("continuity"):
            return None
        ordered = [
            s for s in self.repo.scenes(project["id"])
            if s["idx"] < scene["idx"]
            and (s.get("location") or "").strip().lower() == loc
            and s.get("clip_file") and ws.path(s["clip_file"]).exists()
        ]
        if not ordered:
            return None
        want_tags = planner._framing_tags(scene["visual_prompt"])
        same = next((s for s in ordered if planner._framing_tags(s["visual_prompt"]) == want_tags), None)
        if same is None:
            return None
        try:
            clip = ws.path(same["clip_file"])
            out = ws.path("frames", f"scene_{same['idx']}_first.png")
            frame = media.first_frame_png(clip, out)
            return frame.read_bytes(), True
        except media.MediaError:
            return None

    def _keyframes(self, job, project, profile, client, preset, scene, ws, seed, *, anchor: bytes | None = None):
        """(first, last) frame for the clip. With an image model, a shot with no frame
        to start from gets a checked first frame (derived via image-edit from an
        earlier clip in the same location when available, else drawn from START),
        and a counting step gets a checked last frame edited from its first one, so
        the video model only moves between two right pictures. Anything that fails → the plain clip."""
        if not profile.get("image_model"):
            return seed, None
        shot, opts = scene["visual_prompt"], project["options"]
        if seed is None:
            loc_ref = (self._location_reference(project, scene, ws)
                       if scene["idx"] > 0 and planner.has_bible(opts) else None)
            if loc_ref is not None:
                ref_png, same_angle = loc_ref
                checks = planner.start_checks(shot) if self._counts_objects(project) else None
                if same_angle and checks is None:
                    # Clean reset to the exact same angle & bare scene (e.g. Round 2 table reset
                    # reusing S00's first frame): skip image editing so faces stay 100% pixel-exact.
                    seed = ref_png
                else:
                    width, height = preset["width"], preset["height"]
                    size = _image_size(width, height)
                    seed = self._keyframe(
                        job, profile, client, scene, ws, "start", checks, (width, height),
                        lambda fix="": client.edit_image(
                            profile["image_model"], ref_png,
                            planner.reframe_start_prompt(opts, shot, scene.get("location") or "",
                                                         same_angle=same_angle) + fix,
                            size=size,
                        ),
                        ref_seed=ref_png if same_angle else None,
                        anchor=ref_png,
                    )
            elif self._counts_objects(project):
                # A later non-counting cut without a same-location visual reference
                # (e.g. closing celebration wide shot) stays on the video model's own
                # look instead of introducing a text-to-image model's different contrast.
                if scene["idx"] > 0 and not planner.moves_objects(shot):
                    ordered = self.repo.scenes(project["id"])
                    following_moves = False
                    for later in ordered:
                        if later["idx"] <= scene["idx"]:
                            continue
                        if not later.get("continues"):
                            break
                        if planner.moves_objects(later["visual_prompt"]):
                            following_moves = True
                            break
                    if not following_moves:
                        return None, None
                checks = planner.start_checks(shot)
                if not (checks and planner.has_bible(opts)):
                    return None, None
                if scene["idx"] > 0 and not checks.get("count"):
                    return None, None
                width, height = preset["width"], preset["height"]
                size = _image_size(width, height)
                seed = self._keyframe(job, profile, client, scene, ws, "start", checks, (width, height),
                                      lambda fix="": client.generate_image(profile["image_model"],
                                                                           planner.start_frame_prompt(
                                                                               opts, shot, scene.get("location") or "")
                                                                           + fix, size=size))
            if seed is None:
                return None, None
        if not self._counts_objects(project) or not planner.moves_objects(shot):
            return seed, None
        checks = planner.sequence_checks(self.repo.scenes(project["id"]), scene)
        if not checks:
            return seed, None
        frame = ws.path("keyframes", f"scene_{scene['idx']}_seed.png")
        frame.parent.mkdir(parents=True, exist_ok=True)
        frame.write_bytes(seed)
        try:
            size = media.image_size(frame)
        except media.MediaError:
            return seed, None
        edit_size = _image_size(*size)
        last = self._keyframe(job, profile, client, scene, ws, "end", checks, size,
                              lambda fix="": client.edit_image(profile["image_model"], seed,
                                                               planner.end_frame_prompt(opts, shot) + fix,
                                                               size=edit_size),
                              ref_seed=seed, anchor=anchor or seed)
        return seed, last

    def _keyframe(self, job, profile, client, scene, ws, kind: str, checks: dict, size: tuple[int, int],
                  make, *, ref_seed: bytes | None = None, anchor: bytes | None = None) -> bytes | None:
        """One keyframe, made at most ``KEYFRAME_TRIES`` times until the chat model
        confirms it shows ``checks``; kept per scene version so a resumed job
        reuses it. ``None`` when no try passed (or the check could not run)."""
        path = ws.path("keyframes", f"scene_{scene['idx']}_v{scene['version']}_{kind}.png")
        if path.exists():
            data = path.read_bytes()
            return media.match_image_colour(data, anchor) if anchor is not None else data
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = path.with_suffix(".raw")
        label = "awal" if kind == "start" else "akhir"
        fix = ""  # what the last drawing got wrong, for the next try
        provider_errors = 0
        for attempt in range(1, KEYFRAME_TRIES + 1):
            self._progress(job, self.repo.job(job["id"])["progress"],
                           f"Scene {scene['idx'] + 1}: membuat frame {label} ({attempt}/{KEYFRAME_TRIES})…")
            try:
                raw.write_bytes(make(fix))
                media.fit_image(raw, path, *size)
                provider_errors = 0
            except ProviderError as exc:
                if exc.status == 499:
                    raise JobCanceled() from exc
                log.warning("scene %s %s keyframe attempt %s failed (%s): %s", scene["idx"], kind, attempt, exc.status,
                            " ".join((exc.message or "").split())[:220])
                provider_errors += 1
                if not exc.retryable or provider_errors >= KEYFRAME_PROVIDER_FAILS:
                    break
                continue
            except media.MediaError:
                log.warning("scene %s %s keyframe attempt %s unreadable", scene["idx"], kind, attempt)
                continue
            finally:
                raw.unlink(missing_ok=True)
            if anchor is not None:
                path.write_bytes(media.match_image_colour(path.read_bytes(), anchor))
            if ref_seed is not None:
                drift = media.image_framing_drift(ref_seed, path.read_bytes())
                if drift > media.KEYFRAME_FRAMING_BREAK:
                    log.info("scene %s %s keyframe attempt %s rejected: framing drift %.1f", scene["idx"], kind,
                             attempt, drift)
                    fix = (" Keep the exact same wide camera framing, zoom level, and full headroom "
                           "as the input image; do not crop or zoom in.")
                    path.unlink(missing_ok=True)
                    continue
            problems = self._frame_problems(job, profile, client, scene, path, checks)
            if problems == []:
                log.info("scene %s %s keyframe ok (attempt %s)", scene["idx"], kind, attempt)
                return path.read_bytes()
            log.info("scene %s %s keyframe attempt %s rejected: %s", scene["idx"], kind, attempt,
                     ", ".join(problems) if problems else "not checked")
            if problems:
                fix = " " + (planner.frame_fix_note(problems) or "")
            path.unlink(missing_ok=True)  # unchecked (vision model down) is tried again too: a checked frame helps most
        log.warning("scene %s: no %s keyframe, clip made without it", scene["idx"], kind)
        return None

    def _retake_request(self, job, project, profile, client, preset, scene, ws, seed, last):
        """One retake clip, asked again after a provider failure like a first take is.
        Seen live (project 19, 2026-11-30): one muse 504 on the first retake ended all
        retakes and the render stopped "after 1 take" four scenes in a row."""
        failure = None
        for attempt in range(1, CLIP_ATTEMPTS + 1):
            try:
                return self._request_clip(job, project, profile, client, preset, scene, ws, seed, last)
            except ProviderError as exc:
                if exc.status == 499 or not exc.retryable:
                    raise
                failure = exc
                log.warning("scene %s retake request %s failed (%s): %s", scene["idx"], attempt, exc.status,
                            " ".join((exc.message or "").split())[:220])
                if attempt < CLIP_ATTEMPTS:
                    self._sleep(job, CLIP_RETRY_DELAYS[min(attempt, len(CLIP_RETRY_DELAYS)) - 1])
        raise failure

    def _retake_broken(self, job, project, profile, client, preset, scene, ws, seed, last=None) -> None:
        """A clip that left its seed or ends without what its shot promises gets one
        more (billed) try; the best take stays and what is still wrong is shown on
        the scene. The first clip is already saved, so a failed retake costs
        nothing. A last frame the chat model could not check is flagged on the scene
        (no retake is billed on a guess), and what a container holds is only noted.

        A counted row that still ends wrong gets more takes, up to ``MAX_TAKES`` in all, and when it is still
        wrong while the next shot starts from it, the render stops here (raises
        :class:`JobFailed`): seen live, a row of three where two belonged made every
        later shot count wrong too, each one billed. The render also stops when the
        next shot starts from a clip whose row or container count nobody could check."""
        prev = self._previous_clip(project, scene, ws)
        scenes = self.repo.scenes(project["id"])
        first = next(s for s in scenes if s["id"] == scene["id"])
        # a story shot promises no counts: only its seam is checked, never a billed retake for a prop
        checks = planner.sequence_checks(scenes, first) if self._counts_objects(project) else None
        notes: dict[str, list[str]] = {}

        locked = bool(planner._STILL_CAMERA_RE.search(scene["visual_prompt"].split("START:")[0]))

        def flaws(clip: Path) -> tuple[Path, list[str] | None, float]:
            seeded_from_prev = bool(seed is not None and prev and (scene.get("continues") or not planner.has_bible(project["options"])))
            gap = media.seam_gap(prev, clip) if seeded_from_prev else 0.0
            found = self._end_state_problems(job, profile, client, scene, clip, checks)
            steps = self._step_problems(job, project, profile, client, scene, clip, ws)
            notes[clip.name] = steps
            # measured, no vision model needed: a locked shot that zoomed in hands a close-up to the next one
            framing = [planner.ZOOM_FINDING] if locked and media.framing_drift(clip) > media.FRAMING_BREAK else []
            if found is None and not framing:
                return clip, None, gap
            return clip, (found or []) + steps + framing, gap

        def rank(take) -> tuple:
            # the row first (the next shot starts from it), then how much else is wrong, then the seam
            wrong = planner.blocking(take[1] or [])
            return planner.row_wrong(wrong), len(take[1] or []), take[2]

        def note(take) -> str | None:
            if take[1] is None:
                return UNCHECKED_NOTE
            steps = notes.get(take[0].name) or []
            return planner.findings_note([f for f in take[1] if f not in steps], steps)

        best = (ws.path(first["clip_file"]), [], 0.0)
        made: list[Path] = []
        halted = ""  # why the retakes stopped before MAX_TAKES, when a provider failure stopped them
        history: list[tuple] = []  # every take so far, the latest last: what the next one is told to fix
        placings = []
        if self._is_song(project):
            start, end = self._scene_span(project, scene, ws)
            placings = planner.placing_times(project["options"].get("lyrics") or "", start, end)
        try:
            best = flaws(best[0])
            history.append(best)
            for extra in range(1, MAX_TAKES):
                if not (best[1] or []) and best[2] <= media.SEAM_BREAK:
                    break
                # Container-only counts (heaped objects occluded behind a basket rim) get at most 1 retake,
                # never burning all MAX_TAKES on a non-blocking visual occlusion.
                if (extra >= NON_BLOCKING_MAX_TAKES and not planner.blocking(best[1] or [])
                        and best[2] <= media.SEAM_BREAK):
                    break
                self._progress(job, self.repo.job(job["id"])["progress"],
                               f"Scene {scene['idx'] + 1} tidak sesuai, generate ulang "
                               f"(take {extra + 1}/{MAX_TAKES})…")
                self.repo.update_scene(scene["id"], clip_status="running")  # the UI must not show it as finished
                latest = history[-1]
                fix = planner.retake_note(latest[1] or [], scene["visual_prompt"], placings=placings,
                                          seam=seed is not None and latest[2] > media.SEAM_BREAK,
                                          earlier=[t[1] or [] for t in history[:-1]])
                told = "\n".join(x for x in (scene.get("correction"), fix) if x)
                video = self._retake_request(job, project, profile, client, preset, {**scene, "correction": told},
                                             ws, seed, last)
                name = f"clips/scene_{scene['idx']}_v{scene['version']}_retake{'' if extra == 1 else extra}.{video.ext}"
                ws.path(name).write_bytes(video.data)
                self._keep_prompt(ws, name, video)
                try:
                    media.video_seconds(ws.path(name))
                except media.MediaError:  # a broken file is one take less, never the end of the retakes
                    log.warning("scene %s retake %s unreadable", scene["idx"], extra + 1)
                    ws.path(name).unlink(missing_ok=True)
                    continue
                made.append(ws.path(name))
                take = flaws(ws.path(name))
                history.append(take)
                if rank(take) < rank(best):
                    best = take
        except ProviderError as exc:
            if exc.status == 499:
                raise JobCanceled() from exc
            log.warning("scene %s retake failed (%s): %s", scene["idx"], exc.status, (exc.message or "")[:160])
            # seen live (job 218): every retake got HTTP 530, and the message blamed the count after "1 take"
            halted = f"; take berikutnya gagal dikirim (provider HTTP {exc.status}), lanjutkan render untuk mencoba lagi"
        except media.MediaError:
            log.warning("scene %s retake unreadable", scene["idx"])
        finally:
            self.repo.update_scene(scene["id"], clip_status="done", clip_error=note(best))
        if best[0] != ws.path(first["clip_file"]):
            self.repo.update_scene(scene["id"], clip_file=str(best[0].relative_to(ws.path())),
                                   clip_attempts=(first["clip_attempts"] or 0) + len(made))
        for clip in [ws.path(first["clip_file"]), *made]:
            if clip != best[0]:
                clip.unlink(missing_ok=True)
                clip.with_name(clip.name + ".json").unlink(missing_ok=True)
        wrong = planner.blocking(best[1] or [])
        nxt = next((s for s in scenes if s["idx"] == scene["idx"] + 1), None)
        seeds_next = bool(nxt and nxt.get("continues") and project["options"].get("continuity"))
        # what a container holds counts too: the next shot takes its objects from there
        if seeds_next and best[1] is None and checks and (checks.get("count") or checks.get("held")):
            raise JobFailed(f"Scene {scene['idx'] + 1}: jumlah di frame terakhirnya belum bisa dicek (model vision "
                            "tidak menjawab). Render dihentikan supaya scene berikutnya tidak mulai dari hitungan "
                            "yang belum pasti; periksa scene ini, lalu lanjutkan render atau generate ulang.")
        if planner.row_wrong(wrong) and seeds_next:
            raise JobFailed(f"Scene {scene['idx'] + 1}: jumlah masih salah setelah {len(made) + 1} take "
                            f"({', '.join(f for f in wrong if planner.row_wrong([f]))}{halted}). Render dihentikan "
                            "supaya scene berikutnya tidak ikut salah; periksa scene ini lalu generate ulang.")

    def _seam(self, project: dict, scenes: list[dict], i: int, ws) -> int | None:
        """Frames of clip ``i`` to keep so it ends where the next, seeded clip
        starts (see :func:`media.seam_frames`); ``None`` = keep everything."""
        if i + 1 >= len(scenes) or not project["options"].get("continuity"):
            return None
        nxt = scenes[i + 1]
        if not (nxt.get("continues") or not planner.has_bible(project["options"])):
            return None  # not seeded from this clip
        if nxt["idx"] != scenes[i]["idx"] + 1 or not nxt.get("clip_file"):
            return None  # partial preview with a gap: the clips are not neighbours
        try:
            return media.seam_frames(ws.path(scenes[i]["clip_file"]), ws.path(nxt["clip_file"]),
                                     fps=media.video_fps(ws.path(scenes[i]["clip_file"])) or 24.0)
        except media.MediaError:
            return None

    def _flex_plan(self, scenes: list[dict], slots: list[float], fades: list[float], ws) -> list[dict] | None:
        clips = []
        try:
            for i, scene in enumerate(scenes):
                src = ws.path(scene["clip_file"])
                seconds = media.duration(src)
                held = media.still_tail(src) if i + 1 < len(scenes) and scenes[i + 1].get("continues") else 0.0
                clips.append((seconds, seconds - held))
        except (media.MediaError, TypeError):
            return None
        plan = flex_plan(slots, fades, clips)
        if plan:
            log.info("flex timeline: %s", ", ".join(f"{p['length']}s x{p['speed']}" for p in plan))
        return plan

    def _broken_seams(self, project: dict, scenes: list[dict], ws) -> set[int]:
        """Seams after scene ``i`` where the seeded next clip does not match."""
        broken = set()
        for i in range(len(scenes) - 1):
            nxt = scenes[i + 1]
            if nxt.get("continues") and nxt["idx"] == scenes[i]["idx"] + 1 and nxt.get("clip_file"):
                try:
                    if media.seam_broken(ws.path(scenes[i]["clip_file"]), ws.path(nxt["clip_file"])):
                        broken.add(i)
                except media.MediaError:
                    pass
        return broken

    def _seam_gains(self, scenes: list[dict], ws) -> list[tuple[float, float, float]]:
        """Match each continuing clip directly to its chain's anchor (first clip's
        last frame) instead of multiplying sequential seam ratios across 20+ hops."""
        gains: list[tuple[float, float, float]] = []
        head: Path | None = None
        for i, scene in enumerate(scenes):
            clip = ws.path(scene["clip_file"]) if scene.get("clip_file") else None
            linked = (i > 0 and scene.get("continues")
                      and scene["idx"] == scenes[i - 1]["idx"] + 1
                      and head is not None and clip is not None)
            if not linked:
                head = clip
                gains.append((1.0, 1.0, 1.0))
                continue
            try:
                raw = media.seam_colour_gain(head, clip)
                gains.append(tuple(max(1 - GAIN_LIMIT, min(1 + GAIN_LIMIT, g)) for g in raw))
            except media.MediaError:
                gains.append((1.0, 1.0, 1.0))
        return gains

    @staticmethod
    def _music_path(project: dict, ws) -> Path | None:
        opts = project["options"]
        if opts.get("music_mode") != "none" and opts.get("music_file") and ws.path(opts["music_file"]).exists():
            return ws.path(opts["music_file"])
        return None

    def _song_timeline(self, project: dict, scenes: list[dict], ws) -> list[float] | None:
        """Song mode: scene lengths set by the song, so its whole length is used and
        it never gets cut or looped. ``None`` while there is no way to tell."""
        if not self._is_song(project):
            return None
        music = self._music_path(project, ws)
        seconds = media.audible_end(music) if music else None
        lengths = planner.song_lengths(scenes, project["options"].get("lyrics") or "", seconds)
        if not lengths and seconds:
            lengths = planner.fit_lengths([float(s["duration"]) for s in scenes], seconds)
        return lengths

    @staticmethod
    def _clip_limit(profile: dict) -> int:
        return planner.clip_limit(profile.get("video_model") or "", profile.get("clip_seconds"))

    def _clip_seconds(self, project: dict, profile: dict, scene: dict, ws) -> int:
        """Length to request: the part of the song this clip covers, when known,
        rounded up (a clip a little too long loses its still end at the cut; one
        too short has to be slowed down)."""
        limit = self._clip_limit(profile)
        ordered = sorted(self.repo.scenes(project["id"]), key=lambda s: s["idx"])
        timeline = self._song_timeline(project, ordered, ws)
        at = next(i for i, s in enumerate(ordered) if s["idx"] == scene["idx"])
        wanted = timeline[at] if timeline else float(scene["duration"])
        if planner.fixed_clip(profile.get("video_model") or ""):
            return limit  # it makes this length whatever is asked; the timeline adapts
        return max(min(math.ceil(wanted - 0.2), limit), planner.min_clip_seconds(limit))

    def _scene_span(self, project: dict, scene: dict, ws) -> tuple[float, float]:
        """(start, end) of the scene on the video's timeline."""
        ordered = sorted(self.repo.scenes(project["id"]), key=lambda s: s["idx"])
        lengths = self._song_timeline(project, ordered, ws) or [float(s["duration"]) for s in ordered]
        at = next(i for i, s in enumerate(ordered) if s["idx"] == scene["idx"])
        start = sum(lengths[:at])
        return start, start + lengths[at]

    def _sung_during(self, project: dict, scene: dict, ws) -> str:
        """Song mode: the lyric lines (and tempo) heard during this scene, so the
        clip acts out what is sung instead of a generic dance."""
        if not self._is_song(project):
            return ""
        start, end = self._scene_span(project, scene, ws)
        return planner.sung_direction(project["options"], start, end)

    @staticmethod
    def _counts_objects(project: dict) -> bool:
        return planner.counts_objects(project["options"].get("genre"))

    @staticmethod
    def _is_song(project: dict) -> bool:
        return project["options"].get("music_style") == "song" and project["options"].get("music_mode") != "none"

    def _sleep(self, job: dict, seconds: float) -> None:
        """Wait in small steps so a cancel request is honoured quickly."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.repo.job_status(job["id"]) in STOPPED:
                raise JobCanceled()
            time.sleep(min(2.0, max(0.0, deadline - time.monotonic())))

    # narration --------------------------------------------------------
    def _narrate(self, job, project, profile, client, scenes, ws, p0, p1) -> None:
        with _narration_lock(project["id"]):
            self._narrate_locked(job, project, profile, client, scenes, ws, p0, p1)

    def _narrate_locked(self, job, project, profile, client, scenes, ws, p0, p1) -> None:
        # Re-read: another lane may have just narrated some of these scenes.
        ids = {s["id"] for s in scenes}
        scenes = [s for s in self.repo.scenes(project["id"]) if s["id"] in ids]
        voice = project["options"].get("voice") or profile["tts_voice"]
        signature = f"{profile['tts_model']}|{voice}|{project['language']}"
        todo = []
        for scene in scenes:
            info = scene.get("narration_info") or {}
            fresh = (info.get("text") == scene["narration"] and info.get("signature") == signature
                     and (not scene["narration"] or (scene["narration_file"]
                                                     and ws.path(scene["narration_file"]).exists())))
            if not fresh:
                todo.append(scene)
        if todo and any(s["narration"] for s in todo) and not profile["tts_model"]:
            raise JobFailed("profil belum memilih model TTS (narasi diisi)")
        for n, scene in enumerate(todo, 1):
            self._progress(job, p0 + (p1 - p0) * (n - 1) / max(1, len(todo)), f"Narasi scene {scene['idx'] + 1}…")
            if not scene["narration"]:
                self.repo.update_scene(scene["id"], narration_file=None, narration_info={
                    "text": "", "signature": signature, "duration": 0.0, "sentences": []})
                continue
            parts, sentences, cursor = [], [], 0.0
            for i, sentence in enumerate(split_sentences(scene["narration"])):
                audio = client.tts(profile["tts_model"], sentence, voice=voice, language=project["language"])
                raw = ws.path("narration", f".tts_{scene['idx']}_{i}.bin")
                raw.write_bytes(audio)
                wav = media.to_wav(raw, ws.path("narration", f".tts_{scene['idx']}_{i}.wav"))
                raw.unlink(missing_ok=True)
                length = media.duration(wav)
                sentences.append({"text": sentence, "start": round(cursor, 3), "end": round(cursor + length, 3)})
                cursor += length
                parts.append(wav)
            name = f"narration/scene_{scene['idx']}.wav"
            media.concat_audio(parts, ws.path(name))
            for part in parts:
                part.unlink(missing_ok=True)
            self.repo.update_scene(scene["id"], narration_file=name, narration_info={
                "text": scene["narration"], "signature": signature, "duration": round(cursor, 3),
                "sentences": sentences})

    # compose ----------------------------------------------------------
    def _compose(self, job, project, preset, scenes, ws, out_name: str = "final", tmp_dir: str = "tmp") -> dict:
        """One ffmpeg compose at a time server-wide (phone CPU); jobs wait their turn."""
        if not COMPOSE_LOCK.acquire(blocking=False):
            self._progress(job, self.repo.job(job["id"])["progress"], "Menunggu giliran menggabungkan video…")
            while not COMPOSE_LOCK.acquire(timeout=5):
                self._progress(job, self.repo.job(job["id"])["progress"], "Menunggu giliran menggabungkan video…")
        try:
            return self._compose_locked(job, project, preset, scenes, ws, out_name, tmp_dir)
        finally:
            COMPOSE_LOCK.release()

    @staticmethod
    def _real_clip(ws, scene: dict) -> bool:
        """The scene's clip file exists and is a real video (see :func:`media.video_seconds`)."""
        path = ws.path(scene["clip_file"])
        if not path.exists():
            return False
        try:
            media.video_seconds(path)
        except media.MediaError as exc:
            log.warning("scene %s clip is not usable: %s", scene["idx"], exc)
            return False
        return True

    def _compose_locked(self, job, project, preset, scenes, ws, out_name: str, tmp_dir: str) -> dict:
        opts = project["options"]
        bad = [s["idx"] + 1 for s in scenes if s.get("clip_file") and not self._real_clip(ws, s)]
        if bad:  # a still would freeze the picture for the whole scene
            for s in scenes:
                if s["idx"] + 1 in bad:
                    self.repo.update_scene(s["id"], clip_status="failed",
                                           clip_error="File clip bukan video (gambar diam), buat ulang scene ini")
            raise JobFailed(f"Scene {', '.join(map(str, bad))}: file clip bukan video. Lanjutkan render untuk "
                            "membuat ulang scene itu.")
        song = self._is_song(project)
        keep_audio = bool(opts.get("keep_clip_audio"))
        settings = self.settings
        norm_clips, narr_parts, timings, offset = [], [], [], 0.0
        lengths = []
        for scene in scenes:
            info = {} if song else (scene.get("narration_info") or {})
            lengths.append(round(max(float(scene["duration"]), float(info.get("duration") or 0) + NARRATION_TAIL), 2))
        music = self._music_path(project, ws)
        # Song mode: the uploaded song sets the timeline, not the planned durations.
        timeline = self._song_timeline(project, scenes, ws) if song and music else None
        if timeline:
            lengths = timeline
        fades = ([0.0] * len(scenes) if not media.has_filter("xfade")
                 else scene_transitions(scenes, lengths, opts, self._broken_seams(project, scenes, ws)))
        plan = self._flex_plan(scenes, lengths, fades, ws) if timeline else None
        if plan:
            lengths = [p["length"] for p in plan]
        fps = render_fps([ws.path(s["clip_file"]) for s in scenes if s.get("clip_file")], settings.render_fps)
        gains = self._seam_gains(scenes, ws)
        p_start = max(0.3, self.repo.job(job["id"])["progress"])
        for n, scene in enumerate(scenes, 1):
            self._progress(job, p_start + (0.92 - p_start) * (n - 1) / len(scenes),
                           f"Menyiapkan scene {n}/{len(scenes)}…")
            info = {} if song else (scene.get("narration_info") or {})
            seconds = lengths[n - 1]
            # Faded sides need half a fade of extra picture (fades are centred on the cut).
            clip_seconds = media.crossfade_clip_seconds(lengths, fades, n - 1)
            lead = fades[n - 2] / 2 if n > 1 else 0.0
            retime = seconds if timeline else None
            active = None
            if plan:
                # played at its planned speed over the whole clip, the head under the
                # incoming fade included: nothing held, nothing cut mid-motion
                step = plan[n - 1]
                active, lead = step["active"], 0.0
                # the clip's own seconds at its planned speed; anything left (a closing clip
                # shorter than the outro) is held on its last frame by normalize_clip
                retime = round(step["active"] * step["speed"], 3) if abs(step["speed"] - 1.0) > 0.005 else None
                try:
                    if active >= media.duration(ws.path(scene["clip_file"])) - 0.01:
                        active = None
                except media.MediaError:
                    active = None
            elif n < len(scenes):
                try:
                    src = ws.path(scene["clip_file"])
                    active = trimmed_end(media.duration(src), media.active_seconds(src), retime or seconds)
                    if active is None and scenes[n].get("continues"):
                        # the next shot starts from this pose and moves at once: a held
                        # end reads as a stop before every cut, however short
                        clip = media.duration(src)
                        active = trimmed_end(clip, clip - media.still_tail(src), retime or seconds,
                                             min_tail=MIN_CUT_TAIL)
                except media.MediaError:
                    pass
            if not plan:
                retime = (retime or seconds) if active else retime
            if retime and lead:
                # the clip starts under the incoming fade: play its first frame there
                # instead of holding it still (a held head reads as a stall at every cut)
                retime = round(retime + lead, 3)
            keep_frames = None if retime or fades[n - 1] else self._seam(project, scenes, n - 1, ws)
            key = hashlib.sha1(f"{media.NORMALIZE_VERSION}|{scene['clip_file']}|{clip_seconds}|{lead}|{keep_frames}|{retime}|"
                               f"{preset['width']}x{preset['height']}|"
                               f"{fps:g}|{keep_audio}|{gains[n - 1]}|{active}".encode()).hexdigest()[:10]
            norm = ws.path("norm", f"scene_{scene['idx']}_{key}.mp4")
            if not norm.exists():
                # Write under a unique name then rename: a preview and a render may
                # normalise the same clip at the same moment.
                part = norm.with_name(f"{norm.stem}.{uuid.uuid4().hex[:8]}.part.mp4")
                media.normalize_clip(ws.path(scene["clip_file"]), part, width=preset["width"],
                                     height=preset["height"], fps=fps, seconds=clip_seconds,
                                     keep_audio=keep_audio, preset=settings.ffmpeg_preset, lead=lead,
                                     keep_frames=keep_frames, retime=retime,
                                     gain=None if gains[n - 1] == (1.0, 1.0, 1.0) else gains[n - 1], active=active)
                os.replace(part, norm)
            norm_clips.append(norm)
            narr_src = ws.path(scene["narration_file"]) if scene.get("narration_file") and not song else None
            narr_parts.append(media.fit_audio(narr_src, ws.path(tmp_dir, f"narr_fit_{scene['idx']}.wav"), seconds))
            timings.append({"offset": offset, "sentences": info.get("sentences") or []})
            offset += seconds

        self._progress(job, 0.93, "Menggabungkan video…")
        if any(fades):
            video = media.crossfade_videos(norm_clips, lengths, fades, ws.path(tmp_dir, "video.mp4"),
                                           preset=settings.ffmpeg_preset)
        else:
            video = media.concat_videos(norm_clips, ws.path(tmp_dir, "video.mp4"))
        narration = media.concat_audio(narr_parts, ws.path(tmp_dir, "narration.wav"))

        style = preset["subtitle"]
        export_preset = presets.resolve_export(project["preset"], settings.render_width, opts.get("export_resolution"))
        upscale = (export_preset["width"], export_preset["height"]) != (preset["width"], preset["height"])
        enhance = bool(opts.get("enhance_video")) or export_preset["width"] > preset["width"]
        if song:  # subtitles follow the sung lyrics, not the narration
            cues = planner.parse_lyrics(opts.get("lyrics") or "", offset)
        else:
            cues = subtitles.build_cues(timings, style)
        ws.path(f"{out_name}.srt").write_text(subtitles.to_srt(cues), encoding="utf-8")
        ass_name = None
        if opts.get("burn_subtitles") and cues:
            ws.path(f"{out_name}.ass").write_text(
                subtitles.to_ass(cues, style, export_preset["width"], export_preset["height"]),
                encoding="utf-8",
            )
            ass_name = f"{out_name}.ass"

        res_label = f"{export_preset['width']}×{export_preset['height']}"
        self._progress(
            job, 0.95,
            f"Enhance & mixing video ({res_label})…" if enhance else "Mixing audio & subtitle…",
        )
        tmp_final = ws.path(tmp_dir, f"{out_name}.mp4")
        volume = 1.0 if song else float(opts.get("music_volume") or 0.25)  # a song is the main audio
        media.compose_final(video, narration, tmp_final, total_seconds=offset, music=music,
                            music_volume=volume, keep_clip_audio=keep_audio,
                            subtitles_ass=ass_name, preset=settings.ffmpeg_preset, cwd=ws.root,
                            out_size=(export_preset["width"], export_preset["height"]) if upscale else None,
                            enhance=enhance)
        shutil.move(str(tmp_final), str(ws.path(f"{out_name}.mp4")))
        for leftover in ws.path(tmp_dir).glob("*"):
            leftover.unlink(missing_ok=True)
        return {"duration": round(offset, 2), "scenes": len(scenes), "cues": len(cues),
                "resolution": f"{export_preset['width']}x{export_preset['height']}", "enhanced": enhance,
                "files": [f"{out_name}.mp4", f"{out_name}.srt"]}

