"""Prompt inspiration from a reference video.

A video comes from an upload or a link on a social/video platform (TikTok,
YouTube, Facebook, X, Threads, Instagram, … through yt-dlp). A few small frames
go to the profile's vision model, which describes how the video is made (hook,
pacing, camera, light, look, beats); the speech is transcribed when the profile
has a speech-to-text model. The chat model then writes an idea for the composer
that recreates the craft of the reference with the user's own subject, plus a
compact reference note the planner reads when it builds the storyboard.

Nothing here keeps the video: the caller deletes the work folder afterwards.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import logging
import os
import socket
from pathlib import Path
from urllib.parse import urlparse

from app.pipeline import genres, media, planner
from app.providers import ProviderError

log = logging.getLogger(__name__)

MAX_VIDEO_BYTES = 200 * 1024 * 1024
MAX_VIDEO_SECONDS = 15 * 60
FRAMES_MIN, FRAMES_MAX = 6, 12
FRAME_WIDTH = 512
SPEECH_SECONDS = 300
TRANSCRIPT_MAX = 4000
REFERENCE_MAX = 6000
VIDEO_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi", ".3gp"}


class InspireError(ValueError):
    """A failure whose message is safe to show the user."""


# ── fetching ───────────────────────────────────────────────────────────
def check_url(url: str) -> str:
    """The link, if it is a public http(s) address. Links to this server's own
    network (localhost, private ranges, cloud metadata) are refused so a user
    cannot make the server fetch internal pages."""
    text = (url or "").strip()
    parsed = urlparse(text)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise InspireError("tautan harus diawali http:// atau https://")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80))
    except (socket.gaierror, UnicodeError) as exc:
        raise InspireError("alamat tautan tidak ditemukan") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise InspireError("tautan ke jaringan lokal tidak diizinkan")
    return text


class _QuietYdlLogger:
    """yt-dlp output goes to debug logging only (messages may hold the link)."""

    def debug(self, msg):
        log.debug("yt-dlp: %s", msg[:300])

    info = warning = debug

    def error(self, msg):
        log.debug("yt-dlp error: %s", msg[:300])


def _ydl_options(out_dir: Path) -> dict:
    opts = {
        "outtmpl": str(out_dir / "source.%(ext)s"),
        # one file with sound, small enough for frames and speech; merging needs ffmpeg, which is there
        "format": "best[height<=720][ext=mp4]/best[height<=720]/bv*[height<=720]+ba/best",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "playlist_items": "1",
        "max_filesize": MAX_VIDEO_BYTES,
        "socket_timeout": 30,
        "retries": 2,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "restrictfilenames": True,
        "cachedir": False,
        # site extractors only: the generic one would download any URL the user types
        "allowed_extractors": ["default", "-generic"],
        "logger": _QuietYdlLogger(),  # yt-dlp prints errors to stderr even when quiet; the reason reaches the user
    }
    cookies = (os.environ.get("SAV_YTDLP_COOKIES") or "").strip()
    if cookies and Path(cookies).is_file():  # some platforms (Instagram, Threads, FB) need a logged-in session
        opts["cookiefile"] = cookies
    return opts


def download(url: str, out_dir: Path) -> tuple[Path, dict]:
    """The video behind a platform link, saved in ``out_dir``, and its metadata."""
    check_url(url)
    try:
        import yt_dlp
    except ImportError as exc:
        raise InspireError("unduh dari tautan butuh paket yt-dlp di server (pip install yt-dlp)") from exc
    out_dir.mkdir(parents=True, exist_ok=True)

    def too_long(info, *, incomplete=False):
        seconds = info.get("duration")
        if seconds and seconds > MAX_VIDEO_SECONDS:
            return "video terlalu panjang"
        return None

    opts = {**_ydl_options(out_dir), "match_filter": too_long}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True) or {}
    except Exception as exc:  # yt-dlp raises many types; the message may carry the link, never a secret
        log.warning("reference download failed: %s", type(exc).__name__)
        text = str(exc).lower()
        if "unsupported url" in text or "no suitable" in text:
            raise InspireError("platform tautan ini belum didukung — unduh videonya lalu upload file") from exc
        if "not a bot" in text or "rate-limit" in text or "too many requests" in text or "http error 429" in text:
            # seen locally: YouTube asks a server that downloaded a few videos in a row to sign in
            raise InspireError("platform menolak unduhan dari server ini untuk sementara (cek anti-bot) — "
                               "coba lagi nanti, pasang cookies (SAV_YTDLP_COOKIES), atau upload file videonya") from exc
        if "login" in text or "cookies" in text or "private" in text or "sign in" in text:
            raise InspireError("video ini butuh login atau bersifat privat — unduh videonya lalu upload file") from exc
        raise InspireError("video tidak bisa diunduh dari tautan ini") from exc
    if info.get("_type") == "playlist":
        entries = [e for e in info.get("entries") or [] if e]
        info = entries[0] if entries else {}
    files = sorted((p for p in out_dir.glob("source.*") if p.suffix.lower() in VIDEO_EXTS),
                   key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        if info.get("duration") and info["duration"] > MAX_VIDEO_SECONDS:
            raise InspireError(f"video terlalu panjang (maksimal {MAX_VIDEO_SECONDS // 60} menit)")
        raise InspireError("video tidak bisa diunduh dari tautan ini (mungkin hanya foto atau terlalu besar)")
    meta = {"title": str(info.get("title") or "")[:200], "platform": str(info.get("extractor_key") or "")[:40],
            "uploader": str(info.get("uploader") or "")[:120],
            "description": str(info.get("description") or "")[:600]}
    return files[0], meta


# ── analysis ───────────────────────────────────────────────────────────
_ANALYZE = """You are a film director and editor breaking down a reference short video so a team can recreate how it is
made. You get {count} frames taken evenly across the video (time stamps below){transcript_note}. Describe only what the
frames and transcript show; write "unverified" for anything you cannot see (music, sound effects, exact cuts between frames).

Answer in English, JSON only, no markdown:
{{"summary": "1-2 sentences: what the video is and why it works",
"format": "e.g. talking head, skit, tutorial, product demo, POV, cinematic story, slideshow, dance, animation",
"medium": "live action / 3D animation / 2D animation / screen recording / mixed, with the visual style",
"hook": "what happens in the first 3 seconds that stops the scroll",
"structure": ["ordered beats, each one short line"],
"pacing": "how often the shot changes, shot lengths, energy",
"camera": "heights, shot sizes, lens feel (wide/normal/tele), movement (handheld, locked-off, push-in, tracking)",
"lighting": "key light direction and quality, time of day, practicals",
"palette": "dominant colours and grade, texture (grain, sharpness)",
"subjects": "who or what is on screen: generic description (age range, clothing, species, product type); never name real people",
"setting": "where it takes place",
"on_screen_text": "captions/stickers/titles seen and their role (do not copy long text)",
"audio": "what the transcript suggests (voice-over, dialogue, song) or unverified",
"beats": [{{"t": "0-3s", "shows": "what is seen", "camera": "framing and movement"}}],
"why_it_works": ["2-4 concrete techniques worth copying"]}}

Frames:
{frames}{transcript}"""


_IDEA = """You turn a reference video breakdown into a NEW video idea for an AI video app. The app later plans scenes from
your idea; video models make each 4-15 s clip separately.

Recreate the CRAFT of the reference: its hook, structure, pacing, camera language, light and look. Do not copy it: no
real people's identities, no brands, logos or copyrighted characters, no reused script; the subject becomes the user's
own when they name one in the request, otherwise an original subject in the same niche. AI video models garble text, so
no captions, signs or on-screen words. Avoid finger counting, hand signs, more than 4 people in one frame and if/else
actions. Describe the look concretely (lens feel, light, palette, texture) instead of praise words like "epic",
"stunning", "4K" or "cinematic quality".

Write in {language}:
- "title": short working title.
- "idea_prompt": the idea the user will paste into the app, 90-220 words, in {language}. Structure it as short
  labelled lines: core theme and subject | look (medium, lens feel, light, palette, texture) | camera (default
  movement and speed) | timed beats from hook to ending for about {seconds} seconds | ending image. Put what must not
  change first.
- "keep": 2-5 short lines in {language}: what is kept from the reference.
- "change": 1-4 short lines in {language}: what is changed and why.
- "unverified": what could not be checked from the frames (e.g. music, sound effects), in {language}; empty when none.
- "genre": the closest id of: {genres}.
Reply with JSON only:
{{"title": "...", "idea_prompt": "...", "keep": ["..."], "change": ["..."], "unverified": ["..."], "genre": "..."}}"""


def frame_count(seconds: float) -> int:
    """About one frame every 2-5 seconds, never fewer than 6 nor more than 12."""
    return max(FRAMES_MIN, min(FRAMES_MAX, round(seconds / 3) or FRAMES_MIN))


def _clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def vision_models(profile: dict) -> list[str]:
    out = []
    for name in [profile.get("vision_model") or profile.get("chat_model") or "",
                 *(profile.get("vision_fallbacks") or "").split(",")]:
        name = name.strip()
        if name and name not in out:
            out.append(name)
    return out


_SHEET_NOTE = ("The frames come as ONE contact sheet image: tiles in reading order (left to right, top to bottom), each "
               "labelled with its number and time.")
_MODEL_REFUSED = (401, 403, 404)  # this model is not available to the key: no other image layout will help


def _image_part(path: Path) -> dict:
    data = "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": data}}


def analyze_frames(client, models: list[str], frames: list[tuple[float, Path]], transcript: str = "",
                   meta: dict | None = None, sheet: Path | None = None) -> dict:
    """The vision model's breakdown of the frames. Each model first gets one
    contact ``sheet`` image (gateways that take a single image per message),
    then the frames as separate images; then the next model."""
    if not models:
        raise InspireError("profil belum punya model vision / chat")
    extra = ""
    if meta and (meta.get("title") or meta.get("description")):
        extra = f"\nPost caption (context only): {meta.get('title', '')} {meta.get('description', '')}".rstrip()
    said = f"\n\nTranscript of the speech:\n{transcript}" if transcript else ""
    listed = "\n".join(f"Frame {i + 1} at {_clock(t)}" for i, (t, _) in enumerate(frames))
    layouts = ([("sheet", [sheet])] if sheet else []) + [("frames", [path for _, path in frames])]
    last = "no model answered"
    for model in models:
        for layout, images in layouts:
            question = _ANALYZE.format(count=len(frames), frames=listed + extra, transcript=said,
                                       transcript_note=" and a transcript of its speech" if transcript else "")
            if layout == "sheet":
                question = _SHEET_NOTE + "\n\n" + question
            content = [{"type": "text", "text": question}, *(_image_part(p) for p in images)]
            try:
                reply = client.chat(model, [{"role": "user", "content": content}], temperature=0.2, max_tokens=4096)
                data = planner.extract_json(reply)
            except ProviderError as exc:
                if exc.status == 499:
                    raise
                last = f"{model}: {exc.message}"
                log.warning("reference analysis failed (%s, %s, provider %s)", model, layout, exc.status)
                if exc.status in _MODEL_REFUSED:
                    break
                continue
            except planner.PlanError:
                last = f"{model}: jawaban bukan JSON"
                log.warning("reference analysis failed (%s, %s, no JSON)", model, layout)
                continue
            try:
                return _clean_analysis(data)
            except InspireError:
                last = f"{model}: analisis kosong"
                continue
    raise InspireError(f"model vision tidak bisa membaca frame video ({last[:200]})")


def _text(value, limit: int) -> str:
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value if v)
    return " ".join(str(value or "").split())[:limit]


def _lines(value, limit: int, count: int) -> list[str]:
    items = value if isinstance(value, list) else [value] if value else []
    return [t for t in (_text(v, limit) for v in items) if t][:count]


def _clean_analysis(data: dict) -> dict:
    keys = ("summary", "format", "medium", "hook", "pacing", "camera", "lighting", "palette", "subjects", "setting",
            "on_screen_text", "audio")
    out = {key: _text(data.get(key), 500) for key in keys}
    out["structure"] = _lines(data.get("structure"), 200, 12)
    out["why_it_works"] = _lines(data.get("why_it_works"), 200, 6)
    beats = []
    for beat in data.get("beats") if isinstance(data.get("beats"), list) else []:
        if isinstance(beat, dict):
            item = {"t": _text(beat.get("t"), 20), "shows": _text(beat.get("shows"), 300),
                    "camera": _text(beat.get("camera"), 200)}
            if item["shows"]:
                beats.append(item)
    out["beats"] = beats[:16]
    if not (out["summary"] or out["beats"] or out["structure"]):
        raise InspireError("model vision tidak mengembalikan analisis video")
    return out


def write_idea(client, model: str, *, analysis: dict, transcript: str = "", hint: str = "", language: str = "id-ID",
               seconds: int = 30) -> dict:
    """An idea for the composer built from the breakdown (and the user's hint)."""
    ids = ", ".join([genres.DEFAULT, *genres.GENRES])
    instructions = _IDEA.format(language=language, seconds=int(seconds), genres=ids)
    request = "Reference breakdown:\n" + json.dumps(analysis, ensure_ascii=False)
    if transcript:
        request += "\n\nReference transcript (for structure and tone only, do not reuse it):\n" + transcript[:TRANSCRIPT_MAX]
    else:
        request += "\n\nNo transcript: the speech, music and sound of the reference are unverified."
    request += "\n\nUser request: " + (hint.strip() or "(none: keep the reference's niche with an original subject)")
    data = planner._ask_json(client, model, instructions, request, temperature=0.6)
    idea = str(data.get("idea_prompt") or "").strip()[:8000]
    if not idea:
        raise InspireError("model chat tidak menulis ide video")
    genre = str(data.get("genre") or "").strip().lower()
    return {"title": _text(data.get("title"), 120), "idea_prompt": idea,
            "keep": _lines(data.get("keep"), 200, 6), "change": _lines(data.get("change"), 200, 6),
            "unverified": _lines(data.get("unverified"), 200, 6),
            "genre": genre if genre == genres.DEFAULT or genres.get(genre) else genres.DEFAULT}


def reference_note(analysis: dict) -> str:
    """The breakdown as plain English lines for the planner (stored in the
    project's ``reference_video`` option)."""
    lines = []
    for key, label in (("format", "Format"), ("medium", "Medium"), ("hook", "Hook"), ("pacing", "Pacing"),
                       ("camera", "Camera"), ("lighting", "Light"), ("palette", "Palette and texture")):
        if analysis.get(key) and analysis[key].lower() != "unverified":
            lines.append(f"{label}: {analysis[key]}")
    if analysis.get("structure"):
        lines.append("Structure: " + " -> ".join(analysis["structure"]))
    if analysis.get("beats"):
        lines.append("Beats: " + " | ".join(f"{b['t']} {b['shows']} ({b['camera']})".strip() for b in analysis["beats"]))
    if analysis.get("why_it_works"):
        lines.append("Why it works: " + "; ".join(analysis["why_it_works"]))
    return "\n".join(lines)[:REFERENCE_MAX]


def run(client, profile: dict, video: Path, work: Path, *, meta: dict | None = None, hint: str = "",
        language: str = "id-ID", seconds: int = 30, progress=None) -> dict:
    """The whole analysis of a saved video. ``progress(fraction, message)`` hears each step."""
    def step(fraction: float, message: str) -> None:
        if progress:
            progress(fraction, message)

    if not profile.get("chat_model"):
        raise InspireError("profil belum memilih model chat")
    try:
        length = media.video_seconds(video)
    except media.MediaError as exc:
        raise InspireError("file bukan video yang bisa dibaca") from exc
    if length > MAX_VIDEO_SECONDS:
        raise InspireError(f"video terlalu panjang (maksimal {MAX_VIDEO_SECONDS // 60} menit)")
    step(0.3, "Mengambil frame…")
    try:
        frames = media.sample_frames(video, frame_count(length), work / "frames", width=FRAME_WIDTH, seconds=length)
    except media.MediaError as exc:
        raise InspireError("gagal mengambil frame dari video") from exc

    transcript, transcript_note = "", ""
    stt_model = (profile.get("stt_model") or "").strip()
    if stt_model:
        try:
            if media.has_audio(video):
                step(0.4, "Mentranskripsi suara…")
                audio = media.speech_audio(video, work / "speech.m4a", max_seconds=SPEECH_SECONDS)
                transcript = " ".join(client.transcribe(stt_model, audio.read_bytes(), "speech.m4a").split())
                transcript = transcript[:TRANSCRIPT_MAX]
            else:
                transcript_note = "video tanpa suara"
        except ProviderError as exc:
            transcript_note = f"transkripsi gagal: {exc.message[:160]}"
            log.warning("reference transcription failed (provider %s)", exc.status)
        except media.MediaError:
            transcript_note = "audio video tidak terbaca"
    else:
        transcript_note = "profil belum punya model speech-to-text"

    step(0.55, "Menganalisis gaya video…")
    try:
        sheet = media.contact_sheet(frames, work / "sheet.jpg")
    except (media.MediaError, OSError):
        sheet = None
    analysis = analyze_frames(client, vision_models(profile), frames, transcript, meta, sheet=sheet)
    step(0.8, "Menulis ide video…")
    try:
        idea = write_idea(client, profile["chat_model"], analysis=analysis, transcript=transcript, hint=hint,
                          language=language, seconds=seconds)
    except planner.PlanError as exc:
        raise InspireError(str(exc)) from exc
    return {"analysis": analysis, "idea": idea, "reference": reference_note(analysis),
            "transcript": transcript, "transcript_note": transcript_note,
            "source": {"seconds": round(length, 1), "frames": len(frames), **(meta or {})}}
