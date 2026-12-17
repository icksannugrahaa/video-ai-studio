"""YouTube Studio & Social Auto-Post API endpoints."""

from __future__ import annotations

import json
import secrets
import time
import urllib.parse
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.api.deps import admin_user, current_user, services
from app.pipeline import media, presets
from app.publishing import service as pub_service
from app.publishing.youtube import (
    YouTubeError,
    build_auth_url,
    generate_ai_metadata,
    normalize_post_payload,
    parse_client_secret_json,
)

router = APIRouter()
OAUTH_STATE_TTL = 600


class YouTubeConfigBody(BaseModel):
    client_id: str | None = Field(default=None, max_length=300)
    client_secret: str | None = Field(default=None, max_length=300)
    redirect_uri: str | None = Field(default=None, max_length=500)
    client_secret_json: str | None = Field(default=None, max_length=20000)


class YouTubeDefaultsBody(BaseModel):
    privacy_status: str | None = None
    category_id: str | None = None
    made_for_kids: bool | None = None
    contains_synthetic_media: bool | None = None
    default_language: str | None = None
    upload_captions: bool | None = None
    notify_subscribers: bool | None = None
    thumbnail_mode: str | None = None
    auto_post_on_render: bool | None = None


class ManualYouTubeConnectBody(BaseModel):
    refresh_token: str = Field(min_length=10, max_length=2000)


class SavePostBody(BaseModel):
    post_id: int | None = None
    account_id: int | None = None
    platform: str = Field(default="youtube", pattern="^(youtube)$")
    payload: dict[str, Any] = Field(default_factory=dict)


class PublishTriggerBody(BaseModel):
    post_id: int | None = None
    account_id: int | None = None
    payload: dict[str, Any] | None = None


class RemoteUpdateBody(BaseModel):
    payload: dict[str, Any] = Field(default_factory=dict)
    reupload_thumbnail: bool = False


class ThumbnailExtractBody(BaseModel):
    seconds: float = Field(default=2.0, ge=0.0, le=36000.0)


def _default_redirect_uri(request: Request) -> str:
    base = str(request.base_url).rstrip("/")
    return f"{base}/api/publish/youtube/oauth/callback"


def _project_or_404(svc, user: dict, project_id: int) -> dict:
    proj = svc.repo.project(user["id"], project_id)
    if not proj:
        raise HTTPException(404, "project tidak ditemukan")
    return proj


# ── OAuth App Config & User Defaults (Settings page) ───────────────────
@router.get("/publish/youtube/config")
def get_youtube_config(request: Request, user: dict = Depends(current_user), svc=Depends(services)):
    cfg = pub_service.public_youtube_oauth_config(
        svc.db,
        svc.box,
        default_redirect_uri=_default_redirect_uri(request),
        include_ids=(user["role"] == "admin"),
    )
    cfg["defaults"] = pub_service.get_user_youtube_defaults(svc.db, user["id"])
    cfg["can_edit_oauth"] = user["role"] == "admin"
    return cfg


@router.put("/publish/youtube/config")
def save_youtube_config(
    body: YouTubeConfigBody,
    request: Request,
    admin: dict = Depends(admin_user),
    svc=Depends(services),
):
    client_id = body.client_id
    client_secret = body.client_secret
    redirect_uri = body.redirect_uri
    if body.client_secret_json and body.client_secret_json.strip():
        try:
            parsed = parse_client_secret_json(body.client_secret_json)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        client_id = parsed["client_id"]
        client_secret = parsed["client_secret"]
        if not redirect_uri and parsed.get("redirect_uri"):
            redirect_uri = parsed["redirect_uri"]
    pub_service.save_youtube_oauth_config(
        svc.db,
        svc.box,
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
    )
    cfg = pub_service.public_youtube_oauth_config(
        svc.db,
        svc.box,
        default_redirect_uri=_default_redirect_uri(request),
        include_ids=True,
    )
    cfg["defaults"] = pub_service.get_user_youtube_defaults(svc.db, admin["id"])
    cfg["can_edit_oauth"] = True
    return cfg


@router.delete("/publish/youtube/config")
def reset_youtube_config(request: Request, admin: dict = Depends(admin_user), svc=Depends(services)):
    pub_service.clear_youtube_oauth_config(svc.db)
    cfg = pub_service.public_youtube_oauth_config(
        svc.db,
        svc.box,
        default_redirect_uri=_default_redirect_uri(request),
        include_ids=True,
    )
    cfg["defaults"] = pub_service.get_user_youtube_defaults(svc.db, admin["id"])
    cfg["can_edit_oauth"] = True
    return cfg


@router.put("/publish/youtube/defaults")
def save_youtube_defaults(body: YouTubeDefaultsBody, user: dict = Depends(current_user), svc=Depends(services)):
    return pub_service.save_user_youtube_defaults(svc.db, user["id"], body.model_dump(exclude_none=True))


# ── OAuth Flow & Connected Social Accounts ─────────────────────────────
@router.post("/publish/youtube/oauth/start")
def start_youtube_oauth(request: Request, user: dict = Depends(current_user), svc=Depends(services)):
    client_id, client_secret, custom_redirect = pub_service.get_youtube_oauth_config(svc.db, svc.box)
    if not client_id or not client_secret:
        raise HTTPException(400, "Konfigurasi Google OAuth (Client ID & Client Secret) belum diisi di Pengaturan")
    redirect_uri = custom_redirect or _default_redirect_uri(request)
    nonce = secrets.token_urlsafe(24)
    state_payload = {"user_id": user["id"], "redirect_uri": redirect_uri, "expires_at": int(time.time()) + OAUTH_STATE_TTL}
    svc.db.set_setting(f"yt_oauth_state:{nonce}", json.dumps(state_payload))
    return {"auth_url": build_auth_url(client_id, redirect_uri, nonce), "redirect_uri": redirect_uri}


@router.get("/publish/youtube/oauth/callback")
def youtube_oauth_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
    svc=Depends(services),
):
    def _redir(params: dict[str, str]) -> RedirectResponse:
        return RedirectResponse(url=f"/#/settings?tab=publish&{urllib.parse.urlencode(params)}", status_code=302)

    if error:
        return _redir({"youtube_error": f"Otorisasi Google dibatalkan ({error})"})
    if not code or not state:
        return _redir({"youtube_error": "Parameter OAuth tidak lengkap"})

    state_key = f"yt_oauth_state:{state}"
    raw_state = svc.db.get_setting(state_key, "")
    svc.db.execute("DELETE FROM settings WHERE key = ?", (state_key,))
    if not raw_state:
        return _redir({"youtube_error": "Sesi OAuth sudah kedaluwarsa, silakan coba hubungkan lagi"})
    try:
        st = json.loads(raw_state)
        user_id = int(st["user_id"])
        redirect_uri = str(st["redirect_uri"])
        expires_at = int(st["expires_at"])
    except (ValueError, KeyError, TypeError):
        return _redir({"youtube_error": "State OAuth tidak valid"})
    if expires_at < int(time.time()):
        return _redir({"youtube_error": "Sesi OAuth kedaluwarsa, silakan coba lagi"})

    client_id, client_secret, _ = pub_service.get_youtube_oauth_config(svc.db, svc.box)
    if not client_id or not client_secret:
        return _redir({"youtube_error": "Konfigurasi OAuth belum tersimpan"})

    try:
        tokens = svc.youtube_client.exchange_code(client_id, client_secret, redirect_uri, code)
        channel = svc.youtube_client.fetch_my_channel(tokens["access_token"])
        playlists = []
        try:
            playlists = svc.youtube_client.fetch_my_playlists(tokens["access_token"])
        except YouTubeError:
            pass
        meta = {**(channel.get("meta") or {}), "playlists": playlists, "synced_at": int(time.time())}
        svc.repo.upsert_social_account(
            user_id,
            "youtube",
            channel["external_id"],
            name=channel["name"],
            handle=channel["handle"],
            avatar_url=channel["avatar_url"],
            creds_enc=svc.box.encrypt(json.dumps(tokens)),
            meta=meta,
            status="connected",
            last_error="",
        )
    except YouTubeError as exc:
        return _redir({"youtube_error": exc.message[:220]})
    return _redir({"youtube": "connected", "channel": channel["name"][:80]})


@router.post("/publish/youtube/accounts/manual")
def connect_youtube_manual(body: ManualYouTubeConnectBody, user: dict = Depends(current_user), svc=Depends(services)):
    client_id, client_secret, _ = pub_service.get_youtube_oauth_config(svc.db, svc.box)
    if not client_id or not client_secret:
        raise HTTPException(400, "Isi Client ID & Client Secret Google OAuth dulu sebelum menghubungkan token manual")
    try:
        tokens = svc.youtube_client.refresh_access_token(client_id, client_secret, body.refresh_token.strip())
        channel = svc.youtube_client.fetch_my_channel(tokens["access_token"])
        playlists = []
        try:
            playlists = svc.youtube_client.fetch_my_playlists(tokens["access_token"])
        except YouTubeError:
            pass
    except YouTubeError as exc:
        raise HTTPException(400, exc.message) from exc
    meta = {**(channel.get("meta") or {}), "playlists": playlists, "synced_at": int(time.time())}
    return svc.repo.upsert_social_account(
        user["id"],
        "youtube",
        channel["external_id"],
        name=channel["name"],
        handle=channel["handle"],
        avatar_url=channel["avatar_url"],
        creds_enc=svc.box.encrypt(json.dumps(tokens)),
        meta=meta,
        status="connected",
        last_error="",
    )


@router.get("/publish/accounts")
def list_social_accounts(platform: str | None = None, user: dict = Depends(current_user), svc=Depends(services)):
    return svc.repo.social_accounts(user["id"], platform=platform)


@router.post("/publish/accounts/{account_id}/sync")
def sync_social_account(account_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    if not svc.repo.social_account(user["id"], account_id):
        raise HTTPException(404, "akun tidak ditemukan")
    try:
        return pub_service.sync_account(svc.repo, svc.box, svc.youtube_client, user["id"], account_id)
    except YouTubeError as exc:
        raise HTTPException(400, exc.message) from exc


@router.post("/publish/accounts/{account_id}/default")
def set_default_account(account_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    acc = svc.repo.set_default_social_account(user["id"], account_id)
    if not acc:
        raise HTTPException(404, "akun tidak ditemukan")
    return acc


@router.delete("/publish/accounts/{account_id}")
def delete_social_account(account_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    acc = svc.repo.social_account(user["id"], account_id, include_creds=True)
    if not acc:
        raise HTTPException(404, "akun tidak ditemukan")
    try:
        creds = json.loads(svc.box.decrypt(acc["creds_enc"]))
        svc.youtube_client.revoke_token(str(creds.get("refresh_token") or creds.get("access_token") or ""))
    except Exception:
        pass
    svc.repo.delete_social_account(user["id"], account_id)
    return {"ok": True}


# ── Project YouTube Studio Drafts, Thumbnails, AI SEO, Publish & Sync ──
@router.get("/projects/{project_id}/publish")
def get_project_publish(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    project = _project_or_404(svc, user, project_id)
    posts = svc.repo.social_posts_for_project(user["id"], project_id)
    # Auto-sync any post still marked "processing" when last sync is >10s old.
    now_ts = int(time.time())
    synced_any = False
    for post in posts:
        if post.get("status") == "processing" and post.get("external_id") and (now_ts - int(post.get("last_synced_at") or 0)) >= 10:
            try:
                pub_service.sync_post_status(svc.repo, svc.box, svc.youtube_client, user["id"], post["id"])
                synced_any = True
            except YouTubeError:
                pass
    if synced_any:
        posts = svc.repo.social_posts_for_project(user["id"], project_id)
    accounts = svc.repo.social_accounts(user["id"], platform="youtube")
    defaults = pub_service.get_user_youtube_defaults(svc.db, user["id"])
    preset = presets.resolve(project["preset"], svc.settings.render_width)
    root = Path(svc.settings.projects_dir) / str(project_id)
    final_path = root / "final.mp4"
    has_final = final_path.is_file()
    final_resolution = ""
    if has_final:
        try:
            fw, fh = media.image_size(final_path)
            final_resolution = f"{fw}x{fh}"
        except media.MediaError:
            final_resolution = ""
    opts = project.get("options") or {}
    is_short = preset["height"] > preset["width"] and int(project.get("target_seconds") or 0) <= 180
    return {
        "posts": posts,
        "accounts": accounts,
        "defaults": defaults,
        "categories": list(pub_service.YOUTUBE_CATEGORIES),
        "has_final": has_final,
        "final_resolution": final_resolution,
        "export_resolution": int(opts.get("export_resolution") or 0),
        "enhance_video": bool(opts.get("enhance_video", False)),
        "has_srt": (root / "final.srt").is_file(),
        "is_short_recommended": is_short,
        "auto_post_youtube": bool(opts.get("auto_post_youtube", False)),
    }


@router.post("/projects/{project_id}/publish/draft")
def save_project_post_draft(
    project_id: int,
    body: SavePostBody,
    user: dict = Depends(current_user),
    svc=Depends(services),
):
    project = _project_or_404(svc, user, project_id)
    if body.account_id is not None and not svc.repo.social_account(user["id"], body.account_id):
        raise HTTPException(400, "channel YouTube tidak ditemukan")
    try:
        payload = normalize_post_payload(
            body.payload,
            fallback_title=project.get("title") or f"Video #{project_id}",
            default_lang=project.get("language") or "id-ID",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if body.post_id:
        existing = svc.repo.social_post(user["id"], body.post_id)
        if not existing or existing["project_id"] != project_id:
            raise HTTPException(404, "draft post tidak ditemukan")
        return svc.repo.update_social_post(
            user["id"],
            body.post_id,
            account_id=body.account_id if body.account_id is not None else existing.get("account_id"),
            payload=payload,
        )
    account_id = body.account_id
    if account_id is None:
        default_acc = svc.repo.default_social_account(user["id"], body.platform)
        account_id = default_acc["id"] if default_acc else None
    return svc.repo.create_social_post(
        user["id"],
        project_id,
        account_id=account_id,
        platform=body.platform,
        status="draft",
        payload=payload,
    )


@router.post("/projects/{project_id}/publish/ai-metadata")
def ai_generate_publish_metadata(project_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    project = _project_or_404(svc, user, project_id)
    profile = svc.repo.profile(user["id"], project["profile_id"]) if project.get("profile_id") else None
    if not profile or not profile.get("chat_model"):
        raise HTTPException(400, "Project belum memilih profil provider / model chat")
    client = svc.client_factory(profile["base_url"], svc.box.decrypt(profile["api_key_enc"]))
    scenes = svc.repo.scenes(project_id)
    preset = presets.resolve(project["preset"], svc.settings.render_width)
    is_short = preset["height"] > preset["width"] and int(project.get("target_seconds") or 0) <= 180
    try:
        return generate_ai_metadata(
            client,
            profile["chat_model"],
            title=project.get("title") or "",
            prompt=project.get("prompt") or "",
            scenes=scenes,
            lyrics=(project.get("options") or {}).get("lyrics") or "",
            language=project.get("language") or "id-ID",
            is_short=is_short,
        )
    except Exception as exc:
        msg = getattr(exc, "message", None) or str(exc) or "gagal membuat metadata AI"
        raise HTTPException(502, msg[:300]) from exc


@router.post("/projects/{project_id}/publish/thumbnail")
async def upload_project_thumbnail(
    project_id: int,
    file: UploadFile = File(...),
    user: dict = Depends(current_user),
    svc=Depends(services),
):
    _project_or_404(svc, user, project_id)
    raw = await file.read()
    out = Path(svc.settings.projects_dir) / str(project_id) / "publish" / f"thumb_custom_{int(time.time())}.jpg"
    try:
        saved = pub_service.save_custom_thumbnail(raw, out)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"thumbnail_file": f"publish/{saved.name}", "size": saved.stat().st_size}


@router.post("/projects/{project_id}/publish/thumbnail-frame")
def extract_project_thumbnail(
    project_id: int,
    body: ThumbnailExtractBody,
    user: dict = Depends(current_user),
    svc=Depends(services),
):
    _project_or_404(svc, user, project_id)
    root = Path(svc.settings.projects_dir) / str(project_id)
    video_path = root / "final.mp4"
    if not video_path.is_file():
        raise HTTPException(400, "Video final (final.mp4) belum ada")
    out = root / "publish" / f"thumb_frame_{int(round(body.seconds * 10))}.jpg"
    try:
        saved = pub_service.extract_video_thumbnail(video_path, body.seconds, out)
    except YouTubeError as exc:
        raise HTTPException(400, exc.message) from exc
    return {"thumbnail_file": f"publish/{saved.name}", "seconds": body.seconds, "size": saved.stat().st_size}


@router.get("/projects/{project_id}/publish/thumb/{name}")
def get_project_thumbnail_file(project_id: int, name: str, user: dict = Depends(current_user), svc=Depends(services)):
    _project_or_404(svc, user, project_id)
    safe = Path(name).name
    if safe != name or not safe.endswith((".jpg", ".jpeg", ".png")):
        raise HTTPException(400, "nama file tidak valid")
    path = Path(svc.settings.projects_dir) / str(project_id) / "publish" / safe
    if not path.is_file():
        raise HTTPException(404, "thumbnail tidak ditemukan")
    return FileResponse(path, media_type="image/png" if safe.endswith(".png") else "image/jpeg")


@router.post("/projects/{project_id}/publish/youtube")
def trigger_youtube_publish(
    project_id: int,
    body: PublishTriggerBody,
    user: dict = Depends(current_user),
    svc=Depends(services),
):
    project = _project_or_404(svc, user, project_id)
    root = Path(svc.settings.projects_dir) / str(project_id)
    if not (root / "final.mp4").is_file():
        raise HTTPException(400, "Video final (final.mp4) belum selesai dirender")
    if svc.repo.active_job(project_id):
        raise HTTPException(409, "Masih ada job yang sedang berjalan pada project ini")

    post: dict | None = None
    if body.post_id:
        post = svc.repo.social_post(user["id"], body.post_id)
        if not post or post["project_id"] != project_id:
            raise HTTPException(404, "draft post tidak ditemukan")

    account_id = body.account_id or (post.get("account_id") if post else None)
    if account_id is None:
        default_acc = svc.repo.default_social_account(user["id"], "youtube")
        if not default_acc:
            raise HTTPException(400, "Belum ada channel YouTube terhubung. Hubungkan di Pengaturan → Auto Post.")
        account_id = default_acc["id"]
    elif not svc.repo.social_account(user["id"], account_id):
        raise HTTPException(400, "Channel YouTube tidak ditemukan")

    raw_payload = body.payload if body.payload is not None else (post.get("payload") if post else {})
    try:
        payload = normalize_post_payload(
            raw_payload,
            fallback_title=project.get("title") or f"Video #{project_id}",
            default_lang=project.get("language") or "id-ID",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    if post is None or post.get("external_id"):
        # If previous post already uploaded, create a new post entry for a fresh upload.
        post = svc.repo.create_social_post(
            user["id"],
            project_id,
            account_id=account_id,
            platform="youtube",
            status="uploading",
            payload=payload,
        )
    else:
        post = svc.repo.update_social_post(
            user["id"],
            post["id"],
            account_id=account_id,
            status="uploading",
            payload=payload,
            error="",
        )

    job_id = svc.repo.create_job(user["id"], project_id, "publish", {"post_id": post["id"], "platform": "youtube"})
    svc.worker.notify()
    return {"job_id": job_id, "post": post}


@router.post("/publish/posts/{post_id}/sync")
def sync_social_post(post_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    if not svc.repo.social_post(user["id"], post_id):
        raise HTTPException(404, "post tidak ditemukan")
    try:
        return pub_service.sync_post_status(svc.repo, svc.box, svc.youtube_client, user["id"], post_id)
    except YouTubeError as exc:
        raise HTTPException(400, exc.message) from exc


@router.patch("/publish/posts/{post_id}/remote")
def update_social_post_remote(
    post_id: int,
    body: RemoteUpdateBody,
    user: dict = Depends(current_user),
    svc=Depends(services),
):
    if not svc.repo.social_post(user["id"], post_id):
        raise HTTPException(404, "post tidak ditemukan")
    try:
        return pub_service.update_remote_post(
            svc.repo,
            svc.box,
            svc.youtube_client,
            svc.settings.projects_dir,
            user["id"],
            post_id,
            body.payload,
            reupload_thumbnail=body.reupload_thumbnail,
        )
    except (YouTubeError, ValueError) as exc:
        msg = getattr(exc, "message", None) or str(exc)
        raise HTTPException(400, msg) from exc


@router.delete("/publish/posts/{post_id}")
def delete_social_post(post_id: int, user: dict = Depends(current_user), svc=Depends(services)):
    if not svc.repo.delete_social_post(user["id"], post_id):
        raise HTTPException(404, "post tidak ditemukan")
    return {"ok": True}
