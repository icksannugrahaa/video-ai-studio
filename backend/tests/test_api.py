"""HTTP API: auth, CSRF header, tokens, admin, isolation between users."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import login


def _profile(client, **extra):
    body = {"name": "router", "base_url": "https://ai.example.com/v1/", "api_key": "sk-secret-key-123",
            "chat_model": "kimi", "video_model": "seedance-2.5", "tts_model": "edge-tts", "clip_seconds": 5, **extra}
    resp = client.post("/api/profiles", json=body)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_login_me_and_bad_password(client):
    assert client.get("/api/auth/me").status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "nope"}).status_code == 401
    user = login(client)
    assert user["role"] == "admin"
    assert client.get("/api/auth/me").json()["username"] == "admin"


def test_cookie_writes_require_csrf_header(client):
    login(client)
    del client.headers["X-Requested-With"]
    assert client.post("/api/projects", json={"prompt": "x"}).status_code == 403
    client.headers["X-Requested-With"] = "sav"
    assert client.post("/api/projects", json={"prompt": "x"}).status_code == 200


def test_api_token_auth_and_revoke(app, client):
    login(client)
    created = client.post("/api/auth/tokens", json={"name": "bot"}).json()
    token = created["token"]
    api = TestClient(app)
    api.headers["Authorization"] = f"Bearer {token}"
    assert api.post("/api/projects", json={"prompt": "via token"}).status_code == 200  # no CSRF header needed
    assert all("token" not in t for t in client.get("/api/auth/tokens").json())
    client.delete(f"/api/auth/tokens/{created['id']}")
    assert api.get("/api/projects").status_code == 401


def test_profile_key_encrypted_and_masked(app, client):
    login(client)
    profile = _profile(client)
    assert profile["base_url"] == "https://ai.example.com/v1"
    assert profile["api_key_masked"] == "sk-s…-123" and "api_key_enc" not in profile
    row = app.state.services.db.one("SELECT api_key_enc FROM profiles WHERE id = ?", (profile["id"],))
    assert "sk-secret" not in row["api_key_enc"]
    models = client.get(f"/api/profiles/{profile['id']}/models").json()
    assert models["by_kind"]["video"] == ["seedance-2.5"]
    assert client.post("/api/profiles", json={"name": "x", "base_url": "ftp://x.example", "api_key": "k"}).status_code == 422


def test_registration_admin_users_and_isolation(app, client):
    login(client)
    assert client.post("/api/auth/register", json={"username": "budi", "password": "password-1"}).status_code == 403
    assert client.put("/api/settings", json={"registration_open": True}).json()["registration_open"] is True
    other = TestClient(app)
    assert other.post("/api/auth/register", json={"username": "budi", "password": "password-1"}).status_code == 200
    other.headers["X-Requested-With"] = "sav"
    assert other.get("/api/users").status_code == 403

    project = client.post("/api/projects", json={"prompt": "milik admin"}).json()
    profile = _profile(client)
    assert other.get(f"/api/projects/{project['id']}").status_code == 404
    assert other.patch(f"/api/projects/{project['id']}", json={"title": "x"}).status_code == 404
    assert other.post("/api/projects", json={"prompt": "x", "profile_id": profile["id"]}).status_code == 400
    assert other.get("/api/projects").json() == []

    budi = next(u for u in client.get("/api/users").json() if u["username"] == "budi")
    client.patch(f"/api/users/{budi['id']}", json={"active": False})
    assert other.get("/api/projects").status_code == 401
    me = client.get("/api/auth/me").json()
    assert client.patch(f"/api/users/{me['id']}", json={"active": False}).status_code == 400


def test_project_flow_validation(client):
    login(client)
    assert client.post("/api/projects", json={"preset": "myspace"}).status_code == 400
    project = client.post("/api/projects", json={"prompt": ""}).json()
    assert client.post(f"/api/projects/{project['id']}/plan").status_code == 400  # empty prompt
    client.patch(f"/api/projects/{project['id']}", json={"prompt": "Kucing astronot"})
    assert client.post(f"/api/projects/{project['id']}/plan").status_code == 400  # no profile
    profile = _profile(client)
    client.patch(f"/api/projects/{project['id']}", json={"profile_id": profile["id"]})
    job = client.post(f"/api/projects/{project['id']}/plan").json()
    assert job["kind"] == "plan" and job["status"] == "queued"
    assert client.post(f"/api/projects/{project['id']}/plan").status_code == 409  # one job at a time
    assert client.get("/api/projects/9999/files/final.mp4").status_code == 404
    assert client.get(f"/api/projects/{project['id']}/files/../app.db").status_code == 404


def test_presets_and_music_upload(client):
    login(client)
    assert {p["id"] for p in client.get("/api/presets").json()} >= {"tiktok", "youtube"}
    project = client.post("/api/projects", json={"prompt": "x"}).json()
    bad = client.post(f"/api/projects/{project['id']}/music", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert bad.status_code == 400
    ok = client.post(f"/api/projects/{project['id']}/music", files={"file": ("song.mp3", b"ID3data", "audio/mpeg")})
    assert ok.json()["options"]["music_file"] == "music.mp3"


def test_models_grouped_by_field_and_draft_probe(client, fake_client):
    login(client)
    profile = _profile(client)
    by_field = client.get(f"/api/profiles/{profile['id']}/models").json()["by_field"]
    assert by_field == {"chat": ["kimi"], "video": ["seedance-2.5"], "tts": ["edge-tts"], "image": [],
                        "music": ["lyria-3.5"], "stt": []}
    draft = client.post("/api/profiles/models", json={"base_url": "https://ai.example.com", "api_key": "sk-new"})
    assert draft.status_code == 200 and draft.json()["by_field"]["video"] == ["seedance-2.5"]
    reuse = client.post("/api/profiles/models", json={"base_url": "https://ai.example.com", "profile_id": profile["id"]})
    assert reuse.status_code == 200
    assert client.post("/api/profiles/models", json={"base_url": "https://ai.example.com"}).status_code == 400


def test_project_list_summary_and_music_file(client):
    login(client)
    project = client.post("/api/projects", json={"prompt": "x"}).json()
    listed = client.get("/api/projects").json()[0]
    assert listed["scene_count"] == 0 and listed["clips_ready"] == 0 and listed["files"] == []
    assert listed["thumb_clip"] is None and listed["active_job"] is None
    client.post(f"/api/projects/{project['id']}/music", files={"file": ("song.mp3", b"ID3data", "audio/mpeg")})
    music = client.get(f"/api/projects/{project['id']}/files/music.mp3")
    assert music.status_code == 200 and music.headers["content-type"] == "audio/mpeg"
    assert client.get(f"/api/projects/{project['id']}/files/music.exe").status_code == 404


def test_storyboard_reports_prompt_budget_and_refuses_a_prompt_too_long_for_the_model(client):
    login(client)
    profile = _profile(client, video_model="dreamina/seedance-2.0-mini")
    bible = {"bible_style": "s" * 600, "bible_character": "c" * 1200, "bible_world": "w" * 1200, "continuity": True}
    project = client.post("/api/projects", json={"prompt": "apel", "profile_id": profile["id"], "options": bible}).json()
    ok = client.put(f"/api/projects/{project['id']}/scenes", json={"scenes": [
        {"visual_prompt": "She waves", "duration": 5}, {"visual_prompt": "She adds an apple", "duration": 5, "continues": True}]})
    assert ok.status_code == 200, ok.text
    detail = ok.json()
    assert detail["prompt_limit"] == 4000
    second = detail["scenes"][1]
    assert second["prompt_overhead"] > second["prompt_min_overhead"] > 3000
    too_long = client.put(f"/api/projects/{project['id']}/scenes", json={"scenes": [
        {"visual_prompt": "She waves", "duration": 5},
        {"visual_prompt": "x " * 600, "duration": 5, "continues": True}]})
    assert too_long.status_code == 400 and "Scene 2" in too_long.json()["error"]


def test_every_take_of_a_clip_can_be_played(app, client):
    # seen live (project 19): the third take, saved as "_retake2", came back 404 and showed a black player
    from app.api.projects import _FILE_RE
    for name in ("clips/scene_2_v2.mp4", "clips/scene_2_v2_retake.mp4", "clips/scene_2_v2_retake2.mp4"):
        assert _FILE_RE.match(name), name
    for name in ("clips/../app.db", "clips/scene_2_v2_retake2.mp4.bak", "keyframes/scene_0_v1_start.png", "../x"):
        assert not _FILE_RE.match(name), name


def test_review_project_prompt_flags_pitfalls_and_accepts_clean_prompts(client, fake_client, monkeypatch):
    import json
    login(client)
    # Without a profile, review-prompt returns 400 clearly
    assert client.post("/api/projects/review-prompt", json={"prompt": "hitung bola pakai jari"}).status_code == 400

    profile = _profile(client)
    replies = [
        json.dumps({
            "ok": False,
            "summary": "Ada 2 bagian yang rawan glitch di model video AI.",
            "issues": [
                {"title": "Menghitung dengan jari", "detail": "Model video sering salah jumlah jari."},
                {"title": "Kondisi jika salah", "detail": "Aksi bersyarat sulit dieksekusi di klip pendek."},
            ],
            "improved_prompt": "Ibu guru mengajar berhitung 1 sampai 5 dengan bola merah seragam di meja kelas.",
        }),
        json.dumps({
            "ok": True,
            "summary": "Prompt sudah jelas dan siap dirender.",
            "issues": [],
            "improved_prompt": "Ibu guru mengajar berhitung 1 sampai 5 dengan bola merah seragam di meja kelas.",
        }),
    ]
    monkeypatch.setattr(fake_client, "chat", lambda self, *a, **kw: replies.pop(0))

    bad = client.post("/api/projects/review-prompt", json={
        "prompt": "murid hitung pakai jari jika salah ibu guru menoleh",
        "genre": "kids",
        "preset": "youtube",
        "target_seconds": 60,
        "profile_id": profile["id"],
    })
    assert bad.status_code == 200, bad.text
    body = bad.json()
    assert body["ok"] is False and len(body["issues"]) == 2
    assert "bola merah seragam" in body["improved_prompt"]

    good = client.post("/api/projects/review-prompt", json={
        "prompt": "Ibu guru mengajar berhitung 1 sampai 5 dengan bola merah seragam di meja kelas.",
        "genre": "kids",
    })
    assert good.status_code == 200 and good.json()["ok"] is True and good.json()["issues"] == []
