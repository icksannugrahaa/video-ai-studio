"""Client for a user's OpenAI-compatible endpoint (any router or provider).

Only the calls the pipeline needs: chat completion (planner/editor), model
list with ``kind`` and ``capabilities``, video and music generation (router
async job → poll → content, or a plain synchronous call for other providers)
and text-to-speech.
"""

from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass

import requests

CHAT_TIMEOUT = 420  # longest silence between bytes of a chat stream (allows Neon High + 2-account failover)
CHAT_MAX_WAIT = 15 * 60
RETRYABLE_STATUS = (408, 409, 425, 429)
TTS_TIMEOUT = 120
STT_TIMEOUT = 300
IMAGE_TIMEOUT = 300
VIDEO_SUBMIT_TIMEOUT = 120
VIDEO_SYNC_TIMEOUT = 900
VIDEO_POLL_SECONDS = 8
VIDEO_MAX_WAIT = 20 * 60
MUSIC_SUBMIT_TIMEOUT = 120
MUSIC_POLL_SECONDS = 8
MUSIC_MAX_WAIT = 15 * 60
POLL_MAX_CONSECUTIVE_ERRORS = 10  # a busy/restarting router must not kill a running clip
# Content/copyright refusals repeat for the same prompt: retrying only burns time.
_POLICY_MARKERS = ("copyright", "moderation", "sensitive", "policy", "inappropriate", "nsfw", "prohibited",
                   "violat", "not allowed")


# Seen live (project 24, job 303): on an unstable connection the router failed the job with
# status 404 "endpoint video tidak ditemukan (3 varian dicoba)" between 504 timeouts and
# "tidak dapat dihubungi"; the clip was never made, so trying again bills nothing.
_CONNECTION_MARKERS = ("tidak dapat dihubungi", "tidak ditemukan (", "varian dicoba", "tidak merespons",
                       "connection", "unreachable", "timed out", "timeout")


def is_connection_failure(message: str) -> bool:
    """Whether a failed router job says the upstream could not be reached (worth another try)."""
    text = (message or "").lower()
    return any(marker in text for marker in _CONNECTION_MARKERS)


def is_policy_refusal(message: str) -> bool:
    text = (message or "").lower()
    return any(marker in text for marker in _POLICY_MARKERS)

_KIND_PATTERNS = (
    ("video", r"kling|sora|seedance|dreamina|hailuo|veo[-_.\d]|luma|runway|pika|vidu|wan.*(t2v|i2v|video)"),
    ("music", r"lyria|suno|musicgen|(^|[-_./])music([-_./\d]|$)"),
    ("image", r"dall-?e|gpt[-_]?image|flux|imagen|sdxl|seedream|-image"),
    ("tts", r"(^|[-_./])tts([-_./\d]|$)|text-to-speech|aura"),
    # Deepgram's bare "nova" / "nova-3" are STT; Amazon's "nova-pro" / "nova-2-lite" are chat
    ("stt", r"whisper|transcribe|speech-to-text|(^|[-_./])(asr|stt)([-_./\d]|$)|(^|[-_./])nova(-\d)?$"),
    ("embedding", r"embed"),
)


class ProviderError(Exception):
    """Upstream failure. ``message`` is safe to show the owning user (no key)."""

    def __init__(self, message: str, status: int = 502, retryable: bool = True):
        super().__init__(message)
        self.message = message
        self.status = status
        self.retryable = retryable


def guess_kind(model_id: str) -> str:
    name = (model_id or "").lower()
    for kind, pattern in _KIND_PATTERNS:
        if re.search(pattern, name):
            return kind
    return "chat"


@dataclass
class VideoResult:
    data: bytes
    ext: str = "mp4"


@dataclass
class MusicResult:
    data: bytes
    fmt: str = ""  # what the router says it is ("mp3", "wav"); the file itself is probed
class ProviderClient:
    def __init__(self, base_url: str, api_key: str, session: requests.Session | None = None):
        base = (base_url or "").strip().rstrip("/")
        self.base = base[:-3] if base.endswith("/v1") else base
        self.api_key = api_key
        self.http = session or requests.Session()

    # ── helpers ────────────────────────────────────────────────────────
    def _headers(self, json_body: bool = True) -> dict:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if json_body:
            headers["Content-Type"] = "application/json"
        return headers

    @staticmethod
    def _error(resp: requests.Response, what: str) -> ProviderError:
        detail = ""
        try:
            body = resp.json()
            err = body.get("error") if isinstance(body, dict) else None
            detail = (err.get("message") if isinstance(err, dict) else err) or body.get("message") or ""
        except ValueError:
            text = (resp.text or "").strip()
            detail = "endpoint mengembalikan halaman error" if text.startswith("<") else text[:200]
        retryable = resp.status_code in RETRYABLE_STATUS or resp.status_code >= 500
        return ProviderError(f"{what} gagal (HTTP {resp.status_code}): {str(detail)[:200]}",
                             status=resp.status_code, retryable=retryable)

    def _call(self, method: str, url: str, what: str, **kwargs) -> requests.Response:
        """HTTP call with network errors mapped to a retryable ``ProviderError``
        (never an unhandled exception, never the URL/key in the message)."""
        try:
            return self.http.request(method, url, **kwargs)
        except requests.Timeout as exc:
            raise ProviderError(f"{what}: timeout menunggu endpoint", status=504) from exc
        except requests.RequestException as exc:
            raise ProviderError(f"{what}: koneksi ke endpoint gagal ({type(exc).__name__})", status=502) from exc

    def _download(self, url: str, timeout: int = 300) -> bytes:
        absolute = url if url.startswith("http") else f"{self.base}{url}"
        headers = self._headers(False) if absolute.startswith(self.base) else {}
        resp = self._call("GET", absolute, "unduh hasil", headers=headers, timeout=timeout)
        if resp.status_code != 200 or not resp.content:
            raise ProviderError(f"unduh hasil gagal (HTTP {resp.status_code})")
        return resp.content

    # ── models ─────────────────────────────────────────────────────────
    def list_models(self) -> list[dict]:
        resp = self._call("GET", f"{self.base}/v1/models", "daftar model", headers=self._headers(False), timeout=60)
        if resp.status_code != 200:
            raise self._error(resp, "daftar model")
        out = []
        for item in (resp.json() or {}).get("data") or []:
            model_id = str(item.get("id") or "")
            if model_id:
                caps = item.get("capabilities")
                caps = [str(c).lower() for c in caps] if isinstance(caps, list) else []
                out.append({"id": model_id, "kind": item.get("kind") or guess_kind(model_id), "capabilities": caps})
        return out

    # ── chat ───────────────────────────────────────────────────────────
    def chat(self, model: str, messages: list[dict], temperature: float = 0.7, max_tokens: int = 4096) -> str:
        """Streams on purpose: a silent request dies at the proxy in front of the
        endpoint (Cloudflare 524 after ~100 s), while the router keeps a stream
        alive with heartbeats however long the model thinks."""
        resp = self._call(
            "POST", f"{self.base}/v1/chat/completions", "chat",
            headers=self._headers(),
            json={"model": model, "messages": messages, "temperature": temperature,
                  "max_tokens": max_tokens, "stream": True},
            timeout=getattr(self, "chat_timeout", CHAT_TIMEOUT),
            stream=True,
        )
        try:
            if resp.status_code != 200:
                raise self._error(resp, "chat")
            if "text/event-stream" in resp.headers.get("Content-Type", ""):
                content = self._read_chat_stream(resp)
            else:  # endpoints that ignore "stream"
                try:
                    content = self._message_text((resp.json().get("choices") or [{}])[0])
                except (ValueError, AttributeError) as exc:
                    raise ProviderError("respons chat tidak valid") from exc
        finally:
            resp.close()
        if not content:
            raise ProviderError("model chat tidak mengembalikan teks")
        return content

    @staticmethod
    def _message_text(choice: dict) -> str:
        message = choice.get("delta") or choice.get("message") or {}
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        return content or ""

    def _read_chat_stream(self, resp: requests.Response) -> str:
        parts = []
        deadline = time.monotonic() + CHAT_MAX_WAIT  # heartbeats reset the read timeout, this does not
        try:
            for raw in resp.iter_lines():
                if time.monotonic() > deadline:
                    raise ProviderError("chat: timeout menunggu endpoint", status=504)
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    event = json.loads(data)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                err = event.get("error")
                if err:
                    detail = err if isinstance(err, dict) else {"message": err}
                    status = detail.get("status") if isinstance(detail.get("status"), int) else 502
                    raise ProviderError(f"chat gagal (HTTP {status}): {str(detail.get('message') or '')[:200]}",
                                        status=status, retryable=status in RETRYABLE_STATUS or status >= 500)
                for choice in event.get("choices") or []:
                    parts.append(self._message_text(choice))
        except requests.Timeout as exc:
            raise ProviderError("chat: timeout menunggu endpoint", status=504) from exc
        except requests.RequestException as exc:
            raise ProviderError(f"chat: koneksi ke endpoint putus ({type(exc).__name__})", status=502) from exc
        return "".join(parts)

    # ── text-to-speech ─────────────────────────────────────────────────
    def tts(self, model: str, text: str, voice: str = "", language: str = "", fmt: str = "wav") -> bytes:
        body = {"model": model, "input": text, "response_format": fmt}
        if voice:
            body["voice"] = voice
        if language:
            body["language"] = language
        resp = self._call("POST", f"{self.base}/v1/audio/speech", "TTS", headers=self._headers(), json=body,
                          timeout=TTS_TIMEOUT)
        if resp.status_code != 200 or not resp.content:
            raise self._error(resp, "TTS")
        ctype = resp.headers.get("Content-Type", "")
        if "json" in ctype:  # base64 envelope (router ?response_format=json style)
            payload = resp.json()
            return base64.b64decode(payload.get("audio") or "")
        return resp.content

    # ── speech-to-text ─────────────────────────────────────────────────
    def transcribe(self, model: str, audio: bytes, filename: str = "audio.mp3", language: str = "") -> str:
        """Transcript of an audio file (``POST /v1/audio/transcriptions``, multipart)."""
        data = {"model": model}
        if language:
            data["language"] = language
        resp = self._call("POST", f"{self.base}/v1/audio/transcriptions", "transkripsi",
                          headers=self._headers(False), data=data,
                          files={"file": (filename, audio, "application/octet-stream")}, timeout=STT_TIMEOUT)
        if resp.status_code != 200:
            raise self._error(resp, "transkripsi")
        try:
            body = resp.json()
        except ValueError:
            return (resp.text or "").strip()
        return str((body or {}).get("text") or "").strip() if isinstance(body, dict) else ""

    # ── images (keyframes) ─────────────────────────────────────────────
    def generate_image(self, model: str, prompt: str, *, size: str | None = None) -> bytes:
        body: dict = {"model": model, "prompt": prompt, "n": 1, "response_format": "b64_json"}
        if size:
            body["size"] = size
        resp = self._call("POST", f"{self.base}/v1/images/generations", "buat gambar",
                          headers=self._headers(), json=body, timeout=IMAGE_TIMEOUT)
        return self._image_from(resp, "buat gambar")

    def edit_image(self, model: str, image_png: bytes, prompt: str, *, size: str | None = None) -> bytes:
        data = {"model": model, "prompt": prompt, "n": "1", "response_format": "b64_json"}
        if size:
            data["size"] = size
        resp = self._call("POST", f"{self.base}/v1/images/edits", "edit gambar", headers=self._headers(False),
                          files={"image": ("frame.png", image_png, "image/png")}, data=data, timeout=IMAGE_TIMEOUT)
        return self._image_from(resp, "edit gambar")

    def _image_from(self, resp: requests.Response, what: str) -> bytes:
        if resp.status_code != 200:
            raise self._error(resp, what)
        try:
            items = (resp.json() or {}).get("data") or [{}]
        except ValueError as exc:
            raise ProviderError(f"{what}: respons bukan JSON") from exc
        item = items[0] if isinstance(items[0], dict) else {}
        if item.get("b64_json"):
            return base64.b64decode(item["b64_json"])
        if item.get("url"):
            return self._download(item["url"])
        raise ProviderError(f"{what}: respons tidak berisi gambar")

    # ── video ──────────────────────────────────────────────────────────
    def generate_video(self, model: str, prompt: str, *, seconds: int | None = None,
                       aspect_ratio: str | None = None, resolution: str | None = None,
                       image_png: bytes | None = None, last_png: bytes | None = None,
                       enable_audio: bool = False, should_cancel=None) -> VideoResult:
        """Generate one clip. Tries the router async job API first and falls
        back to a synchronous request when the provider has no job support."""
        body: dict = {"model": model, "prompt": prompt, "enable_audio": enable_audio}
        if seconds:
            body["duration"] = int(seconds)
        if aspect_ratio:
            body["aspect_ratio"] = aspect_ratio
        if resolution:
            body["resolution"] = resolution
        if image_png:
            body["image"] = "data:image/png;base64," + base64.b64encode(image_png).decode("ascii")
        if image_png and last_png:  # the clip's final frame (first-and-last-frames models)
            body["last_frame"] = "data:image/png;base64," + base64.b64encode(last_png).decode("ascii")

        resp = self._call("POST", f"{self.base}/v1/videos/generations", "generate video",
                          headers=self._headers(), json={**body, "async": True}, timeout=VIDEO_SUBMIT_TIMEOUT)
        if resp.status_code == 202:
            job = resp.json()
            return self._wait_media_job(job.get("id") or "", should_cancel)
        if resp.status_code == 200:
            return self._video_from_body(resp.json())
        if resp.status_code in (400, 422) and "async" in (resp.text or "").lower():
            resp = self._call("POST", f"{self.base}/v1/videos/generations", "generate video",
                              headers=self._headers(), json=body, timeout=VIDEO_SYNC_TIMEOUT)
            if resp.status_code == 200:
                return self._video_from_body(resp.json())
        raise self._error(resp, "generate video")

    def _video_from_body(self, body: dict) -> VideoResult:
        items = (body or {}).get("data") or [{}]
        item = items[0] if isinstance(items[0], dict) else {}
        if item.get("b64_json"):
            return VideoResult(base64.b64decode(item["b64_json"]))
        if item.get("url"):
            return VideoResult(self._download(item["url"]))
        raise ProviderError("respons video tidak berisi file")

    def _wait_media_job(self, job_id: str, should_cancel=None) -> VideoResult:
        return VideoResult(self._poll_media_job(job_id, "video", VIDEO_POLL_SECONDS, VIDEO_MAX_WAIT, should_cancel))

    def _poll_media_job(self, job_id: str, label: str, every: float, max_wait: float, should_cancel=None,
                        on_poll=None) -> bytes:
        """The file of a router media job once it succeeded. A slow, busy (429) or
        restarting router only delays the answer; the job is never submitted again.
        ``on_poll(status, seconds)`` hears every answer (for a progress line)."""
        started = time.monotonic()
        if not job_id:
            raise ProviderError(f"job {label} tidak punya id")
        deadline = time.monotonic() + max_wait
        errors = 0
        while time.monotonic() < deadline:
            if should_cancel and should_cancel():
                raise ProviderError("dibatalkan", status=499, retryable=False)
            time.sleep(every)
            try:
                resp = self._call("GET", f"{self.base}/v1/media/jobs/{job_id}", f"status job {label}",
                                  headers=self._headers(False), timeout=60)
            except ProviderError:
                resp = None
            if resp is None or resp.status_code >= 500 or resp.status_code == 429:
                # The job keeps running on the router; a slow or restarting
                # router only delays the answer. Give up after a long streak.
                errors += 1
                if errors >= POLL_MAX_CONSECUTIVE_ERRORS:
                    raise ProviderError(f"status job {label} tidak bisa dicek (router tidak merespons)", status=504)
                continue
            errors = 0
            if resp.status_code != 200:
                raise self._error(resp, f"status job {label}")
            job = resp.json()
            status = job.get("status")
            if on_poll:
                on_poll(str(status or ""), time.monotonic() - started)
            if status == "succeeded":
                if job.get("content_url"):
                    return self._download(job["content_url"])
                result = job.get("result") or {}
                if result.get("url"):
                    return self._download(result["url"])
                items = result.get("data") or []
                if items and isinstance(items[0], dict) and items[0].get("b64_json"):
                    return base64.b64decode(items[0]["b64_json"])
                raise ProviderError(f"job {label} selesai tanpa file")
            if status == "failed":
                err = job.get("error") or {}
                status_code = int(err.get("status") or 502)
                message = str(err.get("message") or "unknown")
                if is_policy_refusal(message):
                    what = "prompt visual scene ini" if label == "video" else "prompt atau lirik lagu"
                    raise ProviderError(f"ditolak filter konten/hak cipta model {label} — ubah {what} "
                                        f"({message[-220:]})", status=422, retryable=False)
                raise ProviderError(f"job {label} gagal: {message}", status=status_code,
                                    retryable=status_code >= 500 or status_code == 429 or is_connection_failure(message))
        raise ProviderError(f"job {label} melebihi batas waktu", status=504)

    # ── music ──────────────────────────────────────────────────────────
    def generate_music(self, model: str, prompt: str, *, lyrics: str = "", instrumental: bool = False,
                       on_job=None, should_cancel=None, on_poll=None) -> MusicResult:
        """One song through ``POST /v1/music/generations``. Submitted once: a
        submit whose answer never came back may still be running (and billed) on
        the router, so it is reported, not sent again. ``on_job(id)`` gets the
        router job id as soon as it exists, so a restart can resume polling."""
        body: dict = {"model": model, "prompt": prompt, "instrumental": bool(instrumental), "async": True}
        if lyrics and not instrumental:
            body["lyrics"] = lyrics
        try:
            resp = self.http.request("POST", f"{self.base}/v1/music/generations", headers=self._headers(),
                                     json=body, timeout=MUSIC_SUBMIT_TIMEOUT)
        except requests.Timeout as exc:
            raise ProviderError("generate musik: router tidak menjawab saat submit; lagu mungkin tetap dibuat, "
                                "cek router dulu sebelum mencoba lagi", status=504, retryable=False) from exc
        except requests.RequestException as exc:
            raise ProviderError(f"generate musik: koneksi ke endpoint gagal ({type(exc).__name__})", status=502,
                                retryable=False) from exc
        if resp.status_code == 202:
            job_id = str((resp.json() or {}).get("id") or "")
            if on_job and job_id:
                on_job(job_id)
            return self.wait_music(job_id, should_cancel=should_cancel, on_poll=on_poll)
        if resp.status_code == 200:
            return self._music_from_body(resp.json())
        err = self._error(resp, "generate musik")
        err.retryable = False  # never re-submitted automatically: songs cost quota upstream
        raise err

    def wait_music(self, job_id: str, should_cancel=None, on_poll=None) -> MusicResult:
        """The song of a music job already submitted (also after a restart)."""
        return MusicResult(self._poll_media_job(job_id, "musik", MUSIC_POLL_SECONDS, MUSIC_MAX_WAIT, should_cancel,
                                                on_poll))

    def _music_from_body(self, body: dict) -> MusicResult:
        items = (body or {}).get("data") or [{}]
        item = items[0] if isinstance(items[0], dict) else {}
        if item.get("b64_json"):
            return MusicResult(base64.b64decode(item["b64_json"]), str(item.get("format") or ""))
        if item.get("url"):
            return MusicResult(self._download(item["url"]), str(item.get("format") or ""))
        raise ProviderError("respons musik tidak berisi file", retryable=False)
