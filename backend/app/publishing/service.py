"""Shared publishing orchestration for API endpoints and background worker jobs."""

from __future__ import annotations

import json
import logging
import subprocess
import time
from pathlib import Path
from typing import Any, Callable

from app.db import Database
from app.publishing.youtube import (
    MAX_THUMBNAIL_BYTES,
    YOUTUBE_CATEGORIES,
    YOUTUBE_SCOPES,
    YouTubeClient,
    YouTubeError,
    derive_status,
    extract_remote_summary,
    normalize_post_payload,
    video_urls,
)
from app.repo import Repo, now
from app.security import SecretBox, mask_secret

log = logging.getLogger("sav.publish")

KEY_YT_CLIENT_ID = "youtube_oauth_client_id"
KEY_YT_CLIENT_SECRET_ENC = "youtube_oauth_client_secret_enc"
KEY_YT_REDIRECT_URI = "youtube_oauth_redirect_uri"


def user_defaults_key(user_id: int) -> str:
    return f"user:{user_id}:youtube_defaults"


def get_youtube_oauth_config(db: Database, box: SecretBox) -> tuple[str, str, str]:
    client_id = db.get_setting(KEY_YT_CLIENT_ID, "").strip()
    enc = db.get_setting(KEY_YT_CLIENT_SECRET_ENC, "").strip()
    secret = box.decrypt(enc) if enc else ""
    redirect_uri = db.get_setting(KEY_YT_REDIRECT_URI, "").strip()
    return client_id, secret, redirect_uri


def public_youtube_oauth_config(
    db: Database,
    box: SecretBox,
    *,
    default_redirect_uri: str = "",
    include_ids: bool = True,
) -> dict[str, Any]:
    client_id, secret, custom_redirect = get_youtube_oauth_config(db, box)
    configured = bool(client_id and secret)
    return {
        "configured": configured,
        "client_id": client_id if include_ids else "",
        "has_client_secret": bool(secret),
        "client_secret_masked": mask_secret(secret) if (secret and include_ids) else "",
        "redirect_uri": custom_redirect,
        "effective_redirect_uri": custom_redirect or default_redirect_uri,
        "default_redirect_uri": default_redirect_uri,
        "scopes": list(YOUTUBE_SCOPES),
        "categories": list(YOUTUBE_CATEGORIES),
    }


def save_youtube_oauth_config(
    db: Database,
    box: SecretBox,
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
    redirect_uri: str | None = None,
) -> None:
    if client_id is not None:
        db.set_setting(KEY_YT_CLIENT_ID, client_id.strip())
    if client_secret is not None and client_secret.strip():
        db.set_setting(KEY_YT_CLIENT_SECRET_ENC, box.encrypt(client_secret.strip()))
    if redirect_uri is not None:
        db.set_setting(KEY_YT_REDIRECT_URI, redirect_uri.strip())


def clear_youtube_oauth_config(db: Database) -> None:
    db.execute(
        "DELETE FROM settings WHERE key IN (?, ?, ?)",
        (KEY_YT_CLIENT_ID, KEY_YT_CLIENT_SECRET_ENC, KEY_YT_REDIRECT_URI),
    )


def get_user_youtube_defaults(db: Database, user_id: int) -> dict[str, Any]:
    raw = db.get_setting(user_defaults_key(user_id), "")
    base = {
        "privacy_status": "private",
        "category_id": "27",
        "made_for_kids": False,
        "contains_synthetic_media": True,
        "default_language": "id",
        "upload_captions": True,
        "notify_subscribers": True,
        "thumbnail_mode": "auto",
        "auto_post_on_render": False,
    }
    if not raw:
        return base
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            return {**base, **parsed}
    except ValueError:
        pass
    return base


def save_user_youtube_defaults(db: Database, user_id: int, patch: dict[str, Any]) -> dict[str, Any]:
    current = get_user_youtube_defaults(db, user_id)
    allowed = set(current.keys())
    for k, v in patch.items():
        if k in allowed and v is not None:
            current[k] = v
    db.set_setting(user_defaults_key(user_id), json.dumps(current, ensure_ascii=False))
    return current


def ensure_valid_access_token(
    repo: Repo,
    box: SecretBox,
    yt_client: YouTubeClient,
    user_id: int,
    account_id: int,
) -> tuple[str, dict[str, Any]]:
    account = repo.social_account(user_id, account_id, include_creds=True)
    if not account:
        raise YouTubeError("Akun YouTube tidak ditemukan")
    try:
        creds = json.loads(box.decrypt(account["creds_enc"]))
    except Exception as exc:
        repo.update_social_account(user_id, account_id, status="expired", last_error="Kredensial tidak dapat didekripsi")
        raise YouTubeError("Kredensial akun YouTube rusak. Hubungkan ulang di Pengaturan.", auth_expired=True) from exc

    access_token = str(creds.get("access_token") or "")
    refresh_token = str(creds.get("refresh_token") or "")
    expires_at = int(creds.get("expires_at") or 0)
    if access_token and expires_at > int(time.time()) + 120:
        return access_token, account

    client_id, client_secret, _ = get_youtube_oauth_config(repo.db, box)
    if not client_id or not client_secret:
        raise YouTubeError("Konfigurasi OAuth YouTube (Client ID & Secret) belum lengkap di Pengaturan.")
    try:
        refreshed = yt_client.refresh_access_token(client_id, client_secret, refresh_token)
    except YouTubeError as exc:
        if exc.auth_expired:
            repo.update_social_account(user_id, account_id, status="expired", last_error=exc.message)
        else:
            repo.update_social_account(user_id, account_id, status="error", last_error=exc.message)
        raise

    new_creds = {**creds, **refreshed}
    repo.update_social_account(
        user_id,
        account_id,
        creds_enc=box.encrypt(json.dumps(new_creds)),
        status="connected",
        last_error="",
    )
    return new_creds["access_token"], repo.social_account(user_id, account_id) or account


def sync_account(
    repo: Repo,
    box: SecretBox,
    yt_client: YouTubeClient,
    user_id: int,
    account_id: int,
) -> dict[str, Any]:
    access_token, account = ensure_valid_access_token(repo, box, yt_client, user_id, account_id)
    channel = yt_client.fetch_my_channel(access_token)
    playlists: list[dict[str, Any]] = []
    try:
        playlists = yt_client.fetch_my_playlists(access_token)
    except YouTubeError as exc:
        log.warning("YouTube playlist sync skipped for account %s: %s", account_id, exc.message)
    meta = {**(account.get("meta") or {}), **(channel.get("meta") or {}), "playlists": playlists, "synced_at": now()}
    updated = repo.update_social_account(
        user_id,
        account_id,
        name=channel["name"],
        handle=channel["handle"],
        avatar_url=channel["avatar_url"],
        meta=meta,
        status="connected",
        last_error="",
    )
    return updated or account


def extract_video_thumbnail(video_path: Path, seconds: float, out_path: Path) -> Path:
    """Extract a crisp 1280x720 JPEG thumbnail (<2MB) from ``video_path`` using ffmpeg."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    ts = max(0.0, float(seconds or 0.0))
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{ts:.2f}", "-i", str(video_path),
        "-frames:v", "1",
        "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:black",
        "-q:v", "3",
        str(out_path),
    ]
    res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
    if res.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
        # Fallback to frame 0 if requested timestamp exceeded video duration.
        cmd_fb = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(video_path), "-frames:v", "1",
            "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:black",
            "-q:v", "3", str(out_path),
        ]
        res2 = subprocess.run(cmd_fb, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        if res2.returncode != 0 or not out_path.is_file():
            raise YouTubeError("Gagal mengekstrak frame thumbnail dari video")
    return out_path


def save_custom_thumbnail(raw_bytes: bytes, out_path: Path) -> Path:
    """Validate and save an uploaded PNG/JPG/WEBP thumbnail, fitting under 2MB JPEG if needed."""
    if not raw_bytes or len(raw_bytes) > 10 * 1024 * 1024:
        raise ValueError("File thumbnail harus 1 byte – 10 MB")
    is_png = raw_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    is_jpg = raw_bytes[:3] == b"\xff\xd8\xff"
    is_webp = raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"
    if not (is_png or is_jpg or is_webp):
        raise ValueError("Format thumbnail harus PNG, JPG, atau WEBP")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".raw")
    tmp.write_bytes(raw_bytes)
    try:
        cmd = [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(tmp), "-frames:v", "1",
            "-vf", "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2:black",
            "-q:v", "3", str(out_path),
        ]
        res = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30)
        if res.returncode == 0 and out_path.is_file() and out_path.stat().st_size <= MAX_THUMBNAIL_BYTES:
            return out_path
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        tmp.unlink(missing_ok=True)
    if (is_png or is_jpg) and len(raw_bytes) <= MAX_THUMBNAIL_BYTES:
        out_path.write_bytes(raw_bytes)
        return out_path
    raise ValueError("Gagal memproses thumbnail ke batas 2 MB YouTube")


def publish_youtube_post(
    repo: Repo,
    box: SecretBox,
    yt_client: YouTubeClient,
    projects_dir: Path,
    user_id: int,
    post_id: int,
    *,
    on_progress: Callable[[float, str], None] | None = None,
    is_canceled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    post = repo.social_post(user_id, post_id)
    if not post:
        raise YouTubeError("Draft post YouTube tidak ditemukan")
    project = repo.project(user_id, post["project_id"])
    if not project:
        raise YouTubeError("Project tidak ditemukan")

    root = Path(projects_dir) / str(project["id"])
    video_path = root / "final.mp4"
    if not video_path.is_file():
        raise YouTubeError("Video final (final.mp4) belum selesai dirender")

    account_id = post.get("account_id")
    if not account_id:
        default_acc = repo.default_social_account(user_id, "youtube")
        if not default_acc:
            raise YouTubeError("Belum ada channel YouTube yang terhubung. Hubungkan di Pengaturan → Auto Post.")
        account_id = default_acc["id"]
        repo.update_social_post(user_id, post_id, account_id=account_id)

    payload = normalize_post_payload(
        post.get("payload") or {},
        fallback_title=project.get("title") or f"Video #{project['id']}",
        default_lang=project.get("language") or "id-ID",
    )
    if payload["privacy_status"] == "draft":
        # Uploading a local draft uploads it to YouTube Studio as Private so it stays unpublished.
        payload["privacy_status"] = "private"

    def report(pct: float, msg: str) -> None:
        repo.update_social_post(user_id, post_id, progress=round(pct, 3))
        if on_progress:
            on_progress(pct, msg)

    repo.update_social_post(user_id, post_id, status="uploading", progress=0.02, error="")
    report(0.05, "Menyegarkan token YouTube…")
    try:
        access_token, _acc = ensure_valid_access_token(repo, box, yt_client, user_id, account_id)

        def _chunk_cb(frac: float) -> None:
            pct = 0.08 + frac * 0.72
            report(pct, f"Mengunggah video ke YouTube ({int(round(frac * 100))}%)…")

        report(0.08, "Memulai upload resumable ke YouTube…")
        uploaded = yt_client.upload_video_resumable(
            access_token,
            video_path,
            payload,
            on_progress=_chunk_cb,
            is_canceled=is_canceled,
        )
        video_id = str(uploaded.get("id") or "").strip()
        if not video_id:
            raise YouTubeError("YouTube tidak mengembalikan video ID setelah upload")

        warnings: list[str] = []
        # Thumbnail step
        thumb_mode = payload.get("thumbnail_mode") or "auto"
        thumb_path: Path | None = None
        if thumb_mode == "custom" and payload.get("thumbnail_file"):
            cand = root / payload["thumbnail_file"]
            if cand.is_file():
                thumb_path = cand
        elif thumb_mode == "auto":
            cand = root / "publish" / f"thumb_post_{post_id}.jpg"
            try:
                thumb_path = extract_video_thumbnail(video_path, float(payload.get("thumbnail_time") or 2.0), cand)
                payload["thumbnail_file"] = f"publish/{cand.name}"
            except YouTubeError as exc:
                warnings.append(f"Thumbnail dilewati: {exc.message}")
        if thumb_path and thumb_path.is_file():
            report(0.84, "Mengunggah thumbnail YouTube…")
            try:
                yt_client.upload_thumbnail(access_token, video_id, thumb_path)
            except YouTubeError as exc:
                warnings.append(f"Thumbnail: {exc.message}")

        # Captions (.srt) step
        srt_path = root / "final.srt"
        if payload.get("upload_captions", True) and srt_path.is_file():
            report(0.90, "Mengunggah subtitle (.srt) ke YouTube…")
            try:
                yt_client.upload_caption_srt(
                    access_token,
                    video_id,
                    srt_path,
                    language=payload.get("caption_language") or payload.get("default_language") or "id",
                )
            except YouTubeError as exc:
                warnings.append(f"Subtitle: {exc.message}")

        # Playlist step
        if payload.get("playlist_id"):
            report(0.95, "Menambahkan video ke playlist…")
            try:
                yt_client.add_to_playlist(access_token, payload["playlist_id"], video_id)
            except YouTubeError as exc:
                warnings.append(f"Playlist: {exc.message}")

        # Final status sync
        report(0.98, "Menyinkronkan status YouTube Studio…")
        latest_resource = uploaded
        try:
            latest_resource = yt_client.fetch_video_status(access_token, video_id)
        except YouTubeError:
            pass

        status = derive_status(latest_resource)
        remote = extract_remote_summary(latest_resource)
        if warnings:
            remote["warnings"] = warnings
        watch_url, studio_url = video_urls(video_id, is_short=bool(payload.get("is_short")))
        ts = now()
        updated = repo.update_social_post(
            user_id,
            post_id,
            status=status,
            external_id=video_id,
            external_url=watch_url,
            studio_url=studio_url,
            payload=payload,
            remote=remote,
            progress=1.0,
            error="",
            published_at=ts if status == "published" else post.get("published_at"),
            last_synced_at=ts,
        )
        return updated or post
    except InterruptedError:
        repo.update_social_post(user_id, post_id, status="draft", progress=0.0, error="Upload dibatalkan")
        raise
    except Exception as exc:
        msg = getattr(exc, "message", None) or str(exc) or type(exc).__name__
        repo.update_social_post(user_id, post_id, status="failed", error=msg[:400])
        raise


def sync_post_status(
    repo: Repo,
    box: SecretBox,
    yt_client: YouTubeClient,
    user_id: int,
    post_id: int,
) -> dict[str, Any]:
    post = repo.social_post(user_id, post_id)
    if not post:
        raise YouTubeError("Post YouTube tidak ditemukan")
    if not post.get("external_id"):
        return post
    if not post.get("account_id"):
        raise YouTubeError("Akun YouTube untuk post ini sudah dihapus")
    access_token, _ = ensure_valid_access_token(repo, box, yt_client, user_id, post["account_id"])
    resource = yt_client.fetch_video_status(access_token, post["external_id"])
    status = derive_status(resource)
    remote = {**(post.get("remote") or {}), **extract_remote_summary(resource)}
    payload = dict(post.get("payload") or {})
    # Keep local privacy_status aligned with live YouTube Studio state.
    if status in ("published", "private", "unlisted", "scheduled"):
        payload["privacy_status"] = "public" if status == "published" else status
        if remote.get("publishAt"):
            payload["publish_at"] = remote["publishAt"]
    ts = now()
    updated = repo.update_social_post(
        user_id,
        post_id,
        status=status,
        payload=payload,
        remote=remote,
        published_at=ts if (status == "published" and not post.get("published_at")) else post.get("published_at"),
        last_synced_at=ts,
        error=remote.get("rejectionReason") or remote.get("failureReason") or "",
    )
    return updated or post


def update_remote_post(
    repo: Repo,
    box: SecretBox,
    yt_client: YouTubeClient,
    projects_dir: Path,
    user_id: int,
    post_id: int,
    raw_payload: dict[str, Any],
    *,
    reupload_thumbnail: bool = False,
) -> dict[str, Any]:
    post = repo.social_post(user_id, post_id)
    if not post:
        raise YouTubeError("Post YouTube tidak ditemukan")
    if not post.get("external_id"):
        raise YouTubeError("Video belum diunggah ke YouTube")
    if not post.get("account_id"):
        raise YouTubeError("Akun YouTube untuk post ini sudah dihapus")
    project = repo.project(user_id, post["project_id"])
    merged = {**(post.get("payload") or {}), **(raw_payload or {})}
    payload = normalize_post_payload(
        merged,
        fallback_title=(project or {}).get("title") or "",
        default_lang=(project or {}).get("language") or "id-ID",
    )
    if payload["privacy_status"] == "draft":
        payload["privacy_status"] = "private"

    access_token, _ = ensure_valid_access_token(repo, box, yt_client, user_id, post["account_id"])
    yt_client.update_video_metadata(access_token, post["external_id"], payload)
    if reupload_thumbnail and payload.get("thumbnail_file"):
        thumb_path = Path(projects_dir) / str(post["project_id"]) / payload["thumbnail_file"]
        if thumb_path.is_file():
            yt_client.upload_thumbnail(access_token, post["external_id"], thumb_path)

    resource = yt_client.fetch_video_status(access_token, post["external_id"])
    status = derive_status(resource)
    remote = {**(post.get("remote") or {}), **extract_remote_summary(resource)}
    watch_url, studio_url = video_urls(post["external_id"], is_short=bool(payload.get("is_short")))
    ts = now()
    updated = repo.update_social_post(
        user_id,
        post_id,
        status=status,
        external_url=watch_url,
        studio_url=studio_url,
        payload=payload,
        remote=remote,
        published_at=ts if (status == "published" and not post.get("published_at")) else post.get("published_at"),
        last_synced_at=ts,
        error="",
    )
    return updated or post
