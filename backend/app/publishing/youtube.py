"""YouTube Data API v3 & Google OAuth 2.0 client (pure httpx, Python 3.10+).

Supports full YouTube Studio workflows without heavy Google SDK dependencies:
- OAuth 2.0 authorization URL, code exchange, automatic refresh-token rotation
- Channel profile & playlist listing
- Chunked resumable video upload (low RAM for Android PRoot servers)
- Custom thumbnail upload, SRT caption upload, playlist assignment
- Post-upload metadata & privacy/schedule updates (Private / Unlisted / Public / Scheduled)
- Live video status, processing state, and analytics sync
- AI-assisted YouTube SEO metadata generation (title, description, tags, category)
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

import httpx

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
YT_API_BASE = "https://www.googleapis.com/youtube/v3"
YT_UPLOAD_BASE = "https://www.googleapis.com/upload/youtube/v3"

YOUTUBE_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",
)

# Standard YouTube Data API v3 video categories.
YOUTUBE_CATEGORIES: tuple[dict[str, str], ...] = (
    {"id": "27", "name": "Education", "label_id": "Edukasi"},
    {"id": "24", "name": "Entertainment", "label_id": "Hiburan"},
    {"id": "1", "name": "Film & Animation", "label_id": "Film & Animasi"},
    {"id": "10", "name": "Music", "label_id": "Musik"},
    {"id": "22", "name": "People & Blogs", "label_id": "Orang & Blog"},
    {"id": "23", "name": "Comedy", "label_id": "Komedi"},
    {"id": "26", "name": "Howto & Style", "label_id": "Cara & Gaya"},
    {"id": "28", "name": "Science & Technology", "label_id": "Sains & Teknologi"},
    {"id": "20", "name": "Gaming", "label_id": "Game"},
    {"id": "15", "name": "Pets & Animals", "label_id": "Hewan Peliharaan"},
    {"id": "17", "name": "Sports", "label_id": "Olahraga"},
    {"id": "19", "name": "Travel & Events", "label_id": "Perjalanan & Acara"},
    {"id": "25", "name": "News & Politics", "label_id": "Berita & Politik"},
    {"id": "2", "name": "Autos & Vehicles", "label_id": "Otomotif"},
)

VALID_CATEGORIES = {c["id"] for c in YOUTUBE_CATEGORIES}
VALID_VISIBILITIES = ("draft", "private", "unlisted", "public", "scheduled")
VALID_LICENSES = ("youtube", "creativeCommon")
VALID_THUMB_MODES = ("auto", "custom", "none")

CHUNK_BYTES = 4 * 1024 * 1024  # 4 MiB chunks (multiple of 256 KiB as required by YouTube resumable API)
MAX_THUMBNAIL_BYTES = 2 * 1024 * 1024

DEFAULT_POST_PAYLOAD: dict[str, Any] = {
    "title": "",
    "description": "",
    "tags": [],
    "category_id": "27",
    "privacy_status": "private",
    "publish_at": "",
    "made_for_kids": False,
    "contains_synthetic_media": True,
    "license": "youtube",
    "embeddable": True,
    "public_stats_viewable": True,
    "notify_subscribers": True,
    "default_language": "id",
    "default_audio_language": "id",
    "recording_date": "",
    "playlist_id": "",
    "playlist_title": "",
    "upload_captions": True,
    "caption_language": "id",
    "thumbnail_mode": "auto",
    "thumbnail_time": 2.0,
    "thumbnail_file": "",
    "is_short": False,
}


class YouTubeError(RuntimeError):
    """Clean, user-facing error from Google OAuth or YouTube Data API v3."""

    def __init__(self, message: str, *, status: int = 0, reason: str = "", auth_expired: bool = False):
        super().__init__(message)
        self.message = message
        self.status = status
        self.reason = reason
        self.auth_expired = auth_expired


def _parse_google_error(resp: httpx.Response, fallback: str) -> YouTubeError:
    status = int(resp.status_code)
    reason = ""
    detail = ""
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if isinstance(data, dict):
        if isinstance(data.get("error"), dict):
            err = data["error"]
            detail = str(err.get("message") or "").strip()
            errors = err.get("errors")
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                reason = str(errors[0].get("reason") or "")
        elif isinstance(data.get("error"), str):
            reason = str(data.get("error") or "")
            detail = str(data.get("error_description") or data.get("error") or "").strip()
    auth_expired = status == 401 or reason in ("invalid_grant", "authError", "unauthorized")
    if reason == "quotaExceeded":
        msg = "Kuota harian YouTube Data API v3 habis. Coba lagi besok atau ajukan kenaikan kuota di Google Cloud."
    elif reason == "uploadLimitExceeded":
        msg = "Batas upload harian channel YouTube tercapai."
    elif "custom video thumbnails" in detail.lower() or reason == "forbidden" and "thumbnail" in fallback.lower():
        msg = "Channel YouTube belum mengaktifkan fitur Thumbnail Kustom (verifikasi nomor HP di YouTube Studio → Setelan → Channel → Kelayakan fitur)."
    elif auth_expired:
        msg = f"Sesi OAuth YouTube kedaluwarsa atau dicabut ({detail or reason or '401'}). Hubungkan ulang di Pengaturan."
    elif detail:
        msg = f"{fallback}: {detail}"
    else:
        msg = f"{fallback} (HTTP {status})"
    return YouTubeError(msg[:400], status=status, reason=reason, auth_expired=auth_expired)


def parse_client_secret_json(raw_text: str) -> dict[str, str]:
    """Extract client_id, client_secret, and optional redirect_uri from Google's client_secret.json."""
    try:
        data = json.loads(raw_text)
    except ValueError as exc:
        raise ValueError("Format JSON Google OAuth tidak valid") from exc
    if not isinstance(data, dict):
        raise ValueError("JSON OAuth harus berupa objek")
    block = data.get("web") or data.get("installed") or data
    if not isinstance(block, dict):
        raise ValueError("Bagian 'web' atau 'installed' tidak ditemukan dalam JSON OAuth")
    client_id = str(block.get("client_id") or "").strip()
    client_secret = str(block.get("client_secret") or "").strip()
    redirects = block.get("redirect_uris")
    redirect_uri = ""
    if isinstance(redirects, list):
        for uri in redirects:
            text = str(uri or "").strip()
            if "/api/publish/youtube/oauth/callback" in text:
                redirect_uri = text
                break
    if not client_id or not client_secret:
        raise ValueError("client_id dan client_secret wajib ada di JSON Google OAuth")
    return {"client_id": client_id, "client_secret": client_secret, "redirect_uri": redirect_uri}


def build_auth_url(client_id: str, redirect_uri: str, state: str) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(YOUTUBE_SCOPES),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    }
    return f"{GOOGLE_AUTH_URL}?{urllib.parse.urlencode(params)}"


def _iso_utc(raw: str) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError("Format tanggal/waktu jadwal publikasi tidak valid (gunakan ISO-8601)") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    else:
        parsed = parsed.astimezone(dt.timezone.utc)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_tags(raw_tags: Any) -> list[str]:
    if isinstance(raw_tags, str):
        items = [part.strip().lstrip("#") for part in re.split(r"[,;\n]+", raw_tags)]
    elif isinstance(raw_tags, list):
        items = [str(part or "").strip().lstrip("#") for part in raw_tags]
    else:
        items = []
    out: list[str] = []
    seen: set[str] = set()
    total_len = 0
    for tag in items:
        clean = " ".join(tag.split())[:60]
        if not clean:
            continue
        key = clean.lower()
        if key in seen:
            continue
        # YouTube counts comma-separated tag string length with a 500-char cap.
        add_len = len(clean) + (1 if out else 0)
        if total_len + add_len > 495:
            break
        seen.add(key)
        out.append(clean)
        total_len += add_len
    return out


def normalize_post_payload(raw: dict[str, Any] | None, *, fallback_title: str = "", default_lang: str = "id") -> dict[str, Any]:
    src = dict(raw or {})
    out = dict(DEFAULT_POST_PAYLOAD)
    lang_code = (default_lang or "id").split("-")[0].lower() or "id"
    out["default_language"] = lang_code
    out["default_audio_language"] = lang_code
    out["caption_language"] = lang_code

    title = " ".join(str(src.get("title") if src.get("title") is not None else fallback_title).split())[:100]
    out["title"] = title
    out["description"] = str(src.get("description") or "").strip()[:5000]
    out["tags"] = _clean_tags(src.get("tags"))

    cat = str(src.get("category_id") or out["category_id"]).strip()
    out["category_id"] = cat if cat in VALID_CATEGORIES else "27"

    privacy = str(src.get("privacy_status") or out["privacy_status"]).strip().lower()
    out["privacy_status"] = privacy if privacy in VALID_VISIBILITIES else "private"

    publish_at = _iso_utc(str(src.get("publish_at") or "")) if src.get("publish_at") else ""
    out["publish_at"] = publish_at
    if out["privacy_status"] == "scheduled" and not publish_at:
        raise ValueError("Tanggal & jam publikasi wajib diisi untuk mode Terjadwal")

    for bkey in (
        "made_for_kids",
        "contains_synthetic_media",
        "embeddable",
        "public_stats_viewable",
        "notify_subscribers",
        "upload_captions",
        "is_short",
    ):
        if bkey in src and src[bkey] is not None:
            out[bkey] = bool(src[bkey])

    lic = str(src.get("license") or out["license"]).strip()
    out["license"] = lic if lic in VALID_LICENSES else "youtube"

    for lkey in ("default_language", "default_audio_language", "caption_language"):
        val = str(src.get(lkey) or out[lkey]).strip().split("-")[0].lower()[:10]
        if val:
            out[lkey] = val

    out["recording_date"] = str(src.get("recording_date") or "").strip()[:32]
    out["playlist_id"] = str(src.get("playlist_id") or "").strip()[:80]
    out["playlist_title"] = str(src.get("playlist_title") or "").strip()[:150]

    tmode = str(src.get("thumbnail_mode") or out["thumbnail_mode"]).strip().lower()
    out["thumbnail_mode"] = tmode if tmode in VALID_THUMB_MODES else "auto"
    try:
        out["thumbnail_time"] = max(0.0, float(src.get("thumbnail_time") if src.get("thumbnail_time") is not None else 2.0))
    except (TypeError, ValueError):
        out["thumbnail_time"] = 2.0
    out["thumbnail_file"] = str(src.get("thumbnail_file") or "").strip()[:160]
    return out


def _video_body(payload: dict[str, Any], *, include_id: str | None = None) -> dict[str, Any]:
    privacy = payload.get("privacy_status") or "private"
    api_privacy = "private" if privacy in ("draft", "scheduled", "private") else privacy
    snippet: dict[str, Any] = {
        "title": (payload.get("title") or "Untitled Video")[:100],
        "description": (payload.get("description") or "")[:5000],
        "categoryId": str(payload.get("category_id") or "27"),
    }
    if payload.get("tags"):
        snippet["tags"] = list(payload["tags"])
    if payload.get("default_language"):
        snippet["defaultLanguage"] = payload["default_language"]
    if payload.get("default_audio_language"):
        snippet["defaultAudioLanguage"] = payload["default_audio_language"]

    status_block: dict[str, Any] = {
        "privacyStatus": api_privacy,
        "selfDeclaredMadeForKids": bool(payload.get("made_for_kids", False)),
        "embeddable": bool(payload.get("embeddable", True)),
        "license": payload.get("license") or "youtube",
        "publicStatsViewable": bool(payload.get("public_stats_viewable", True)),
        "containsSyntheticMedia": bool(payload.get("contains_synthetic_media", True)),
    }
    if privacy == "scheduled" and payload.get("publish_at"):
        status_block["publishAt"] = payload["publish_at"]

    body: dict[str, Any] = {"snippet": snippet, "status": status_block}
    if include_id:
        body["id"] = include_id
    return body


def derive_status(video_resource: dict[str, Any]) -> str:
    """Translate YouTube API video resource into Sandroid Studio post status."""
    status = video_resource.get("status") or {}
    proc = video_resource.get("processingDetails") or {}
    upload_status = str(status.get("uploadStatus") or "").lower()
    proc_status = str(proc.get("processingStatus") or "").lower()
    privacy = str(status.get("privacyStatus") or "").lower()
    publish_at = str(status.get("publishAt") or "").strip()

    if upload_status in ("failed", "rejected", "deleted") or proc_status == "failed":
        return "failed"
    if proc_status == "processing":
        return "processing"
    if privacy == "public":
        return "published"
    if privacy == "private" and publish_at:
        return "scheduled"
    if privacy == "unlisted":
        return "unlisted"
    if privacy == "private":
        return "private"
    return "private"


def extract_remote_summary(video_resource: dict[str, Any]) -> dict[str, Any]:
    snippet = video_resource.get("snippet") or {}
    status = video_resource.get("status") or {}
    proc = video_resource.get("processingDetails") or {}
    stats = video_resource.get("statistics") or {}
    return {
        "videoId": video_resource.get("id") or "",
        "title": snippet.get("title") or "",
        "channelId": snippet.get("channelId") or "",
        "channelTitle": snippet.get("channelTitle") or "",
        "publishedAt": snippet.get("publishedAt") or "",
        "uploadStatus": status.get("uploadStatus") or "",
        "privacyStatus": status.get("privacyStatus") or "",
        "publishAt": status.get("publishAt") or "",
        "rejectionReason": status.get("rejectionReason") or "",
        "failureReason": status.get("failureReason") or "",
        "madeForKids": bool(status.get("madeForKids") or status.get("selfDeclaredMadeForKids")),
        "processingStatus": proc.get("processingStatus") or "",
        "viewCount": int(stats.get("viewCount") or 0),
        "likeCount": int(stats.get("likeCount") or 0),
        "commentCount": int(stats.get("commentCount") or 0),
    }


def video_urls(video_id: str, *, is_short: bool = False) -> tuple[str, str]:
    vid = str(video_id or "").strip()
    if not vid:
        return "", ""
    watch = f"https://youtube.com/shorts/{vid}" if is_short else f"https://youtu.be/{vid}"
    studio = f"https://studio.youtube.com/video/{vid}/edit"
    return watch, studio


class YouTubeClient:
    """Thin, testable httpx client for Google OAuth 2.0 + YouTube Data API v3."""

    def __init__(self, *, timeout: float = 60.0, transport: httpx.BaseTransport | None = None):
        self._timeout = timeout
        self._transport = transport

    def _http(self, timeout: float | None = None) -> httpx.Client:
        return httpx.Client(timeout=timeout or self._timeout, transport=self._transport)

    def exchange_code(self, client_id: str, client_secret: str, redirect_uri: str, code: str) -> dict[str, Any]:
        with self._http(30.0) as http:
            resp = http.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "redirect_uri": redirect_uri,
                    "code": code,
                    "grant_type": "authorization_code",
                },
            )
        if resp.status_code >= 400:
            raise _parse_google_error(resp, "Gagal menukar kode OAuth YouTube")
        data = resp.json()
        access_token = str(data.get("access_token") or "")
        if not access_token:
            raise YouTubeError("Google OAuth tidak mengembalikan access_token")
        return {
            "access_token": access_token,
            "refresh_token": str(data.get("refresh_token") or ""),
            "expires_at": int(time.time()) + max(60, int(data.get("expires_in") or 3600)),
            "scope": str(data.get("scope") or " ".join(YOUTUBE_SCOPES)),
        }

    def refresh_access_token(self, client_id: str, client_secret: str, refresh_token: str) -> dict[str, Any]:
        if not refresh_token:
            raise YouTubeError("Refresh token tidak tersedia. Hubungkan ulang channel YouTube.", auth_expired=True)
        with self._http(30.0) as http:
            resp = http.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        if resp.status_code >= 400:
            raise _parse_google_error(resp, "Gagal menyegarkan token YouTube")
        data = resp.json()
        access_token = str(data.get("access_token") or "")
        if not access_token:
            raise YouTubeError("Google OAuth gagal mengembalikan access_token baru", auth_expired=True)
        return {
            "access_token": access_token,
            "refresh_token": str(data.get("refresh_token") or refresh_token),
            "expires_at": int(time.time()) + max(60, int(data.get("expires_in") or 3600)),
            "scope": str(data.get("scope") or " ".join(YOUTUBE_SCOPES)),
        }

    def revoke_token(self, token: str) -> None:
        if not token:
            return
        try:
            with self._http(10.0) as http:
                http.post(GOOGLE_REVOKE_URL, data={"token": token})
        except httpx.HTTPError:
            pass

    def fetch_my_channel(self, access_token: str) -> dict[str, Any]:
        with self._http(30.0) as http:
            resp = http.get(
                f"{YT_API_BASE}/channels",
                params={"part": "snippet,statistics", "mine": "true"},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if resp.status_code >= 400:
            raise _parse_google_error(resp, "Gagal membaca info channel YouTube")
        items = (resp.json() or {}).get("items") or []
        if not items:
            raise YouTubeError("Akun Google ini belum memiliki channel YouTube aktif.")
        item = items[0]
        snip = item.get("snippet") or {}
        stats = item.get("statistics") or {}
        thumbs = snip.get("thumbnails") or {}
        avatar = (thumbs.get("medium") or thumbs.get("default") or thumbs.get("high") or {}).get("url") or ""
        return {
            "external_id": str(item.get("id") or ""),
            "name": str(snip.get("title") or "YouTube Channel"),
            "handle": str(snip.get("customUrl") or ""),
            "avatar_url": str(avatar),
            "meta": {
                "subscribers": int(stats.get("subscriberCount") or 0),
                "video_count": int(stats.get("videoCount") or 0),
                "view_count": int(stats.get("viewCount") or 0),
            },
        }

    def fetch_my_playlists(self, access_token: str) -> list[dict[str, Any]]:
        with self._http(30.0) as http:
            resp = http.get(
                f"{YT_API_BASE}/playlists",
                params={"part": "snippet,contentDetails,status", "mine": "true", "maxResults": 50},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if resp.status_code >= 400:
            raise _parse_google_error(resp, "Gagal membaca daftar playlist YouTube")
        items = (resp.json() or {}).get("items") or []
        out: list[dict[str, Any]] = []
        for it in items:
            snip = it.get("snippet") or {}
            cd = it.get("contentDetails") or {}
            st = it.get("status") or {}
            out.append({
                "id": str(it.get("id") or ""),
                "title": str(snip.get("title") or "Playlist"),
                "item_count": int(cd.get("itemCount") or 0),
                "privacy": str(st.get("privacyStatus") or "private"),
            })
        return out

    def upload_video_resumable(
        self,
        access_token: str,
        video_path: Path,
        payload: dict[str, Any],
        *,
        on_progress: Callable[[float], None] | None = None,
        is_canceled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        if not video_path.is_file():
            raise YouTubeError(f"File video tidak ditemukan: {video_path.name}")
        total = video_path.stat().st_size
        if total <= 0:
            raise YouTubeError("File video kosong (0 byte)")

        body = _video_body(payload)
        notify = "true" if payload.get("notify_subscribers", True) else "false"
        init_headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(total),
            "X-Upload-Content-Type": "video/mp4",
        }
        with self._http(60.0) as http:
            init_resp = http.post(
                f"{YT_UPLOAD_BASE}/videos",
                params={"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": notify},
                headers=init_headers,
                content=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            )
        if init_resp.status_code >= 400:
            raise _parse_google_error(init_resp, "Gagal memulai sesi upload YouTube")
        upload_url = init_resp.headers.get("Location") or init_resp.headers.get("location")
        if not upload_url:
            raise YouTubeError("YouTube tidak mengembalikan URL upload resumable (header Location kosong)")

        offset = 0
        with video_path.open("rb") as fh, self._http(180.0) as http:
            while offset < total:
                if is_canceled and is_canceled():
                    raise InterruptedError("Upload dibatalkan")
                fh.seek(offset)
                chunk = fh.read(CHUNK_BYTES)
                if not chunk:
                    break
                end = offset + len(chunk) - 1
                resp = http.put(
                    upload_url,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Content-Type": "video/mp4",
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{total}",
                    },
                    content=chunk,
                )
                if resp.status_code in (200, 201):
                    if on_progress:
                        on_progress(1.0)
                    return resp.json()
                if resp.status_code == 308:
                    rng = resp.headers.get("Range") or resp.headers.get("range") or ""
                    match = re.search(r"bytes=0-(\d+)", rng)
                    offset = int(match.group(1)) + 1 if match else end + 1
                    if on_progress:
                        on_progress(min(0.99, offset / total))
                    continue
                raise _parse_google_error(resp, "Upload video ke YouTube gagal")
        raise YouTubeError("Upload selesai tanpa respons video dari YouTube")

    def upload_thumbnail(self, access_token: str, video_id: str, image_path: Path) -> dict[str, Any]:
        if not image_path.is_file():
            raise YouTubeError("File thumbnail tidak ditemukan")
        raw = image_path.read_bytes()
        if len(raw) > MAX_THUMBNAIL_BYTES:
            raise YouTubeError("Ukuran thumbnail melebihi batas 2 MB YouTube")
        mime = "image/png" if image_path.suffix.lower() == ".png" else "image/jpeg"
        with self._http(60.0) as http:
            resp = http.post(
                f"{YT_UPLOAD_BASE}/thumbnails/set",
                params={"videoId": video_id, "uploadType": "media"},
                headers={"Authorization": f"Bearer {access_token}", "Content-Type": mime},
                content=raw,
            )
        if resp.status_code >= 400:
            raise _parse_google_error(resp, "Gagal mengunggah thumbnail YouTube")
        return resp.json()

    def upload_caption_srt(
        self,
        access_token: str,
        video_id: str,
        srt_path: Path,
        *,
        language: str = "id",
        name: str = "Subtitles",
    ) -> dict[str, Any]:
        if not srt_path.is_file():
            raise YouTubeError("File subtitle .srt tidak ditemukan")
        boundary = "sav_yt_caption_boundary_7f3a"
        meta = json.dumps(
            {"snippet": {"videoId": video_id, "language": language or "id", "name": name or "Subtitles", "isDraft": False}},
            ensure_ascii=False,
        ).encode("utf-8")
        srt_bytes = srt_path.read_bytes()
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("utf-8")
            + meta
            + f"\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n".encode("utf-8")
            + srt_bytes
            + f"\r\n--{boundary}--\r\n".encode("utf-8")
        )
        with self._http(60.0) as http:
            resp = http.post(
                f"{YT_UPLOAD_BASE}/captions",
                params={"uploadType": "multipart", "part": "snippet", "sync": "false"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": f"multipart/related; boundary={boundary}",
                },
                content=body,
            )
        if resp.status_code >= 400:
            raise _parse_google_error(resp, "Gagal mengunggah subtitle ke YouTube")
        return resp.json()

    def add_to_playlist(self, access_token: str, playlist_id: str, video_id: str) -> dict[str, Any]:
        with self._http(30.0) as http:
            resp = http.post(
                f"{YT_API_BASE}/playlistItems",
                params={"part": "snippet"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                },
                json={
                    "snippet": {
                        "playlistId": playlist_id,
                        "resourceId": {"kind": "youtube#video", "videoId": video_id},
                    }
                },
            )
        if resp.status_code >= 400:
            raise _parse_google_error(resp, "Gagal memasukkan video ke playlist YouTube")
        return resp.json()

    def update_video_metadata(self, access_token: str, video_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = _video_body(payload, include_id=video_id)
        with self._http(45.0) as http:
            resp = http.put(
                f"{YT_API_BASE}/videos",
                params={"part": "snippet,status"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                },
                json=body,
            )
        if resp.status_code >= 400:
            raise _parse_google_error(resp, "Gagal memperbarui metadata/status video di YouTube")
        return resp.json()

    def fetch_video_status(self, access_token: str, video_id: str) -> dict[str, Any]:
        with self._http(30.0) as http:
            resp = http.get(
                f"{YT_API_BASE}/videos",
                params={"part": "snippet,status,processingDetails,statistics", "id": video_id},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if resp.status_code >= 400:
            raise _parse_google_error(resp, "Gagal menyinkronkan status video dari YouTube")
        items = (resp.json() or {}).get("items") or []
        if not items:
            raise YouTubeError("Video tidak ditemukan di YouTube (mungkin sudah dihapus di YouTube Studio).")
        return items[0]


def generate_ai_metadata(
    provider_client,
    chat_model: str,
    *,
    title: str,
    prompt: str,
    scenes: list[dict[str, Any]],
    lyrics: str = "",
    language: str = "id-ID",
    is_short: bool = False,
) -> dict[str, Any]:
    """Ask the project's chat model to draft YouTube Studio SEO metadata."""
    lang_label = "Indonesian" if (language or "id").lower().startswith("id") else "English"
    narration_lines = [str(s.get("narration") or "").strip() for s in scenes if str(s.get("narration") or "").strip()]
    cat_list = ", ".join(f'{c["id"]}={c["name"]}' for c in YOUTUBE_CATEGORIES)
    sys_msg = (
        "You are a YouTube Studio SEO specialist. Write clean, clickable, honest metadata for the video. "
        "Respond ONLY with valid JSON (no markdown fences) matching:\n"
        '{"title": "... (max 95 chars)", "description": "... (engaging summary, key highlights, 3-5 relevant hashtags)", '
        '"tags": ["tag1", "tag2", ... (8-14 concise keywords)], '
        '"category_id": "<one of the IDs>", "made_for_kids": true/false}\n'
        f"Language: {lang_label}. Valid category_id values: {cat_list}."
        + (" This is a vertical YouTube Short: include #Shorts in description." if is_short else "")
    )
    user_parts = [f"Project title: {title or '(untitled)'}", f"Video prompt: {prompt[:1600]}"]
    if lyrics:
        user_parts.append(f"Song lyrics:\n{lyrics[:1200]}")
    elif narration_lines:
        user_parts.append("Narration:\n" + "\n".join(narration_lines[:20])[:1200])
    raw = provider_client.chat(
        chat_model,
        [{"role": "system", "content": sys_msg}, {"role": "user", "content": "\n\n".join(user_parts)}],
        temperature=0.5,
        max_tokens=1200,
    )
    text = str(raw or "").strip()
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("Model AI tidak mengembalikan JSON metadata YouTube yang valid")
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("Metadata AI harus berupa objek JSON")
    cat = str(data.get("category_id") or "27").strip()
    return {
        "title": " ".join(str(data.get("title") or title).split())[:100],
        "description": str(data.get("description") or "").strip()[:5000],
        "tags": _clean_tags(data.get("tags")),
        "category_id": cat if cat in VALID_CATEGORIES else "27",
        "made_for_kids": bool(data.get("made_for_kids", False)),
    }
