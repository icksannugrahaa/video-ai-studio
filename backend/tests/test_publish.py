"""End-to-end tests for YouTube Studio auto-post, OAuth storage, drafts, upload, sync, and remote updates."""

from __future__ import annotations

import io
import json
import time
import urllib.parse
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.publishing.youtube import YouTubeClient, YouTubeError


class FakeYouTubeClient(YouTubeClient):
    """In-memory mock for Google OAuth 2.0 + YouTube Data API v3."""

    def __init__(self):
        super().__init__()
        self.calls: list[tuple] = []
        self.videos: dict[str, dict] = {}
        self.next_video_seq = 1
        self.channel = {
            "external_id": "UC_SANDROID_TEST_01",
            "name": "Sandroid Kids Studio",
            "handle": "@sandroidkids",
            "avatar_url": "https://yt3.ggpht.com/test-avatar.jpg",
            "meta": {"subscribers": 12400, "video_count": 48, "view_count": 320000},
        }
        self.playlists = [
            {"id": "PL_COUNTING_01", "title": "Belajar Berhitung", "item_count": 12, "privacy": "public"},
        ]

    def exchange_code(self, client_id, client_secret, redirect_uri, code):
        self.calls.append(("exchange_code", client_id, redirect_uri, code))
        return {
            "access_token": "ya29.fake_access_token_secret",
            "refresh_token": "1//fake_refresh_token_secret",
            "expires_at": int(time.time()) + 3600,
            "scope": "youtube.upload youtube youtube.force-ssl",
        }

    def refresh_access_token(self, client_id, client_secret, refresh_token):
        self.calls.append(("refresh_access_token", client_id, refresh_token))
        if refresh_token == "1//revoked_token":
            raise YouTubeError("Sesi OAuth YouTube kedaluwarsa", status=401, reason="invalid_grant", auth_expired=True)
        return {
            "access_token": "ya29.refreshed_access_token",
            "refresh_token": refresh_token,
            "expires_at": int(time.time()) + 3600,
            "scope": "youtube.upload youtube youtube.force-ssl",
        }

    def revoke_token(self, token):
        self.calls.append(("revoke_token", bool(token)))

    def fetch_my_channel(self, access_token):
        self.calls.append(("fetch_my_channel", access_token))
        return self.channel

    def fetch_my_playlists(self, access_token):
        self.calls.append(("fetch_my_playlists", access_token))
        return list(self.playlists)

    def upload_video_resumable(self, access_token, video_path, payload, *, on_progress=None, is_canceled=None):
        self.calls.append(("upload_video", video_path.name, payload["title"], payload["privacy_status"]))
        if on_progress:
            on_progress(0.5)
            on_progress(1.0)
        vid = f"ytVid{self.next_video_seq:03d}"
        self.next_video_seq += 1
        api_privacy = "private" if payload["privacy_status"] in ("draft", "scheduled", "private") else payload["privacy_status"]
        resource = {
            "id": vid,
            "snippet": {
                "title": payload["title"],
                "description": payload["description"],
                "channelId": self.channel["external_id"],
                "channelTitle": self.channel["name"],
                "publishedAt": "2026-12-10T00:00:00Z",
            },
            "status": {
                "uploadStatus": "processed",
                "privacyStatus": api_privacy,
                "publishAt": payload.get("publish_at") or "",
                "selfDeclaredMadeForKids": bool(payload.get("made_for_kids")),
            },
            "processingDetails": {"processingStatus": "succeeded"},
            "statistics": {"viewCount": "0", "likeCount": "0", "commentCount": "0"},
        }
        self.videos[vid] = resource
        return resource

    def upload_thumbnail(self, access_token, video_id, image_path):
        self.calls.append(("upload_thumbnail", video_id, image_path.name))
        return {"items": [{"default": {"url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"}}]}

    def upload_caption_srt(self, access_token, video_id, srt_path, *, language="id", name="Subtitles"):
        self.calls.append(("upload_caption", video_id, language, srt_path.name))
        return {"id": f"cap_{video_id}"}

    def add_to_playlist(self, access_token, playlist_id, video_id):
        self.calls.append(("add_to_playlist", playlist_id, video_id))
        return {"id": f"pli_{video_id}"}

    def update_video_metadata(self, access_token, video_id, payload):
        self.calls.append(("update_video", video_id, payload["title"], payload["privacy_status"]))
        res = self.videos[video_id]
        res["snippet"]["title"] = payload["title"]
        res["snippet"]["description"] = payload["description"]
        api_privacy = "private" if payload["privacy_status"] in ("draft", "scheduled", "private") else payload["privacy_status"]
        res["status"]["privacyStatus"] = api_privacy
        res["status"]["publishAt"] = payload.get("publish_at") or ""
        return res

    def fetch_video_status(self, access_token, video_id):
        self.calls.append(("fetch_video_status", video_id))
        return self.videos[video_id]


@pytest.fixture()
def yt_env(settings, fake_client):
    fake_yt = FakeYouTubeClient()
    app = create_app(settings, client_factory=fake_client, youtube_client=fake_yt, start_worker=False)
    client = TestClient(app, headers={"X-Requested-With": "sav"})
    r = client.post("/api/auth/login", json={"username": settings.admin_username, "password": settings.admin_password})
    assert r.status_code == 200
    return app, client, fake_yt, fake_client


def _create_project_with_final(app, client):
    prof = client.post("/api/profiles", json={
        "name": "main", "base_url": "https://router.local", "api_key": "sk-test-1234",
        "chat_model": "gpt-4o-mini", "video_model": "veo", "tts_model": "tts",
    }).json()
    proj = client.post("/api/projects", json={
        "title": "Belajar Berhitung 1 sampai 10",
        "prompt": "Video edukasi anak berhitung bola merah 1 sampai 10",
        "profile_id": prof["id"],
        "preset": "youtube",
        "target_seconds": 60,
        "language": "id-ID",
    }).json()
    root = Path(app.state.services.settings.projects_dir) / str(proj["id"])
    root.mkdir(parents=True, exist_ok=True)
    (root / "final.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 1024)
    (root / "final.srt").write_text("1\n00:00:00,000 --> 00:00:03,000\nSatu dua tiga!\n", encoding="utf-8")
    return proj


def _configure_oauth(client):
    raw_json = json.dumps({
        "web": {
            "client_id": "123456-test.apps.googleusercontent.com",
            "client_secret": "GOCSPX-super-secret-value-9999",
            "redirect_uris": ["http://testserver/api/publish/youtube/oauth/callback"],
        }
    })
    r = client.put("/api/publish/youtube/config", json={"client_secret_json": raw_json})
    assert r.status_code == 200
    data = r.json()
    assert data["configured"] is True
    assert data["client_id"] == "123456-test.apps.googleusercontent.com"
    assert data["has_client_secret"] is True
    assert "super-secret-value" not in json.dumps(data)
    return data


def test_youtube_oauth_config_flow_and_channel_management(yt_env):
    app, client, fake_yt, _ = yt_env
    # Initially unconfigured
    cfg0 = client.get("/api/publish/youtube/config").json()
    assert cfg0["configured"] is False

    # Import client_secret.json and verify secret is stored encrypted, never returned plaintext
    _configure_oauth(client)

    # Start OAuth consent URL
    started = client.post("/api/publish/youtube/oauth/start").json()
    assert "accounts.google.com/o/oauth2/v2/auth" in started["auth_url"]
    parsed = urllib.parse.urlparse(started["auth_url"])
    qs = urllib.parse.parse_qs(parsed.query)
    state = qs["state"][0]
    assert qs["access_type"] == ["offline"]

    # Complete OAuth callback
    cb = client.get(
        f"/api/publish/youtube/oauth/callback?code=auth_code_xyz&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert "youtube=connected" in cb.headers["location"]

    # List accounts — tokens must NEVER leak
    accs = client.get("/api/publish/accounts?platform=youtube").json()
    assert len(accs) == 1
    assert accs[0]["name"] == "Sandroid Kids Studio"
    assert accs[0]["is_default"] is True
    assert accs[0]["meta"]["playlists"][0]["id"] == "PL_COUNTING_01"
    assert "fake_access_token" not in json.dumps(accs)
    assert "fake_refresh_token" not in json.dumps(accs)

    # Sync channel & playlists
    synced = client.post(f"/api/publish/accounts/{accs[0]['id']}/sync").json()
    assert synced["status"] == "connected"
    assert synced["meta"]["subscribers"] == 12400

    # Save & read user upload defaults
    defs = client.put("/api/publish/youtube/defaults", json={
        "privacy_status": "unlisted",
        "made_for_kids": True,
        "auto_post_on_render": True,
    }).json()
    assert defs["privacy_status"] == "unlisted"
    assert defs["made_for_kids"] is True
    assert defs["auto_post_on_render"] is True

    # Disconnect revokes token
    del_res = client.delete(f"/api/publish/accounts/{accs[0]['id']}")
    assert del_res.status_code == 200
    assert client.get("/api/publish/accounts").json() == []
    assert any(c[0] == "revoke_token" for c in fake_yt.calls)

    # Importing a Desktop ("installed") JSON with bare "http://localhost" must NOT override callback URI
    desktop_json = json.dumps({
        "installed": {
            "client_id": "999-desktop.apps.googleusercontent.com",
            "client_secret": "GOCSPX-desktop-secret",
            "redirect_uris": ["http://localhost"],
        }
    })
    res_desk = client.put("/api/publish/youtube/config", json={"client_secret_json": desktop_json, "redirect_uri": ""}).json()
    assert res_desk["redirect_uri"] == ""
    assert res_desk["effective_redirect_uri"].endswith("/api/publish/youtube/oauth/callback")

    # Reset OAuth clears Client ID, Secret, and Redirect URI cleanly
    cleared = client.delete("/api/publish/youtube/config").json()
    assert cleared["configured"] is False
    assert cleared["client_id"] == ""
    assert cleared["has_client_secret"] is False
    assert cleared["redirect_uri"] == ""


def test_youtube_studio_draft_ai_metadata_upload_sync_and_remote_update(yt_env, monkeypatch):
    app, client, fake_yt, fake_ai = yt_env
    _configure_oauth(client)

    # Connect via manual refresh token
    acc = client.post("/api/publish/youtube/accounts/manual", json={
        "refresh_token": "1//manual_refresh_token_abc",
    }).json()
    assert acc["external_id"] == "UC_SANDROID_TEST_01"

    proj = _create_project_with_final(app, client)

    # AI SEO metadata generation
    monkeypatch.setattr(
        fake_ai,
        "chat",
        lambda self, model, messages, **kw: json.dumps({
            "title": "Lagu Berhitung 1-10 Bola Merah | Edukasi Anak",
            "description": "Ayo belajar berhitung 1 sampai 10 bersama Bu Sari!\n#edukasianak #berhitung",
            "tags": ["berhitung", "edukasi anak", "bola merah"],
            "category_id": "27",
            "made_for_kids": True,
        }),
    )
    ai_meta = client.post(f"/api/projects/{proj['id']}/publish/ai-metadata").json()
    assert "Bola Merah" in ai_meta["title"]
    assert ai_meta["made_for_kids"] is True
    assert ai_meta["category_id"] == "27"

    # Upload custom thumbnail (minimal valid PNG header)
    png_1x1 = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
        b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    up_thumb = client.post(
        f"/api/projects/{proj['id']}/publish/thumbnail",
        files={"file": ("thumb.png", io.BytesIO(png_1x1), "image/png")},
    )
    assert up_thumb.status_code == 200
    thumb_file = up_thumb.json()["thumbnail_file"]

    # Scheduled mode without publish_at must fail validation cleanly
    bad_sched = client.post(f"/api/projects/{proj['id']}/publish/draft", json={
        "account_id": acc["id"],
        "payload": {**ai_meta, "privacy_status": "scheduled", "publish_at": ""},
    })
    assert bad_sched.status_code == 400

    # Save valid draft (Scheduled)
    draft = client.post(f"/api/projects/{proj['id']}/publish/draft", json={
        "account_id": acc["id"],
        "payload": {
            **ai_meta,
            "privacy_status": "scheduled",
            "publish_at": "2026-12-20T10:00:00Z",
            "playlist_id": "PL_COUNTING_01",
            "playlist_title": "Belajar Berhitung",
            "thumbnail_mode": "custom",
            "thumbnail_file": thumb_file,
            "upload_captions": True,
        },
    }).json()
    assert draft["status"] == "draft"
    assert draft["payload"]["playlist_id"] == "PL_COUNTING_01"

    # Trigger publish job and execute via worker
    trig = client.post(f"/api/projects/{proj['id']}/publish/youtube", json={"post_id": draft["id"]}).json()
    job_id = trig["job_id"]
    svc = app.state.services
    svc.worker.run_one(svc.repo.job(job_id))
    job = svc.repo.job(job_id)
    assert job["status"] == "succeeded", job["message"]
    assert job["result"]["external_id"] == "ytVid001"
    assert job["result"]["status"] == "scheduled"

    # Verify video, thumbnail, caption (.srt), and playlist were all uploaded!
    call_names = [c[0] for c in fake_yt.calls]
    assert "upload_video" in call_names
    assert "upload_thumbnail" in call_names
    assert "upload_caption" in call_names
    assert "add_to_playlist" in call_names

    # Project list now exposes YouTube publish summary badge
    plist = client.get("/api/projects").json()
    pitem = next(p for p in plist if p["id"] == proj["id"])
    assert pitem["publish_summary"]["status"] == "scheduled"
    assert pitem["publish_summary"]["external_id"] == "ytVid001"

    # Update remote video from Scheduled -> Public directly (YouTube Studio control)
    updated = client.patch(f"/api/publish/posts/{draft['id']}/remote", json={
        "payload": {"title": "Lagu Berhitung 1-10 (LIVE)", "privacy_status": "public", "publish_at": ""},
    }).json()
    assert updated["status"] == "published"
    assert updated["payload"]["title"] == "Lagu Berhitung 1-10 (LIVE)"
    assert updated["studio_url"] == "https://studio.youtube.com/video/ytVid001/edit"

    # Simulate live views/likes coming from YouTube Studio sync
    fake_yt.videos["ytVid001"]["statistics"] = {"viewCount": "1520", "likeCount": "94", "commentCount": "12"}
    synced = client.post(f"/api/publish/posts/{draft['id']}/sync").json()
    assert synced["remote"]["viewCount"] == 1520
    assert synced["remote"]["likeCount"] == 94
    assert synced["remote"]["commentCount"] == 12


def test_auto_post_after_render_queues_publish_job(yt_env):
    app, client, fake_yt, _ = yt_env
    _configure_oauth(client)
    acc = client.post("/api/publish/youtube/accounts/manual", json={
        "refresh_token": "1//auto_post_refresh_token",
    }).json()
    proj = _create_project_with_final(app, client)
    client.patch(f"/api/projects/{proj['id']}", json={"options": {"auto_post_youtube": True}})

    svc = app.state.services
    refreshed = svc.repo.project(1, proj["id"])
    svc.engine._maybe_queue_auto_post({"user_id": 1, "project_id": proj["id"]}, refreshed)

    queued = svc.repo.queued_jobs()
    pub_jobs = [j for j in queued if j["kind"] == "publish" and j["project_id"] == proj["id"]]
    assert len(pub_jobs) == 1
    svc.worker.run_one(pub_jobs[0])
    done_job = svc.repo.job(pub_jobs[0]["id"])
    assert done_job["status"] == "succeeded"
    assert done_job["result"]["external_id"] == "ytVid001"
    assert any(c[0] == "upload_video" for c in fake_yt.calls)
