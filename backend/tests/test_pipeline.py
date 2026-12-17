"""End-to-end pipeline with real ffmpeg and a fake provider (tiny media)."""

from __future__ import annotations

import dataclasses
import json

import pytest

from app import engine as app_engine
from app.pipeline import media, planner
from app.providers import ProviderError
from tests.conftest import login, needs_ffmpeg


def _setup(client, **options):
    login(client)
    profile = client.post("/api/profiles", json={
        "name": "router", "base_url": "https://ai.example.com", "api_key": "sk-test",
        "chat_model": "kimi", "video_model": "seedance-2.5", "tts_model": "edge-tts", "tts_voice": "id-ID-ArdiNeural",
        "clip_seconds": 5}).json()
    project = client.post("/api/projects", json={"prompt": "Kucing astronot ke bulan", "preset": "tiktok",
                                                 "target_seconds": 10, "profile_id": profile["id"],
                                                 "options": options}).json()
    return project


def _run_jobs(app):
    svc = app.state.services
    while True:
        job = svc.repo.next_queued_job()
        if job is None:
            return
        svc.worker.run_one(job)


@needs_ffmpeg
def test_plan_render_edit_regenerate(app, client, fake_client, settings, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)  # fake clips never connect
    project = _setup(client, continuity=True)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["title"] == "Kucing Astronot" and len(detail["scenes"]) == 2
    assert detail["jobs"][0]["status"] == "succeeded"

    estimate = client.post(f"/api/projects/{pid}/render", json={}).json()["estimate"]
    assert estimate["clips_to_generate"] == 2
    fake_client.fail_video_times = 1  # first attempt fails, retry succeeds
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    job = detail["jobs"][0]
    assert job["status"] == "succeeded", job["message"]
    assert detail["status"] == "done" and detail["files"] == ["final.mp4", "final.srt"]

    root = settings.projects_dir / str(pid)
    final = root / "final.mp4"
    assert media.has_audio(final)
    narration_total = sum((s["narration_info"] or {}).get("duration", 0) for s in detail["scenes"])
    assert media.duration(final) >= max(5.0, narration_total)
    srt = (root / "final.srt").read_text()
    assert "Halo semua." in srt and "Dia mendarat di bulan!" in srt
    video_calls = [c for c in fake_client.calls if c[0] == "video"]
    assert video_calls[0][3] == "9:16" and video_calls[-1][4] is True  # continuity frame for scene 2
    assert client.get(f"/api/projects/{pid}/files/final.mp4").status_code == 200
    stats = detail["stats"]
    assert stats["jobs"]["plan"]["count"] == 1 and stats["jobs"]["render"]["count"] == 1
    assert stats["clips"]["count"] == 2 and stats["clips"]["retried"] == 1  # first video call failed once
    assert stats["final"]["files"][0] == "final.mp4" and stats["final_at"] >= stats["first_at"]

    # Edit by prompt: only scene 2 changes visually → one new clip, narration of scene 1 reused.
    fake_client.edited = {"title": "x", "scenes": [
        dict(fake_client.storyboard["scenes"][0]),
        {"visual_prompt": "The cat astronaut plants a flag on the moon", "narration": "Dia mendarat di bulan!",
         "duration": 2},
    ]}
    fake_client.calls.clear()
    client.post(f"/api/projects/{pid}/edit", json={"instruction": "ganti adegan kedua jadi tancap bendera"})
    _run_jobs(app)
    job = client.get(f"/api/projects/{pid}").json()["jobs"][0]
    assert job["status"] == "succeeded", job["message"]
    assert job["result"]["changed_visual"] == [1]
    assert [c[0] for c in fake_client.calls].count("video") == 1
    assert [c[0] for c in fake_client.calls].count("tts") == 0

    # Regenerate one scene → exactly one video call.
    fake_client.calls.clear()
    client.post(f"/api/projects/{pid}/scenes/0/regenerate")
    _run_jobs(app)
    assert [c[0] for c in fake_client.calls] == ["video"]


@needs_ffmpeg
def test_resume_skips_finished_scenes_and_cancel(app, client, fake_client):
    project = _setup(client, continuity=False)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    svc = app.state.services
    job = client.post(f"/api/projects/{pid}/render", json={"confirm": True}).json()["job"]
    # Simulate a crash after scene 0 finished: mark it done, job left running.
    scenes = svc.repo.scenes(pid)
    fake_client.calls.clear()
    from app.engine import Workspace
    ws = Workspace(svc.settings.projects_dir, pid)
    clip = fake_client("", "").generate_video("m", "p", seconds=3)
    (ws.path("clips", "scene_0_v1.mp4")).write_bytes(clip.data)
    svc.repo.update_scene(scenes[0]["id"], clip_status="done", clip_file="clips/scene_0_v1.mp4", clip_version=1)
    svc.repo.update_job(job["id"], status="running")
    assert svc.repo.requeue_interrupted() == 1
    fake_client.calls.clear()
    _run_jobs(app)
    assert [c[0] for c in fake_client.calls if c[0] == "video"] == ["video"]  # only scene 1
    assert svc.repo.job(job["id"])["status"] == "succeeded"

    job2 = client.post(f"/api/projects/{pid}/scenes/1/regenerate").json()
    canceled = client.post(f"/api/jobs/{job2['id']}/cancel").json()
    assert canceled["status"] == "canceled"
    assert svc.repo.next_queued_job() is None


@needs_ffmpeg
def test_music_is_mixed(app, client, settings):
    import subprocess
    project = _setup(client)
    pid = project["id"]
    music = settings.data_dir / "m.mp3"
    music.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=2",
                    str(music)], check=True)
    client.post(f"/api/projects/{pid}/music", files={"file": ("bg.mp3", music.read_bytes(), "audio/mpeg")})
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded", detail["jobs"][0]["message"]


@needs_ffmpeg
def test_music_brief_prompt_job_and_compose_only(app, client, fake_client, settings):
    import subprocess
    project = _setup(client)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["options"]["music_prompt"] == "Playful orchestral, 110 BPM"   # written with the storyboard
    assert detail["options"]["music_mode"] == "external"

    client.post(f"/api/projects/{pid}/render", json={"confirm": True})   # a long job is queued…
    resp = client.post(f"/api/projects/{pid}/music-prompt", json={"hint": "lebih santai"})
    assert resp.status_code == 200                                          # …music brief still works
    assert resp.json()["options"]["music_prompt"].startswith("Dreamy lo-fi")
    _run_jobs(app)


    music = settings.data_dir / "m.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=20",
                    str(music)], check=True)
    client.post(f"/api/projects/{pid}/music", files={"file": ("song.mp3", music.read_bytes(), "audio/mpeg")})
    fake_client.calls.clear()
    job = client.post(f"/api/projects/{pid}/compose").json()
    _run_jobs(app)
    assert app.state.services.repo.job(job["id"])["status"] == "succeeded"
    assert [c for c in fake_client.calls if c[0] in ("video", "tts")] == []      # remix only
    assert (settings.projects_dir / str(pid) / "final.mp4").exists()

    client.patch(f"/api/projects/{pid}", json={"options": {"music_mode": "none"}})
    assert client.get(f"/api/projects/{pid}").json()["options"]["music_file"] == "music.mp3"   # kept, just unused


@needs_ffmpeg
def test_music_uploaded_during_render_is_used(app, client, fake_client, settings, monkeypatch):
    import subprocess
    from app.pipeline import media
    project = _setup(client)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})

    music = settings.data_dir / "late.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=3",
                    str(music)], check=True)
    real_generate = fake_client.generate_video
    uploaded = {"done": False}

    def generate_and_upload(self, *args, **kwargs):  # user uploads music while clips render
        if not uploaded["done"]:
            uploaded["done"] = True
            client.post(f"/api/projects/{pid}/music", files={"file": ("late.mp3", music.read_bytes(), "audio/mpeg")})
        return real_generate(self, *args, **kwargs)

    monkeypatch.setattr(fake_client, "generate_video", generate_and_upload)
    seen = {}
    real_compose = media.compose_final

    def spy(*args, **kwargs):
        seen["music"] = kwargs.get("music")
        return real_compose(*args, **kwargs)

    monkeypatch.setattr(media, "compose_final", spy)
    _run_jobs(app)
    assert seen["music"] is not None and seen["music"].name == "music.mp3"


@needs_ffmpeg
def test_song_mode_lyrics_drive_subtitles_without_tts(app, client, fake_client, settings, monkeypatch):
    import subprocess
    from app.pipeline import media
    project = _setup(client)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    detail = client.post(f"/api/projects/{pid}/song", json={"hint": "lagu anak"}).json()
    opts = detail["options"]
    assert opts["music_style"] == "song"
    assert opts["lyrics"] == ("[Intro]\n\n[Verse 1]\n[0:00] Kucing kecil terbang tinggi\n[0:03] Menuju bulan yang sepi"
                              "\n\n[Chorus]\n[0:04] Halo bulan!")  # out-of-order line dropped
    assert "bright female vocal" in opts["music_prompt"] and "Lyrics:" in opts["music_prompt"]

    song = settings.data_dir / "song.mp3"
    song.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
                    str(song)], check=True)
    client.post(f"/api/projects/{pid}/music", files={"file": ("song.mp3", song.read_bytes(), "audio/mpeg")})
    seen = {}
    real = media.compose_final
    monkeypatch.setattr(media, "compose_final", lambda *a, **k: seen.update(k) or real(*a, **k))
    fake_client.calls.clear()
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    job = client.get(f"/api/projects/{pid}").json()["jobs"][0]
    assert job["status"] == "succeeded", job["message"]
    assert [c for c in fake_client.calls if c[0] == "tts"] == []          # lyrics replace narration
    assert seen["music_volume"] == 1.0
    srt = (settings.projects_dir / str(pid) / "final.srt").read_text()
    assert "Kucing kecil terbang tinggi" in srt and "Halo bulan!" in srt and "Halo semua" not in srt
    assert media.duration(settings.projects_dir / str(pid) / "final.mp4") >= 4.9


@needs_ffmpeg
def test_partial_preview_from_ready_clips(app, client, fake_client, settings):
    project = _setup(client, continuity=False)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    assert client.post(f"/api/projects/{pid}/compose", json={"partial": True}).status_code == 400  # no clip yet
    svc = app.state.services
    scenes = svc.repo.scenes(pid)
    from app.engine import Workspace
    ws = Workspace(svc.settings.projects_dir, pid)
    clip = fake_client("", "")
    ws.path("clips", "scene_0_v1.mp4").write_bytes(clip.generate_video("m", "p", seconds=3).data)
    svc.repo.update_scene(scenes[0]["id"], clip_status="done", clip_file="clips/scene_0_v1.mp4", clip_version=1)
    assert client.post(f"/api/projects/{pid}/compose", json={}).status_code == 400   # full needs all clips
    job = client.post(f"/api/projects/{pid}/compose", json={"partial": True}).json()
    _run_jobs(app)
    done = svc.repo.job(job["id"])
    assert done["status"] == "succeeded", done["message"]
    assert done["result"]["scenes_used"] == [1]
    detail = client.get(f"/api/projects/{pid}").json()
    assert "preview.mp4" in detail["files"] and "final.mp4" not in detail["files"]
    srt = (settings.projects_dir / str(pid) / "preview.srt").read_text()
    assert "Halo semua." in srt and "mendarat" not in srt
    assert client.get(f"/api/projects/{pid}/files/preview.mp4").status_code == 200


@needs_ffmpeg
def test_crossfade_keeps_scene_timeline(tmp_path):
    import subprocess
    clips, lengths, fades = [], [2.0, 1.5, 2.0], [0.4, 0.0, 0.0]
    assert [media.crossfade_clip_seconds(lengths, fades, i) for i in range(3)] == [2.2, 1.7, 2.0]
    for i in range(3):
        length = media.crossfade_clip_seconds(lengths, fades, i)
        src = tmp_path / f"src{i}.mp4"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc=size=160x284:rate=12:duration={length}", "-c:v", "libx264",
                        "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(src)], check=True)
        norm = tmp_path / f"norm{i}.mp4"
        media.normalize_clip(src, norm, width=160, height=284, fps=12, seconds=length,
                             keep_audio=False, preset="ultrafast")
        clips.append(norm)
    if not media.has_filter("xfade"):
        return  # old ffmpeg: the engine falls back to plain concat
    out = media.crossfade_videos(clips, lengths, fades, tmp_path / "out.mp4", preset="ultrafast")
    assert abs(media.duration(out) - sum(lengths)) < 0.15
    assert media.has_audio(out)


@needs_ffmpeg
def test_bible_prompts_and_smart_continuity(app, client, fake_client, settings, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)  # fake clips never connect
    monkeypatch.setattr(fake_client, "storyboard", {
        "title": "Oren", "music_prompt": "",
        "bible": {"character": "A slim orange tabby cat with a navy scarf", "world": "Jakarta, Indonesia",
                  "style": "Stylized 3D film look"},
        "scenes": [
            {"visual_prompt": "the character wakes up on a roof", "narration": "", "duration": 2},
            {"visual_prompt": "the character walks in a market", "narration": "", "duration": 2, "continues": False},
            {"visual_prompt": "the character sniffs a fish stall", "narration": "", "duration": 2, "continues": True},
        ]})
    project = _setup(client, continuity=True)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["options"]["bible_character"] == "A slim orange tabby cat with a navy scarf"
    assert [s["continues"] for s in detail["scenes"]] == [False, False, True]
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded", detail["jobs"][0]["message"]
    video_calls = [c for c in fake_client.calls if c[0] == "video"]
    assert all("A slim orange tabby cat with a navy scarf" in c[1] for c in video_calls)
    assert all("Jakarta, Indonesia" in c[1] for c in video_calls)
    # only the continuous shot starts from the previous clip's last frame
    assert [c[4] for c in video_calls] == [False, False, True]
    assert all(s["clip_gen_seconds"] is not None and s["clip_gen_seconds"] >= 0 and s["clip_attempts"] == 1
               for s in detail["scenes"])
    assert abs(media.duration(settings.projects_dir / str(pid) / "final.mp4") - 12.0) < 0.3  # 3 scenes, min 4 s each


@needs_ffmpeg
def test_preview_lane_runs_beside_main_job(app, client, fake_client, settings):
    project = _setup(client)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    assert client.post(f"/api/projects/{pid}/preview").status_code == 400  # no clip yet
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    # Queue a main-lane job first: a preview must still be accepted and must not hide it.
    client.post(f"/api/projects/{pid}/plan")
    resp = client.post(f"/api/projects/{pid}/preview")
    assert resp.status_code == 200 and resp.json()["kind"] == "preview"
    assert client.post(f"/api/projects/{pid}/preview").status_code == 409  # one preview at a time
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["active_job"]["kind"] == "plan" and detail["preview_job"]["status"] == "queued"
    svc = app.state.services
    job = svc.repo.next_queued_job(preview=True)
    assert job["kind"] == "preview" and svc.repo.next_queued_job()["kind"] == "plan"
    svc.worker.run_one(job)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["preview_job"]["status"] == "succeeded", detail["preview_job"]["message"]
    assert "preview.mp4" in detail["files"] and all(j["kind"] != "preview" for j in detail["jobs"])
    assert not list((settings.projects_dir / str(pid) / "tmp_preview").glob("*"))


def _bible_board(*flags):
    return {"title": "Paralel", "music_prompt": "",
            "bible": {"character": "A small orange cat", "world": "Jakarta", "style": "3D"},
            "scenes": [{"visual_prompt": f"shot {i}", "narration": "", "duration": 2, "continues": c}
                       for i, c in enumerate(flags)]}


@needs_ffmpeg
def test_parallel_chains_seed_only_continuous_shots(settings, fake_client, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    settings = dataclasses.replace(settings, clip_concurrency=2)
    app = create_app(settings, client_factory=fake_client, start_worker=False)
    client = TestClient(app)
    monkeypatch.setattr(fake_client, "storyboard", _bible_board(False, True, False, False))
    project = _setup(client, continuity=True, parallel_clips=True)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded", detail["jobs"][0]["message"]
    seeded = {c[1].split("Shot: ")[1][:6]: c[4] for c in fake_client.calls if c[0] == "video"}
    assert seeded == {"shot 0": False, "shot 1": True, "shot 2": False, "shot 3": False}
    assert all(s["clip_status"] == "done" for s in detail["scenes"])


def _rendered(client, app, pid):
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded", detail["jobs"][0]["message"]
    return detail


def _planned_chain(app, client, fake_client, monkeypatch, *flags):
    monkeypatch.setattr(fake_client, "storyboard", _bible_board(*flags))
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    return pid


def _videos(fake_client):
    return [c for c in fake_client.calls if c[0] == "video"]


@needs_ffmpeg
def test_clip_that_left_its_seed_is_retaken_once_and_the_closer_one_stays(app, client, fake_client, monkeypatch, settings):
    pid = _planned_chain(app, client, fake_client, monkeypatch, False, True)
    states = []

    def gap(prev, nxt):
        states.append(app.state.services.repo.scenes(pid)[1]["clip_status"])
        return 5.0 if "_retake" in str(nxt) else 30.0

    monkeypatch.setattr(media, "seam_gap", gap)
    fake_client.calls = []
    scenes = _rendered(client, app, pid)["scenes"]
    assert len(_videos(fake_client)) == 3
    assert states[:2] == ["done", "running"] and scenes[1]["clip_status"] == "done"
    assert client.get(f"/api/projects/{pid}/files/{scenes[1]['clip_file']}").status_code == 200  # the player can load it
    assert scenes[1]["clip_file"].endswith("_retake.mp4")
    clips = settings.projects_dir / str(pid) / "clips"
    assert not (clips / "scene_1_v1.mp4").exists()


@needs_ffmpeg
def test_a_seam_that_keeps_breaking_is_retaken_up_to_the_limit_and_the_closest_take_stays(app, client, fake_client,
                                                                                          monkeypatch, settings):
    pid = _planned_chain(app, client, fake_client, monkeypatch, False, True)
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 40.0 if "_retake" in str(nxt) else 30.0)
    fake_client.calls = []
    scenes = _rendered(client, app, pid)["scenes"]
    assert len(_videos(fake_client)) == 1 + app_engine.MAX_TAKES  # quality first: every take is tried
    assert scenes[1]["clip_file"] == "clips/scene_1_v1.mp4"
    assert not (settings.projects_dir / str(pid) / "clips" / "scene_1_v1_retake.mp4").exists()


def _basket_board(fake_client, monkeypatch):
    shot = ("Table. START: one apple. ACTION: lifts an apple from a basket on the table, sets it down. "
            "END: exactly two large red apples in a row and a basket on the table.")
    board = _bible_board(False)
    board["scenes"][0]["visual_prompt"] = shot
    monkeypatch.setattr(fake_client, "storyboard", board)


def _answers(fake_client, monkeypatch, *replies):
    """The chat model's reading of each last frame, in order."""
    plain, queue = fake_client.chat, list(replies)

    def chat(self, model, messages, temperature=0.7, max_tokens=4096):
        if isinstance(messages[-1]["content"], list):
            if "bounding box" in messages[-1]["content"][0]["text"]:
                fake_client.calls.append(("boxes", ""))
                return fake_client.boxes_reply
            fake_client.calls.append(("look", messages[-1]["content"][1]["image_url"]["url"][:22]))
            reply = queue.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        return plain(self, model, messages, temperature, max_tokens)

    monkeypatch.setattr(fake_client, "chat", chat)


@needs_ffmpeg
def test_clip_ending_without_what_its_shot_promises_is_retaken_even_unseeded(app, client, fake_client, monkeypatch):
    _basket_board(fake_client, monkeypatch)
    _answers(fake_client, monkeypatch, '{"count":2,"visible":{"basket":false}}', '{"count":2,"visible":{"basket":true}}')
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    scene = _rendered(client, app, pid)["scenes"][0]
    assert len(_videos(fake_client)) == 2
    assert [c for c in fake_client.calls if c[0] == "look"][0][1] == "data:image/jpeg;base64,"[:22]
    assert scene["clip_file"].endswith("_retake.mp4") and not scene["clip_error"]


@needs_ffmpeg
def test_end_state_still_wrong_after_the_retake_is_shown_on_the_scene(app, client, fake_client, monkeypatch):
    _basket_board(fake_client, monkeypatch)
    wrong = '{"count":2,"visible":{"basket":false}}'
    _answers(fake_client, monkeypatch, *[wrong] * app_engine.MAX_TAKES)
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    scene = _rendered(client, app, pid)["scenes"][0]
    assert len(_videos(fake_client)) == app_engine.MAX_TAKES  # retaken up to the limit, never beyond
    assert scene["clip_status"] == "done" and scene["clip_file"] == "clips/scene_0_v1.mp4"
    assert "basket tidak terlihat" in scene["clip_error"]


@needs_ffmpeg
def test_unreadable_answer_bills_no_retake_but_flags_the_scene(app, client, fake_client, monkeypatch):
    _basket_board(fake_client, monkeypatch)
    _answers(fake_client, monkeypatch, *["maaf, saya tidak bisa melihat gambar"] * 6)
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    scene = _rendered(client, app, pid)["scenes"][0]
    assert len(_videos(fake_client)) == 1
    # asked again before giving up, then once more for the row count alone
    assert len([c for c in fake_client.calls if c[0] == "look"]) == 6
    assert scene["clip_status"] == "done" and scene["clip_error"] == app_engine.UNCHECKED_NOTE


@needs_ffmpeg
def test_end_check_asks_again_after_a_provider_error(app, client, fake_client, monkeypatch):
    # Seen live: the chat model's accounts were all cooling down, the check was
    # skipped and a first clip with three extra apples seeded the whole chain.
    _basket_board(fake_client, monkeypatch)
    _answers(fake_client, monkeypatch, ProviderError("busy", status=404),
             '{"count":2,"visible":{"basket":false}}', '{"count":2,"visible":{"basket":true}}')
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    scene = _rendered(client, app, pid)["scenes"][0]
    assert len(_videos(fake_client)) == 2
    assert scene["clip_file"].endswith("_retake.mp4") and not scene["clip_error"]


@needs_ffmpeg
def test_failed_retake_keeps_the_first_clip(app, client, fake_client, monkeypatch):
    pid = _planned_chain(app, client, fake_client, monkeypatch, False, True)

    def gap(prev, nxt):
        fake_client.fail_prompts = ("shot 1",)
        return 30.0

    monkeypatch.setattr(media, "seam_gap", gap)
    scenes = _rendered(client, app, pid)["scenes"]
    assert scenes[1]["clip_status"] == "done" and scenes[1]["clip_file"] == "clips/scene_1_v1.mp4"


@needs_ffmpeg
def test_remaking_a_clip_also_remakes_the_next_one_only_if_it_no_longer_connects(app, client, fake_client, monkeypatch):
    pid = _planned_chain(app, client, fake_client, monkeypatch, False, True, True, True, False)
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 1.0)
    scenes = _rendered(client, app, pid)["scenes"]
    # the user regenerates clip idx 1: idx 2 was seeded by the old one and breaks, idx 3 still connects
    app.state.services.repo.update_scene(scenes[1]["id"], version=2)
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 30.0 if "scene_2_v1" in str(nxt) else 1.0)
    fake_client.calls = []
    scenes = _rendered(client, app, pid)["scenes"]
    assert [c[1].split("Shot: ")[1][:6] for c in _videos(fake_client)] == ["shot 1", "shot 2"]
    assert [s["version"] for s in scenes] == [1, 2, 2, 1, 1]
    assert scenes[2]["clip_file"] == "clips/scene_2_v2.mp4"


@needs_ffmpeg
def test_parallel_failure_stops_new_clips_and_keeps_finished_ones(settings, fake_client, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    settings = dataclasses.replace(settings, clip_concurrency=2)
    app = create_app(settings, client_factory=fake_client, start_worker=False)
    client = TestClient(app)
    monkeypatch.setattr(fake_client, "storyboard", _bible_board(False, False, False, False))
    monkeypatch.setattr(fake_client, "fail_prompts", ("shot 0",))
    project = _setup(client, continuity=True, parallel_clips=True)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    job = detail["jobs"][0]
    assert job["status"] == "failed" and "Scene 1" in job["message"]
    states = [s["clip_status"] for s in detail["scenes"]]
    assert states[0] == "failed" and "running" not in states
    # the failure stops the queue: at most the clip already in flight on the other lane finishes
    assert states.count("done") <= 1 and states.count("pending") >= 2


@needs_ffmpeg
def test_clips_run_one_at_a_time_unless_parallel_is_enabled(settings, fake_client, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    settings = dataclasses.replace(settings, clip_concurrency=2)
    app = create_app(settings, client_factory=fake_client, start_worker=False)
    client = TestClient(app)
    monkeypatch.setattr(fake_client, "storyboard", _bible_board(False, False, False))
    active, peak = [0], [0]
    real = fake_client.generate_video

    def tracking(self, *args, **kwargs):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        try:
            return real(self, *args, **kwargs)
        finally:
            active[0] -= 1

    monkeypatch.setattr(fake_client, "generate_video", tracking)
    project = _setup(client, continuity=True)
    assert project["options"]["parallel_clips"] is False
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded", detail["jobs"][0]["message"]
    assert peak[0] == 1


@needs_ffmpeg
def test_short_scene_requests_the_minimum_clip_length(settings, fake_client, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app(settings, client_factory=fake_client, start_worker=False)
    client = TestClient(app)
    monkeypatch.setattr(fake_client, "storyboard", _bible_board(False))
    project = _setup(client, continuity=True)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    # an older plan (or a manual edit) may still hold a 3 s scene
    svc = app.state.services
    scene = svc.repo.scenes(pid)[0]
    svc.db.execute("UPDATE scenes SET duration = 3 WHERE id = ?", (scene["id"],))
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    assert [c[2] for c in fake_client.calls if c[0] == "video"] == [4]


def _colour_clip(path, colours, rate=24):
    """Clip made of solid-colour segments ``[(colour, seconds), ...]``."""
    import subprocess
    inputs = "".join(f"color=c={c}:s=64x64:r={rate}:d={d}[s{i}];" for i, (c, d) in enumerate(colours))
    joins = "".join(f"[s{i}]" for i in range(len(colours)))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-filter_complex",
                    f"{inputs}{joins}concat=n={len(colours)}:v=1:a=0,format=yuv420p", "-c:v", "libx264",
                    "-preset", "ultrafast", str(path)], check=True)
    return path


def _pixel(path, at=None):
    import subprocess
    seek = ["-ss", f"{at}"] if at is not None else []
    out = subprocess.run(["ffmpeg", "-loglevel", "error", *seek, "-i", str(path), "-frames:v", "1", "-vf", "scale=1:1",
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    return tuple(out[:3])


@needs_ffmpeg
def test_last_frame_is_the_real_last_frame(tmp_path):
    clip = _colour_clip(tmp_path / "c.mp4", [("red", 1.0), ("blue", 0.084)])
    r, g, b = _pixel(media.last_frame_png(clip, tmp_path / "last.png"))
    assert b > 200 and r < 60


@needs_ffmpeg
def test_short_clip_is_padded_under_the_fade_not_at_the_cut(tmp_path):
    clip = _colour_clip(tmp_path / "c.mp4", [("blue", 0.125), ("red", 0.75), ("green", 0.125)])
    norm = media.normalize_clip(clip, tmp_path / "n.mp4", width=64, height=64, fps=24, seconds=1.25,
                                keep_audio=False, preset="ultrafast", lead=0.25)
    assert abs(media.duration(norm) - 1.25) < 0.1
    assert _pixel(norm, 0.2)[2] > 200          # first frame held while the crossfade covers it
    assert _pixel(norm, 0.95)[0] > 200         # still mid-clip (a tail freeze would show green here)
    r, g, b = _pixel(norm, 1.2)                 # the clip's own ending plays up to the cut
    assert g > 100 and r < 60


@needs_ffmpeg
def test_render_keeps_shared_clip_frame_rate(tmp_path):
    from app.engine import render_fps
    a = _colour_clip(tmp_path / "a.mp4", [("red", 0.5)], rate=24)
    b = _colour_clip(tmp_path / "b.mp4", [("red", 0.5)], rate=24)
    c = _colour_clip(tmp_path / "c.mp4", [("red", 0.5)], rate=25)
    assert render_fps([a, b], 30) == 24
    assert render_fps([a, c], 30) == 30        # mixed rates: one common output rate
    assert render_fps([_colour_clip(tmp_path / "d.mp4", [("red", 0.5)], rate=60)], 30) == 30


@needs_ffmpeg
def test_continues_cut_lands_on_the_pose_the_next_clip_starts_from(tmp_path):
    # the next clip was seeded 3 frames before the previous clip's end (blue, not the green tail)
    prev = _colour_clip(tmp_path / "prev.mp4", [("red", 2.0), ("blue", 0.25), ("green", 0.125)])
    nxt = _colour_clip(tmp_path / "next.mp4", [("blue", 0.5)])
    keep = media.seam_frames(prev, nxt, fps=24)
    assert keep == 54
    norm = media.normalize_clip(prev, tmp_path / "n.mp4", width=64, height=64, fps=24, seconds=2.375,
                                keep_audio=False, preset="ultrafast", keep_frames=keep)
    assert abs(media.duration(norm) - 2.375) < 0.1      # slowed down a little, not shortened
    r, g, b = _pixel(media.last_frame_png(norm, tmp_path / "last.png"))
    assert b > 200 and g < 60                           # ends on blue: no jump back at the cut
    assert media.seam_frames(nxt, _colour_clip(tmp_path / "n2.mp4", [("blue", 0.5)]), fps=24) is None


def test_retime_fills_the_section_and_seam_break_is_detected(tmp_path):
    prev = _colour_clip(tmp_path / "a.mp4", [("red", 1.0)])
    nxt = _colour_clip(tmp_path / "b.mp4", [("blue", 1.0)])
    assert media.seam_broken(prev, nxt) is True
    assert media.seam_broken(prev, prev) is False
    norm = media.normalize_clip(prev, tmp_path / "n.mp4", width=64, height=64, fps=24, seconds=1.25,
                                keep_audio=False, retime=1.25)
    assert abs(media.duration(norm) - 1.25) < 0.1


def test_long_section_bounces_the_clip_and_trailing_silence_is_ignored(tmp_path):
    clip = _colour_clip(tmp_path / "a.mp4", [("red", 1.0)])
    norm = media.normalize_clip(clip, tmp_path / "n.mp4", width=64, height=64, fps=24, seconds=3.0,
                                keep_audio=False, retime=3.0)
    assert abs(media.duration(norm) - 3.0) < 0.1
    import subprocess
    song = tmp_path / "s.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=2", "-f", "lavfi",
                    "-i", "anullsrc=r=44100:cl=mono:d=2", "-filter_complex", "[0][1]concat=n=2:v=0:a=1", str(song)],
                   check=True)
    assert 1.9 < media.audible_end(song) < 2.2



def test_song_plan_writes_lyrics_with_the_storyboard(app, client, fake_client):
    pid = _setup(client, music_style="song", music_mode="external")["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    options = client.get(f"/api/projects/{pid}").json()["options"]
    assert "Kucing kecil terbang tinggi" in options["lyrics"]
    assert "Kucing kecil terbang tinggi" in options["music_prompt"]

    mine = "[0:00] Lirik buatan saya"  # a new plan never overwrites lyrics the user has
    client.patch(f"/api/projects/{pid}", json={"options": {"lyrics": mine}})
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    assert client.get(f"/api/projects/{pid}").json()["options"]["lyrics"] == mine


def test_song_plan_keeps_the_storyboard_when_lyrics_fail(app, client, fake_client, monkeypatch):
    from app.pipeline import planner
    def refuse(*args, **kwargs):
        raise planner.PlanError("model tidak mengembalikan lirik bertimestamp")
    monkeypatch.setattr(planner, "song_from_idea", refuse)
    pid = _setup(client, music_style="song", music_mode="external")["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded" and detail["scenes"]
    assert not detail["options"].get("lyrics")


def test_lyrics_can_be_written_before_any_scene(app, client, fake_client):
    pid = _setup(client, music_style="song", music_mode="external")["id"]
    detail = client.post(f"/api/projects/{pid}/song", json={"hint": ""}).json()
    assert "Kucing kecil terbang tinggi" in detail["options"]["lyrics"] and not detail["scenes"]
    assert "Kucing kecil terbang tinggi" in detail["options"]["music_prompt"]

    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    detail2 = client.get(f"/api/projects/{pid}").json()
    assert detail2["scenes"] and detail2["options"]["lyrics"] == detail["options"]["lyrics"]
    assert detail2["options"]["music_prompt"] == detail["options"]["music_prompt"]  # the storyboard must not replace it


def test_instrumental_plan_writes_no_lyrics(app, client, fake_client):
    pid = _setup(client, music_style="instrumental", music_mode="external")["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    assert not client.get(f"/api/projects/{pid}").json()["options"].get("lyrics")


@needs_ffmpeg
def test_song_render_writes_missing_lyrics_and_prompt_first(app, client, fake_client):
    project = _setup(client, music_style="song", music_mode="external")
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    client.patch(f"/api/projects/{pid}", json={"options": {"lyrics": "", "music_prompt": ""}})
    fake_client.calls.clear()
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded", detail["jobs"][0]["message"]
    assert "Kucing kecil terbang tinggi" in detail["options"]["lyrics"]
    assert "Lyrics:" in detail["options"]["music_prompt"]
    kinds = [c[0] for c in fake_client.calls]
    assert kinds.index("chat") < kinds.index("video")  # written before any billed clip
    video = next(c for c in fake_client.calls if c[0] == "video")
    assert "Kucing kecil terbang tinggi" in video[1]


@needs_ffmpeg
def test_song_render_keeps_user_lyrics_and_only_fills_the_prompt(app, client, fake_client):
    project = _setup(client, music_style="song", music_mode="external")
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    mine = "[0:00] Lirik buatan saya"
    client.patch(f"/api/projects/{pid}", json={"options": {"lyrics": mine, "music_prompt": ""}})
    fake_client.calls.clear()
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded", detail["jobs"][0]["message"]
    assert detail["options"]["lyrics"] == mine
    assert mine in detail["options"]["music_prompt"]
    assert "chat" not in [c[0] for c in fake_client.calls]


@needs_ffmpeg
def test_render_fps_sees_through_repeated_frames(tmp_path):
    """Models deliver 24 fps motion in a 60 fps file; rendering that at 30 repeats every 5th frame."""
    import subprocess
    from app.engine import render_fps
    clip = tmp_path / "pulldown.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=128x72:r=24:d=2",
                    "-vf", "fps=60,format=yuv420p", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", str(clip)], check=True)
    assert media.video_fps(clip) == 60
    assert render_fps([clip], 30) == 24


@needs_ffmpeg
def test_seam_colour_gain_and_normalize(tmp_path):
    prev = _colour_clip(tmp_path / "p.mp4", [("0x808080", 0.3)])
    nxt = _colour_clip(tmp_path / "n.mp4", [("0x747474", 0.3)])
    gain = media.seam_colour_gain(prev, nxt)
    assert all(1.05 < g < 1.2 for g in gain)
    out = media.normalize_clip(nxt, tmp_path / "o.mp4", width=64, height=64, fps=24, seconds=0.3,
                               keep_audio=False, preset="ultrafast", gain=gain)
    assert all(abs(a - b) <= 3 for a, b in zip(media.seam_colour_mean(out), media.seam_colour_mean(prev, last=True)))


def test_chain_gains_carry_along_a_chain_and_reset_on_a_new_shot():
    from app.engine import chain_gains
    gains = chain_gains([(1.1, 1.0, 1.0), (1.1, 1.0, 1.0), None, (0.5, 1.0, 1.0)])
    assert gains[0] == (1.0, 1.0, 1.0)
    assert gains[1] == (1.1, 1.0, 1.0)
    assert gains[2][0] == pytest.approx(1.15)  # capped: a real reshoot must not be painted over
    assert gains[3] == (1.0, 1.0, 1.0)
    assert gains[4][0] == pytest.approx(0.85)


def test_match_image_colour_restores_drifted_frame_and_falls_back_on_bad_bytes():
    import io
    import numpy as np
    from PIL import Image

    def make_png(arr):
        buf = io.BytesIO()
        Image.fromarray(arr.astype(np.uint8), mode="RGB").save(buf, format="PNG")
        return buf.getvalue()

    rng = np.random.default_rng(7)
    base = np.zeros((72, 128, 3), dtype=np.float32)
    base[:, :, 0] = np.clip(170 + rng.normal(0, 22, (72, 128)), 0, 255)
    base[:, :, 1] = np.clip(136 + rng.normal(0, 22, (72, 128)), 0, 255)
    base[:, :, 2] = np.clip(98 + rng.normal(0, 22, (72, 128)), 0, 255)
    drifted = base.copy()
    drifted[:, :, 0] = np.clip(drifted[:, :, 0] - 32, 0, 255)
    drifted[:, :, 1] = np.clip(drifted[:, :, 1] + 5, 0, 255)
    drifted[:, :, 2] = np.clip(drifted[:, :, 2] + 8, 0, 255)

    ref_png = make_png(base)
    drifted_png = make_png(drifted)
    matched_png = media.match_image_colour(drifted_png, ref_png)
    matched = np.asarray(Image.open(io.BytesIO(matched_png)).convert("RGB"), dtype=np.float32)
    for c in range(3):
        assert abs(matched[:, :, c].mean() - base[:, :, c].mean()) < 4.0
    assert media.match_image_colour(b"not-a-png", ref_png) == b"not-a-png"


def test_image_framing_drift_catches_zoom_crop_and_allows_centre_edit():
    import io
    import numpy as np
    from PIL import Image

    def make_png(arr):
        buf = io.BytesIO()
        Image.fromarray(arr.astype(np.uint8), mode="RGB").save(buf, format="PNG")
        return buf.getvalue()

    img = np.full((180, 320, 3), 180, dtype=np.uint8)
    img[:30, :, :] = 40      # dark ceiling / upper wall border
    img[:, :40, :] = 60      # left window frame
    img[:, -40:, :] = 230    # right bright wall
    img[110:170, 80:240, :] = 120  # wooden tabletop in interior so zoomed crop has texture
    same_framing = img.copy()
    same_framing[80:120, 140:180, :] = [210, 30, 30]  # red object placed on centre table
    zoomed = img[35:155, 50:270, :]                   # cropped / zoomed-in edit
    zoomed = np.asarray(Image.fromarray(zoomed).resize((320, 180), Image.Resampling.BILINEAR))

    assert media.image_framing_drift(make_png(img), make_png(same_framing)) < media.KEYFRAME_FRAMING_BREAK
    assert media.image_framing_drift(make_png(img), make_png(zoomed)) > media.KEYFRAME_FRAMING_BREAK


def test_image_size_matches_aspect_ratios():
    from app.engine import _image_size
    assert _image_size(1280, 720) == "1792x1024"
    assert _image_size(720, 1280) == "1024x1792"
    assert _image_size(1024, 1024) == "1024x1024"


def test_moves_objects_catches_split_placement_without_from_basket():
    split_place = (
        "Elevated high-angle shot. START: Exactly one large red apple sits on the tabletop. "
        "ACTION: Ibu Sari moves her right hand over the tabletop, places one plain bright-blue ball "
        "directly to the screen-left of the apple, and withdraws her hand. "
        "END: Exactly two objects sit still on the tabletop."
    )
    static_nod = (
        "Elevated high-angle shot. START: Exactly two objects sit still on the tabletop. "
        "ACTION: Ibu Sari smiles and nods warmly to the beat while the children sing along. "
        "END: Exactly two objects sit still on the tabletop."
    )
    assert planner.moves_objects(split_place) is True
    assert planner.moves_objects(static_nod) is False


def test_resolve_export_and_reframe_start_prompt():
    from app.pipeline import presets
    assert (presets.resolve_export("youtube", 720, 0)["width"],
            presets.resolve_export("youtube", 720, 0)["height"]) == (1280, 720)
    assert (presets.resolve_export("youtube", 720, 1080)["width"],
            presets.resolve_export("youtube", 720, 1080)["height"]) == (1920, 1080)
    assert (presets.resolve_export("youtube", 720, 1440)["width"],
            presets.resolve_export("youtube", 720, 1440)["height"]) == (2560, 1440)
    assert (presets.resolve_export("youtube", 720, 2160)["width"],
            presets.resolve_export("youtube", 720, 2160)["height"]) == (3840, 2160)
    p_same = planner.reframe_start_prompt({"bible_style": "3D"}, "Wide front shot. START: 4 objects on table.",
                                          "Classroom", same_angle=True)
    p_diff = planner.reframe_start_prompt({"bible_style": "3D"}, "High-angle shot. START: Bare table.",
                                          "Classroom", same_angle=False)
    assert "do NOT add, remove, or duplicate any person" in p_same
    assert "Reframe this EXACT scene" in p_diff


@needs_ffmpeg
def test_compose_final_enhances_and_upscales_to_target_resolution(tmp_path):
    import subprocess
    clip = _colour_clip(tmp_path / "src.mp4", [("0xaa8866", 2.0)])
    nar = tmp_path / "nar.wav"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "sine=frequency=440:duration=2", "-ar", "48000", "-ac", "1", str(nar)],
                   check=True, stdin=subprocess.DEVNULL)
    out = media.compose_final(clip, nar, tmp_path / "out.mp4", total_seconds=2.0,
                              preset="ultrafast", out_size=(320, 180), enhance=True)
    assert media.image_size(out) == (320, 180)


def test_trimmed_end_cuts_a_still_tail_within_the_slowdown_limit():
    from app.engine import trimmed_end
    assert trimmed_end(10.08, 8.9, 10.0) == 8.9
    assert trimmed_end(10.08, 6.0, 10.0) == pytest.approx(8.696, abs=0.001)  # capped: no slower than 15 %
    assert trimmed_end(10.08, 9.8, 10.0) is None                             # a short hold stays
    assert trimmed_end(9.09, 7.0, 3.46) is None                              # scene shorter than the action


@needs_ffmpeg
def test_active_seconds_ignores_a_held_pose_and_normalize_drops_it(tmp_path):
    import subprocess
    clip = tmp_path / "held.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=128x72:r=24:d=3,geq=lum='128+100*sin((X+min(N,48)*6)/9)':cb=128:cr=128",
                    "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-pix_fmt", "yuv420p", str(clip)], check=True)
    assert abs(media.active_seconds(clip) - 2.0) < 0.3
    out = media.normalize_clip(clip, tmp_path / "o.mp4", width=64, height=64, fps=24, seconds=2.2, keep_audio=False,
                               preset="ultrafast", retime=2.2, active=2.0)
    assert abs(media.duration(out) - 2.2) < 0.15
    assert media.active_seconds(out) > 1.9      # the action now runs to the end instead of stalling


_COUNT_START = ("Table; the camera stays still. START: Rani center-back; exactly one large red apple on the table; "
                "exactly four in a basket on the table front-right edge. ACTION: the children look at the apple. "
                "END: Rani center-back; exactly one large red apple on the table; exactly four in a basket on the "
                "table front-right edge.")
_COUNT_STEP = ("Table; the camera stays still. START: Rani center-back; exactly one large red apple on the table; "
               "exactly four in a basket on the table front-right edge. ACTION: Rani takes one apple from the basket, "
               "placing it right of the first. END: Rani center-back; exactly two large red apples in a row on the "
               "table; exactly three in a basket on the table front-right edge.")


def _keyframe_project(app, client, fake_client, monkeypatch, *replies):
    board = _bible_board(False, True)
    board["scenes"][0]["visual_prompt"], board["scenes"][1]["visual_prompt"] = _COUNT_START, _COUNT_STEP
    monkeypatch.setattr(fake_client, "storyboard", board)
    queue = list(replies)
    plain = fake_client.chat

    def chat(self, model, messages, temperature=0.7, max_tokens=4096):
        if isinstance(messages[-1]["content"], list):
            if "bounding box" in messages[-1]["content"][0]["text"]:
                fake_client.calls.append(("boxes", ""))
                return fake_client.boxes_reply
            fake_client.calls.append(("look", ""))
            return queue.pop(0)
        return plain(self, model, messages, temperature, max_tokens)

    monkeypatch.setattr(fake_client, "chat", chat)
    project = _setup(client, continuity=True)
    client.patch(f"/api/profiles/{project['profile_id']}", json={"image_model": "gpt-image-2"})
    client.post(f"/api/projects/{project['id']}/plan")
    _run_jobs(app)
    return project["id"]


@needs_ffmpeg
def test_counting_step_gets_a_checked_end_keyframe_and_the_first_shot_a_start_keyframe(app, client, fake_client,
                                                                                        monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    one, two = '{"count":1,"visible":{"basket":true}}', '{"count":2,"visible":{"basket":true}}'
    # start keyframe, first clip's end, end keyframe, second clip's end
    pid = _keyframe_project(app, client, fake_client, monkeypatch, one, one, two, two)
    fake_client.calls = []
    _rendered(client, app, pid)
    images = [c[1] for c in fake_client.calls if c[0] == "image"]
    assert images == ["generate", "edit"]  # first shot drawn, counting step edited from its first frame
    videos = _videos(fake_client)
    assert [v[4] for v in videos] == [True, True]  # both clips start on an image
    assert fake_client.last_frames[0] is None and fake_client.last_frames[1][:8] == b"\x89PNG\r\n\x1a\n"
    assert planner.ENDING_SHOT in videos[1][1] and planner.ENDING_SHOT not in videos[0][1]


@needs_ffmpeg
def test_closing_static_celebration_cut_skips_image_model_start_keyframe(app, client, fake_client, monkeypatch):
    # Seen live (Project 23, scene 8): a late wide celebration cut (continues=False,
    # no objects moved) calling the image model introduced a stark contrast jump.
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, False)
    board["scenes"][0]["visual_prompt"] = _COUNT_STEP
    board["scenes"][1]["visual_prompt"] = (
        "Front wide celebration shot; day. START: Exactly two large red apples rest on the table. "
        "ACTION: Rani and the children clap happily without touching the apples. "
        "END: Exactly two large red apples rest on the table."
    )
    monkeypatch.setattr(fake_client, "storyboard", board)
    two = '{"count":2,"visible":{"basket":true}}'
    _answers(fake_client, monkeypatch, '{"count":1,"visible":{"basket":true}}', two, two, two)
    project = _setup(client, continuity=True)
    client.patch(f"/api/profiles/{project['profile_id']}", json={"image_model": "gpt-image-2"})
    client.post(f"/api/projects/{project['id']}/plan")
    _run_jobs(app)
    fake_client.calls = []
    _rendered(client, app, project["id"])
    # Scene 0 (counting step) uses generate + edit; Scene 1 (static celebration cut) skips generate_image.
    assert [c[1] for c in fake_client.calls if c[0] == "image"] == ["generate", "edit"]
    videos = _videos(fake_client)
    assert [v[4] for v in videos] == [True, False]


@needs_ffmpeg
def test_end_keyframe_that_never_shows_the_count_is_left_out(app, client, fake_client, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    one, two = '{"count":1,"visible":{"basket":true}}', '{"count":2,"visible":{"basket":true}}'
    wrong = '{"count":3,"visible":{"basket":true}}'
    # start keyframe, first clip's end, every end-keyframe try, second clip's end
    tries = app_engine.KEYFRAME_TRIES
    pid = _keyframe_project(app, client, fake_client, monkeypatch, one, one, *[wrong] * tries, two)
    fake_client.calls = []
    _rendered(client, app, pid)
    assert [c[1] for c in fake_client.calls if c[0] == "image"] == ["generate"] + ["edit"] * tries
    assert fake_client.last_frames == [None, None]  # the clip is made from its first frame alone
    assert len(_videos(fake_client)) == 2


@needs_ffmpeg
def test_regenerate_feeds_the_findings_to_the_next_take_and_remakes_the_shots_after_it(app, client, fake_client,
                                                                                         monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    pid = _planned_chain(app, client, fake_client, monkeypatch, False, True, True, False)
    _rendered(client, app, pid)
    repo = app.state.services.repo
    second = next(s for s in repo.scenes(pid) if s["idx"] == 1)
    repo.update_scene(second["id"], clip_error="Frame terakhir: apples 4, seharusnya 5")
    fake_client.calls = []
    assert client.post(f"/api/projects/{pid}/scenes/1/regenerate").status_code == 200
    _run_jobs(app)
    prompts = [v[1] for v in _videos(fake_client)]
    assert len(prompts) == 2  # scene 2 and the scene continuing from it; not the first, not the new sequence
    assert "shot 1" in prompts[0] and "4 apples instead of 5" in prompts[0]
    assert "shot 2" in prompts[1] and "instead of" not in prompts[1]


@needs_ffmpeg
def test_frame_check_uses_the_vision_model_when_one_is_set(app, client, fake_client, monkeypatch):
    _basket_board(fake_client, monkeypatch)
    seen = []
    plain = fake_client.chat

    def chat(self, model, messages, temperature=0.7, max_tokens=4096):
        if isinstance(messages[-1]["content"], list):
            seen.append(model)
            return '{"count":2,"visible":{"basket":true}}'
        return plain(self, model, messages, temperature, max_tokens)

    monkeypatch.setattr(fake_client, "chat", chat)
    project = _setup(client, continuity=True)
    client.patch(f"/api/profiles/{project['profile_id']}", json={"vision_model": "ag/gemini-3.8-flash-low"})
    client.post(f"/api/projects/{project['id']}/plan")
    _run_jobs(app)
    _rendered(client, app, project["id"])
    assert seen and set(seen) == {"ag/gemini-3.8-flash-low"}


@needs_ffmpeg
def test_backup_restore_and_rebuild_from_scratch(app, client, fake_client, monkeypatch, settings):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    pid = _planned_chain(app, client, fake_client, monkeypatch, False, True)
    _rendered(client, app, pid)
    root = settings.projects_dir / str(pid)
    before = client.get(f"/api/projects/{pid}").json()
    old_clips = [s["clip_file"] for s in before["scenes"]]
    assert all(old_clips) and (root / "final.mp4").exists()

    made = client.post(f"/api/projects/{pid}/backups", json={"label": "versi pertama"}).json()
    assert made["scenes"] == 2 and made["clips"] == 2 and made["has_final"] and made["label"] == "versi pertama"

    # Rebuild from scratch with a backup: everything generated is gone, the plan runs again
    monkeypatch.setattr(fake_client, "storyboard", _bible_board(False, True, True))
    assert client.post(f"/api/projects/{pid}/plan", json={"reset": True, "backup": True}).status_code == 200
    assert not (root / "final.mp4").exists() and not any((root / "clips").glob("*"))
    _run_jobs(app)
    rebuilt = client.get(f"/api/projects/{pid}").json()
    assert len(rebuilt["scenes"]) == 3 and all(s["clip_status"] == "pending" for s in rebuilt["scenes"])
    listed = client.get(f"/api/projects/{pid}/backups").json()
    assert [b["label"] for b in listed] == ["Sebelum rebuild", "versi pertama"]

    # Restore the first backup: the new scenes are replaced by the backed-up ones
    restored = client.post(f"/api/projects/{pid}/backups/{made['id']}/restore").json()
    assert [s["clip_file"] for s in restored["scenes"]] == old_clips
    assert all(s["clip_status"] == "done" for s in restored["scenes"]) and "final.mp4" in restored["files"]
    assert all((root / f).exists() for f in old_clips) and (root / "final.mp4").exists()

    assert client.delete(f"/api/projects/{pid}/backups/{made['id']}").status_code == 200
    assert len(client.get(f"/api/projects/{pid}/backups").json()) == 1
    assert client.post(f"/api/projects/{pid}/backups/../x/restore").status_code != 200
    import pytest as _pytest
    from app import backups as _backups
    for bad in ("..", "../1", "x" * 30, ""):
        with _pytest.raises(_backups.BackupError):
            _backups.load(root, bad)
    assert client.post(f"/api/projects/{pid}/backups/20260101-000000-abcdef/restore").status_code == 404


@needs_ffmpeg
def test_rebuild_without_backup_just_clears(app, client, fake_client, monkeypatch, settings):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    pid = _planned_chain(app, client, fake_client, monkeypatch, False, True)
    _rendered(client, app, pid)
    client.post(f"/api/projects/{pid}/plan", json={"reset": True, "backup": False})
    _run_jobs(app)
    assert client.get(f"/api/projects/{pid}/backups").json() == []
    assert all(s["clip_status"] == "pending" for s in client.get(f"/api/projects/{pid}").json()["scenes"])


_RIG_SHOTS = (
    "Table; the camera stays still. START: exactly one large red apple on the table; a deep basket on a stool. "
    "ACTION: the children look at the apple. END: exactly one large red apple on the table; a deep basket on a stool.",
    "Table; the camera stays still. START: exactly one large red apple on the table; a deep basket on a stool. "
    "ACTION: Rani takes one apple from the basket, places it right of the first. END: exactly two large red apples "
    "in a row on the table; a deep basket on a stool.",
    "Table; the camera stays still. START: exactly two large red apples in a row on the table; a deep basket on a "
    "stool. ACTION: Rani takes one apple from the basket, places it right of the second. END: exactly three large "
    "red apples in a row on the table; a deep basket on a stool.",
)


@needs_ffmpeg
def test_counting_shots_after_a_checked_one_start_and_end_on_frames_drawn_with_the_exact_count(
        app, client, fake_client, monkeypatch, settings):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, True, True)
    for scene, shot in zip(board["scenes"], _RIG_SHOTS):
        scene["visual_prompt"] = shot
    monkeypatch.setattr(fake_client, "storyboard", board)
    monkeypatch.setattr(fake_client, "boxes_reply", '{"objects": [[500, 100, 560, 250]], "surface": null}')
    # first clip's end, the rig's full row, second clip's end, third clip's end
    _answers(fake_client, monkeypatch, '{"count":1}', '{"count":3}', '{"count":2}', '{"count":3}')
    project = _setup(client, continuity=True)
    pid = project["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls, fake_client.last_frames = [], []
    _rendered(client, app, pid)
    assert [c[4] for c in _videos(fake_client)] == [False, True, True]
    assert fake_client.last_frames[0] is None
    assert all(f and f[:8] == b"\x89PNG\r\n\x1a\n" for f in fake_client.last_frames[1:])
    # the newest checked clip is asked first (its boxes do not match: one box for two apples), then the
    # first clip's rig, already made, draws the rest
    assert [c[0] for c in fake_client.calls].count("boxes") == 2
    assert not [c for c in fake_client.calls if c[0] == "image"]  # no image model needed
    keys = settings.projects_dir / str(pid) / "keyframes"
    assert {p.name for p in keys.glob("scene_*_rig_*.png")} == {
        "scene_1_v1_rig_start.png", "scene_1_v1_rig_end.png", "scene_2_v1_rig_start.png", "scene_2_v1_rig_end.png"}
    # the third shot starts on the second one's drawn end, not on a frame of its clip
    assert (keys / "scene_2_v1_rig_start.png").read_bytes() == (keys / "scene_1_v1_rig_end.png").read_bytes()


@needs_ffmpeg
def test_rig_waits_for_a_clip_whose_boxes_match_its_count(app, client, fake_client, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, True, True)
    for scene, shot in zip(board["scenes"], _RIG_SHOTS):
        scene["visual_prompt"] = shot
    monkeypatch.setattr(fake_client, "storyboard", board)
    # two boxes: wrong for the first shot (one apple), right for the second (two)
    monkeypatch.setattr(fake_client, "boxes_reply", '{"objects": [[500, 100, 560, 250], [500, 300, 560, 450]]}')
    # first clip's end, second clip's end, the rig's full row, third clip's end
    _answers(fake_client, monkeypatch, '{"count":1}', '{"count":2}', '{"count":3}', '{"count":3}')
    project = _setup(client, continuity=True)
    client.post(f"/api/projects/{project['id']}/plan")
    _run_jobs(app)
    fake_client.last_frames = []
    _rendered(client, app, project["id"])
    assert fake_client.last_frames[:2] == [None, None]  # second shot: plain seeded clip, as before
    assert fake_client.last_frames[2][:8] == b"\x89PNG\r\n\x1a\n"


@needs_ffmpeg
def test_a_model_clip_with_uneven_frame_stamps_is_slowed_without_stutter(tmp_path):
    import subprocess
    import numpy as np
    src = tmp_path / "model.mp4"
    # 24 frames a second stamped on a 60 fps clock, 50 and 33 ms apart in turn (as models deliver)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=128x72:rate=24:duration=4",
                    "-vf", "setpts=(floor(N/2)*5/60+mod(N\\,2)*3/60)/TB", "-fps_mode", "passthrough",
                    "-video_track_timescale", "60", "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0",
                    "-pix_fmt", "yuv420p",
                    str(src)], check=True)
    assert media.frame_rate(src) == 24.0
    out = media.normalize_clip(src, tmp_path / "o.mp4", width=128, height=72, fps=24, seconds=4.2,
                               keep_audio=False, preset="ultrafast", retime=4.2)
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(out), "-vf", "format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, check=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, 72 * 128).astype(int)
    steps = np.abs(np.diff(frames, axis=0)).mean(axis=1)
    repeats = np.flatnonzero(steps < np.median(steps) * 0.3)
    # 5 % slower: in-between frames are blended, none repeated (seen live: 12 fps runs,
    # then a repeat every 8th frame); only the held tail at the very end may repeat
    assert all(i >= len(steps) - 3 for i in repeats)


@needs_ffmpeg
def test_seam_gap_reads_two_renders_of_one_detailed_picture_as_matching(tmp_path):
    import subprocess
    still = tmp_path / "a.mp4"
    other = tmp_path / "b.mp4"
    # the same fine pattern, shifted one pixel (a model re-rendering its seed)
    for path, shift in ((still, 0), (other, 1)):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"nullsrc=s=1280x720:d=0.5,geq=lum='128+120*sin((X+{shift})*1.3)*sin(Y*1.1)':cb=128:cr=128",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(path)], check=True)
    assert media.seam_gap(still, other) < media.SEAM_BREAK


@needs_ffmpeg
def test_still_tail_measures_the_held_end_frame_by_frame(tmp_path):
    import subprocess
    clip = tmp_path / "held.mp4"
    # moves for 1 s, then holds for 9 frames (0.375 s at 24 fps)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=black:s=128x72:r=24:d=1.375,geq=lum='128+100*sin((X+min(N,24)*6)/9)':cb=128:cr=128",
                    "-c:v", "libx264", "-preset", "ultrafast", "-qp", "0", "-pix_fmt", "yuv420p", str(clip)], check=True)
    assert media.still_tail(clip) == pytest.approx(9 / 24, abs=1.5 / 24)
    from app.engine import MIN_CUT_TAIL, trimmed_end
    assert trimmed_end(4.1, 4.1 - 0.35, 4.2, min_tail=MIN_CUT_TAIL) == pytest.approx(3.75)
    assert trimmed_end(4.1, 4.1 - 0.05, 4.2, min_tail=MIN_CUT_TAIL) is None  # a frame or two: keep it


_STEPS_SHOT = ("Table; the camera stays still. START: the tabletop is bare; a deep basket on a stool. ACTION: Rani takes "
               "one apple from the basket, places it at the left end. Then she takes one apple from the basket, places "
               "it right of the first. Then she takes one apple from the basket, places it right of the second. END: "
               "exactly three large red apples in a row on the table; a deep basket on a stool.")


def _song_steps(app, client, fake_client, monkeypatch):
    board = _bible_board(False)
    board["scenes"][0].update(visual_prompt=_STEPS_SHOT, duration=10)
    monkeypatch.setattr(fake_client, "storyboard", board)
    login(client)
    profile = client.post("/api/profiles", json={
        "name": "router", "base_url": "https://ai.example.com", "api_key": "sk-test", "chat_model": "kimi",
        "video_model": "dreamina/seedance-2.0-mini", "tts_model": "edge-tts", "clip_seconds": 30}).json()
    pid = client.post("/api/projects", json={
        "prompt": "Berhitung apel", "preset": "tiktok", "target_seconds": 10, "profile_id": profile["id"],
        "options": {"continuity": True, "music_style": "song", "music_mode": "external",
                    "lyrics": "[0:00] satu apel\n[0:03] dua apel\n[0:06] tiga apel\n[0:09] "}}).json()["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    return pid


@needs_ffmpeg
def test_two_objects_placed_at_once_mid_clip_bill_one_retake(app, client, fake_client, monkeypatch):
    pid = _song_steps(app, client, fake_client, monkeypatch)
    # end, then halfway between the placings and just before the next (1.5 and 2.5 s: one apple, 4.5 and
    # 5.5 s: two); the retake gets it right
    _answers(fake_client, monkeypatch, '{"count":3,"visible":{"basket":true}}', '{"count":2}', '{"count":2}',
             '{"count":2}', '{"count":2}',
             '{"count":3,"visible":{"basket":true}}', '{"count":1}', '{"count":1}', '{"count":2}', '{"count":2}')
    scene = _rendered(client, app, pid)["scenes"][0]
    videos = _videos(fake_client)
    assert len(videos) == 2 and videos[0][2] == 11  # the song part, within Dreamina's 4-15 s
    assert planner.ONE_AT_A_TIME in videos[0][1]
    assert scene["clip_file"].endswith("_retake.mp4") and not scene["clip_error"]


@needs_ffmpeg
def test_a_count_still_wrong_mid_clip_is_noted_apart_from_the_end(app, client, fake_client, monkeypatch):
    pid = _song_steps(app, client, fake_client, monkeypatch)
    ok_end = '{"count":3,"visible":{"basket":true}}'
    # every take: the end is right, the first placing came early (two apples at 1.5 and 2.5 s)
    _answers(fake_client, monkeypatch, *[ok_end, '{"count":2}', '{"count":2}', '{"count":2}', '{"count":2}']
             * app_engine.MAX_TAKES)
    scene = _rendered(client, app, pid)["scenes"][0]
    assert len(_videos(fake_client)) == app_engine.MAX_TAKES  # a placing out of time is retaken too
    assert scene["clip_file"] == "clips/scene_0_v1.mp4"
    assert scene["clip_error"] == "Tengah clip: detik 1.5: apples 2, seharusnya 1, detik 2.5: apples 2, seharusnya 1"
    assert planner.count_right(scene["clip_error"])  # its end can still teach the rig


@needs_ffmpeg
def test_a_shot_placing_several_starts_on_the_previous_clip_and_gets_no_drawn_end(
        app, client, fake_client, monkeypatch, settings):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, True)
    board["scenes"][0]["visual_prompt"] = _RIG_SHOTS[0]
    board["scenes"][1]["visual_prompt"] = (
        "Table; the camera stays still. START: exactly one large red apple on the table; a deep basket on a stool. "
        "ACTION: Rani takes one apple from the basket, places it right of the first. Then she takes one apple from "
        "the basket, places it right of the second. END: exactly three large red apples in a row on the table; a "
        "deep basket on a stool.")
    monkeypatch.setattr(fake_client, "storyboard", board)
    monkeypatch.setattr(fake_client, "boxes_reply", '{"objects": [[500, 100, 560, 250]], "surface": null}')
    _answers(fake_client, monkeypatch, '{"count":1}', '{"count":3}', '{"count":3}')  # end 1, rig row, end 2
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls, fake_client.last_frames = [], []
    _rendered(client, app, pid)
    assert fake_client.last_frames == [None, None]  # no drawn end to drag the row into
    keys = settings.projects_dir / str(pid) / "keyframes"
    assert (keys / "scene_1_v1_rig_start.png").exists() and not (keys / "scene_1_v1_rig_end.png").exists()
    assert planner.ONE_AT_A_TIME in _videos(fake_client)[1][1]


@needs_ffmpeg
def test_a_row_still_wrong_after_max_takes_stops_the_render_before_the_next_shot(app, client, fake_client, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, True)
    board["scenes"][0]["visual_prompt"] = _RIG_SHOTS[1]
    board["scenes"][1]["visual_prompt"] = _RIG_SHOTS[2]
    monkeypatch.setattr(fake_client, "storyboard", board)
    assert app_engine.MAX_TAKES == 4
    _answers(fake_client, monkeypatch, *['{"count":3}'] * app_engine.MAX_TAKES)
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "failed"
    assert f"jumlah masih salah setelah {app_engine.MAX_TAKES} take" in detail["jobs"][0]["message"]
    assert len(_videos(fake_client)) == app_engine.MAX_TAKES  # never more than MAX_TAKES, next shot never billed
    first, second = detail["scenes"]
    assert first["clip_status"] == "done" and "apples 3, seharusnya 2" in first["clip_error"]
    assert second["clip_status"] != "done"
    assert len(list((app.state.services.settings.projects_dir / str(pid) / "clips").glob("scene_0_*.mp4"))) == 1


@needs_ffmpeg
def test_what_the_basket_holds_wrong_is_retaken_until_it_is_right(app, client, fake_client, monkeypatch):
    board = _bible_board(False)
    board["scenes"][0]["visual_prompt"] = (
        "Table. START: exactly one large red apple on the table; exactly four large red apples in a low open woven "
        "basket beside the table. ACTION: takes one apple from the basket, places it right of the first. END: exactly "
        "two large red apples in a row on the table; exactly three large red apples in a low open woven basket "
        "beside the table.")
    monkeypatch.setattr(fake_client, "storyboard", board)
    _answers(fake_client, monkeypatch, '{"count":2,"visible":{"basket":true},"held":{"basket":4}}',
             '{"count":2,"visible":{"basket":true},"held":{"basket":3}}')
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    scene = _rendered(client, app, pid)["scenes"][0]
    assert len(_videos(fake_client)) == 2
    assert scene["clip_file"].endswith("_retake.mp4") and not scene["clip_error"]
    assert "4 apples in basket instead of 3" in _videos(fake_client)[1][1]


@needs_ffmpeg
def test_container_only_mismatch_is_capped_at_one_retake(app, client, fake_client, monkeypatch):
    board = _bible_board(False)
    board["scenes"][0]["visual_prompt"] = (
        "Table. START: bare table; exactly ten large red balls in a low open woven basket beside the table. "
        "ACTION: smiles and gestures toward the basket without touching the balls. "
        "END: bare table; exactly ten large red balls remain in the low open woven basket beside the table."
    )
    monkeypatch.setattr(fake_client, "storyboard", board)
    _answers(fake_client, monkeypatch, *['{"visible":{"basket":true},"held":{"basket":7}}'] * app_engine.MAX_TAKES)
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    scene = _rendered(client, app, pid)["scenes"][0]
    assert len(_videos(fake_client)) == app_engine.NON_BLOCKING_MAX_TAKES
    assert scene["clip_status"] == "done" and "balls in basket 7, seharusnya 10" in scene["clip_error"]


@needs_ffmpeg
def test_keyframe_stops_early_after_consecutive_provider_timeouts(app, client, fake_client, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    one, two = '{"count":1,"visible":{"basket":true}}', '{"count":2,"visible":{"basket":true}}'
    pid = _keyframe_project(app, client, fake_client, monkeypatch, one, two)

    def fail_image(self, *args, **kwargs):
        fake_client.calls.append(("image", "fail"))
        raise ProviderError("timeout", status=524, retryable=True)

    monkeypatch.setattr(fake_client, "generate_image", fail_image)
    monkeypatch.setattr(fake_client, "edit_image", fail_image)
    fake_client.calls = []
    _rendered(client, app, pid)
    # 2 consecutive 524s for start keyframe + 2 consecutive 524s for end keyframe (never 10 each)
    assert len([c for c in fake_client.calls if c[0] == "image"]) == app_engine.KEYFRAME_PROVIDER_FAILS * 2


@needs_ffmpeg
def test_an_unanswered_end_check_falls_back_to_the_row_count(app, client, fake_client, monkeypatch):
    _basket_board(fake_client, monkeypatch)
    timeout = ProviderError("timeout", status=524)
    # full question unanswered three times; the row alone is: three where two belong -> one retake
    _answers(fake_client, monkeypatch, timeout, timeout, timeout, '{"count":3}',
             '{"count":2,"visible":{"basket":true}}')
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    scene = _rendered(client, app, pid)["scenes"][0]
    assert len(_videos(fake_client)) == 2
    assert scene["clip_file"].endswith("_retake.mp4") and not scene["clip_error"]


@needs_ffmpeg
def test_a_counting_clip_nobody_could_check_stops_before_the_shot_it_seeds(app, client, fake_client, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, True)
    board["scenes"][0]["visual_prompt"] = _RIG_SHOTS[1]
    board["scenes"][1]["visual_prompt"] = _RIG_SHOTS[2]
    monkeypatch.setattr(fake_client, "storyboard", board)
    _answers(fake_client, monkeypatch, *[ProviderError("timeout", status=524)] * 6)
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "failed" and "belum bisa dicek" in detail["jobs"][0]["message"]
    assert len(_videos(fake_client)) == 1  # nothing billed on a count nobody saw
    assert detail["scenes"][0]["clip_error"] == app_engine.UNCHECKED_NOTE


@needs_ffmpeg
def test_a_basket_count_nobody_could_check_stops_before_the_shot_it_seeds(app, client, fake_client, monkeypatch):
    # seen live (project 19): the first shot only promised "ten balls in the basket", the
    # vision model never answered, and every later shot started from that unknown basket
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, True)
    board["scenes"][0]["visual_prompt"] = (
        "Table; the camera stays still. START: the tabletop is bare; exactly ten large red apples lie in a deep "
        "basket on a stool. ACTION: the children look at the basket. END: the tabletop is bare; exactly ten large "
        "red apples lie in one layer in a deep basket on a stool.")
    board["scenes"][1]["visual_prompt"] = _RIG_SHOTS[1]
    monkeypatch.setattr(fake_client, "storyboard", board)
    _answers(fake_client, monkeypatch, *[ProviderError("timeout", status=524)] * 6)
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "failed" and "belum bisa dicek" in detail["jobs"][0]["message"]
    assert len(_videos(fake_client)) == 1  # the seeded shot is never billed
    assert detail["scenes"][0]["clip_error"] == app_engine.UNCHECKED_NOTE


def test_a_fixed_length_video_model_is_always_asked_for_its_length(settings):
    # seen live (muse): 9, 6, 6, 9 and 10 s asked, every clip came back 10 s
    from app.engine import Engine
    from app.security import SecretBox
    scene = {"id": 1, "idx": 0, "duration": 6.0}
    repo = type("Repo", (), {"scenes": staticmethod(lambda project_id: [scene])})()
    engine = Engine(settings, repo, SecretBox(settings.secret_key))
    project = {"id": 1, "options": {}}  # no song: the planned duration is the slot
    assert engine._clip_seconds(project, {"video_model": "muse/muse-web-video", "clip_seconds": 10}, scene, None) == 10
    assert engine._clip_seconds(project, {"video_model": "other", "clip_seconds": 10}, scene, None) == 6


def _song_project(client, app, settings, seconds: int):
    """A planned song project (target 10 s) with an uploaded song of ``seconds``."""
    import subprocess
    pid = _setup(client)["id"]
    client.post(f"/api/projects/{pid}/song", json={"hint": ""})
    song = settings.data_dir / "song.mp3"
    song.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=440:duration={seconds}", str(song)], check=True)
    client.post(f"/api/projects/{pid}/music", files={"file": ("song.mp3", song.read_bytes(), "audio/mpeg")})
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    return pid


@needs_ffmpeg
def test_detail_tells_when_the_song_is_far_from_the_target(app, client, fake_client, settings):
    # seen live (project 19): a 60 s target kept the 44 s song of the old 42 s target, silently
    pid = _song_project(client, app, settings, 16)
    detail = client.get(f"/api/projects/{pid}").json()
    assert 15.5 <= detail["song_seconds"] <= 16.5 and detail["song_off_target"]
    client.patch(f"/api/projects/{pid}", json={"target_seconds": 16})
    assert not client.get(f"/api/projects/{pid}").json()["song_off_target"]


@needs_ffmpeg
def test_rebuild_with_a_new_song_writes_lyrics_and_waits_for_the_song(app, client, fake_client, settings):
    pid = _song_project(client, app, settings, 16)
    root = settings.projects_dir / str(pid)
    assert client.get(f"/api/projects/{pid}").json()["scenes"]
    res = client.post(f"/api/projects/{pid}/plan", json={"reset": True, "backup": True, "rewrite_song": True})
    assert res.status_code == 200 and res.json()["song_rewritten"]
    detail = res.json()
    assert detail["scenes"] == [] and detail["status"] == "draft" and detail["active_job"] is None
    assert detail["options"]["music_file"] == "" and not list(root.glob("music.*"))
    assert "Kucing kecil terbang tinggi" in detail["options"]["lyrics"]
    assert detail["song_seconds"] is None
    assert [b["label"] for b in client.get(f"/api/projects/{pid}/backups").json()] == ["Sebelum tulis ulang lagu"]


@needs_ffmpeg
def test_rebuild_with_a_new_song_clears_nothing_when_the_lyrics_fail(app, client, fake_client, settings,
                                                                     monkeypatch):
    pid = _song_project(client, app, settings, 16)
    before = client.get(f"/api/projects/{pid}").json()
    monkeypatch.setattr(planner, "song_from_idea", lambda *a, **k: (_ for _ in ()).throw(
        ProviderError("busy", status=503)))
    res = client.post(f"/api/projects/{pid}/plan", json={"reset": True, "rewrite_song": True})
    assert res.status_code == 502
    after = client.get(f"/api/projects/{pid}").json()
    assert len(after["scenes"]) == len(before["scenes"]) and after["options"]["music_file"] == "music.mp3"


def test_rebuild_with_a_new_song_needs_song_mode(app, client, fake_client):
    pid = _setup(client)["id"]
    res = client.post(f"/api/projects/{pid}/plan", json={"reset": True, "rewrite_song": True})
    assert res.status_code == 400


@needs_ffmpeg
def test_a_full_clear_drops_the_song_without_a_backup(app, client, fake_client, settings):
    # a rebuild that starts over with a new song does not have to keep a backup
    pid = _song_project(client, app, settings, 16)
    res = client.post(f"/api/projects/{pid}/plan", json={"reset": True, "backup": False, "rewrite_song": True})
    assert res.status_code == 200 and res.json()["scenes"] == [] and res.json()["options"]["music_file"] == ""
    assert not list((settings.projects_dir / str(pid)).glob("music.*"))
    assert client.get(f"/api/projects/{pid}/backups").json() == []


def _upload_song(client, settings, pid: int, seconds: int):
    import subprocess
    song = settings.data_dir / "new-song.mp3"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"sine=frequency=330:duration={seconds}", str(song)], check=True)
    return client.post(f"/api/projects/{pid}/music", files={"file": ("new.mp3", song.read_bytes(), "audio/mpeg")})


@needs_ffmpeg
def test_the_new_song_builds_the_storyboard_by_itself(app, client, fake_client, settings):
    # a rebuild always ends with a storyboard: with a new song it waits for the song, then plans
    pid = _song_project(client, app, settings, 16)
    client.post(f"/api/projects/{pid}/plan", json={"reset": True, "rewrite_song": True})
    res = _upload_song(client, settings, pid, 10).json()
    assert res["plan_started"] and res["active_job"]["kind"] == "plan"
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["scenes"] and detail["status"] == "planned" and not detail["options"]["plan_after_song"]
    # a later upload (a fixed take of the same song) leaves the storyboard alone
    assert not _upload_song(client, settings, pid, 10).json()["plan_started"]


@needs_ffmpeg
def test_planning_by_hand_cancels_the_plan_after_the_song(app, client, fake_client, settings):
    pid = _song_project(client, app, settings, 16)
    client.post(f"/api/projects/{pid}/plan", json={"reset": True, "rewrite_song": True})
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    assert not client.get(f"/api/projects/{pid}").json()["options"]["plan_after_song"]
    assert not _upload_song(client, settings, pid, 10).json()["plan_started"]


# ── songs made by the router's music model ─────────────────────────────
def _auto_song_project(client, music_model="lyria-3.5", **options):
    """A song project whose profile has a music model; no lyrics, no song, no scenes yet."""
    login(client)
    profile = client.post("/api/profiles", json={
        "name": "router", "base_url": "https://ai.example.com", "api_key": "sk-test", "chat_model": "kimi",
        "video_model": "seedance-2.5", "tts_model": "edge-tts", "music_model": music_model, "clip_seconds": 5}).json()
    assert profile["music_model"] == music_model
    return client.post("/api/projects", json={
        "prompt": "Kucing astronot ke bulan", "preset": "tiktok", "target_seconds": 10, "profile_id": profile["id"],
        "options": {"music_style": "song", "music_mode": "generate", **options}}).json()["id"]


@needs_ffmpeg
def test_auto_music_writes_lyrics_makes_the_song_then_plans_to_it(app, client, fake_client, settings):
    pid = _auto_song_project(client)
    detail = client.post(f"/api/projects/{pid}/music-generate").json()
    assert detail["active_job"]["kind"] == "music" and detail["music_model"] == "lyria-3.5"
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    opts = detail["options"]
    assert opts["music_file"] == "music.mp3" and opts["music_mode"] == "generate"
    assert "Kucing kecil terbang tinggi" in opts["lyrics"]          # written by the chat model first
    music = [c for c in fake_client.calls if c[0] == "music"]
    assert len(music) == 1 and music[0][1] == "lyria-3.5" and "Kucing kecil" in music[0][3] and not music[0][4]
    assert 7.5 <= detail["song_seconds"] <= 8.5
    kinds = [j["kind"] for j in detail["jobs"]]
    assert kinds[:2] == ["plan", "music"] and detail["scenes"]       # planned after, to the real song
    assert not list((settings.projects_dir / str(pid) / "tmp").glob("music_*"))


@needs_ffmpeg
def test_auto_music_resumes_the_router_job_instead_of_paying_twice(app, client, fake_client):
    pid = _auto_song_project(client)
    client.post(f"/api/projects/{pid}/music-generate")
    svc = app.state.services
    job = svc.repo.active_job(pid)
    # a restart while the router was still making it: the job keeps the router's id
    svc.repo.update_job(job["id"], payload_json=json.dumps({"provider_job_id": "mj-9", "music_model": "lyria-3.5",
                                                            "submitting": True}))
    _run_jobs(app)
    assert ("music_wait", "mj-9") in fake_client.calls and not [c for c in fake_client.calls if c[0] == "music"]
    assert client.get(f"/api/projects/{pid}").json()["options"]["music_file"] == "music.mp3"


@needs_ffmpeg
def test_a_lost_submit_is_reported_not_sent_again(app, client, fake_client):
    pid = _auto_song_project(client)
    client.post(f"/api/projects/{pid}/music-generate")
    svc = app.state.services
    job = svc.repo.active_job(pid)
    svc.repo.update_job(job["id"], payload_json=json.dumps({"submitting": True, "music_model": "lyria-3.5"}))
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "failed" and "mungkin tetap dibuat" in detail["jobs"][0]["message"]
    assert not [c for c in fake_client.calls if c[0] in ("music", "music_wait")]


@needs_ffmpeg
def test_a_canceled_wait_picks_up_the_same_router_job(app, client, fake_client):
    pid = _auto_song_project(client)
    client.post(f"/api/projects/{pid}/music-generate")
    svc = app.state.services
    job = svc.repo.active_job(pid)
    svc.repo.update_job(job["id"], status="canceled",
                        payload_json=json.dumps({"provider_job_id": "mj-5", "music_model": "lyria-3.5"}))
    client.post(f"/api/projects/{pid}/music-generate")
    _run_jobs(app)
    assert ("music_wait", "mj-5") in fake_client.calls and not [c for c in fake_client.calls if c[0] == "music"]


@needs_ffmpeg
def test_a_bad_song_leaves_the_project_as_it_was(app, client, fake_client, settings):
    pid = _auto_song_project(client)
    fake_client.song_bytes = b"<html>quota exceeded</html>"
    client.post(f"/api/projects/{pid}/music-generate")
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "failed" and "tidak bisa dipakai" in detail["jobs"][0]["message"]
    assert detail["options"]["music_file"] in ("", None) and detail["options"]["lyrics"]  # lyrics kept for manual
    root = settings.projects_dir / str(pid)
    assert not list(root.glob("music.*")) and not list((root / "tmp").glob("music_*"))
    fake_client.song_bytes = b"x" * (30 * 1024 * 1024 + 1)
    client.post(f"/api/projects/{pid}/music-generate")
    _run_jobs(app)
    assert "terlalu besar" in client.get(f"/api/projects/{pid}").json()["jobs"][0]["message"]


def test_auto_music_needs_a_model_the_router_still_has(app, client, fake_client):
    pid = _auto_song_project(client, music_model="")
    res = client.post(f"/api/projects/{pid}/music-generate")
    assert res.status_code == 400 and "model musik" in res.json()["error"]
    pid = _auto_song_project(client, music_model="lyria-gone")
    res = client.post(f"/api/projects/{pid}/music-generate")
    assert res.status_code == 400 and "tidak tersedia di router" in res.json()["error"]
    assert client.get(f"/api/projects/{pid}").json()["active_job"] is None


@needs_ffmpeg
def test_rebuild_with_a_new_song_in_auto_mode_makes_the_song_too(app, client, fake_client, settings):
    pid = _song_project(client, app, settings, 16)
    profile_id = client.get(f"/api/projects/{pid}").json()["profile_id"]
    client.patch(f"/api/profiles/{profile_id}", json={"music_model": "lyria-3.5"})
    client.patch(f"/api/projects/{pid}", json={"options": {"music_mode": "generate"}})
    res = client.post(f"/api/projects/{pid}/plan", json={"reset": True, "rewrite_song": True}).json()
    assert res["music_started"] and res["active_job"]["kind"] == "music" and not res["options"]["plan_after_song"]
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["options"]["music_file"] == "music.mp3" and detail["scenes"]
    assert [j["kind"] for j in detail["jobs"]][:2] == ["plan", "music"]


@needs_ffmpeg
def test_plan_in_auto_song_mode_builds_song_and_storyboard(app, client, fake_client):
    pid = _auto_song_project(client)
    res = client.post(f"/api/projects/{pid}/plan").json()
    assert res["kind"] == "music" and res["music_started"] is True
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["options"]["music_file"] == "music.mp3"
    assert "Kucing kecil terbang tinggi" in detail["options"]["lyrics"]
    assert detail["scenes"]
    assert [j["kind"] for j in detail["jobs"]][:2] == ["plan", "music"]


@needs_ffmpeg
def test_plan_in_auto_instrumental_mode_builds_storyboard_and_backsound(app, client, fake_client):
    pid = _auto_song_project(client, music_style="instrumental")
    res = client.post(f"/api/projects/{pid}/plan").json()
    assert res["kind"] == "plan"
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["scenes"]
    assert detail["options"]["music_file"] == "music.mp3"
    assert [j["kind"] for j in detail["jobs"]][:2] == ["music", "plan"]
    music = [c for c in fake_client.calls if c[0] == "music"]
    assert len(music) == 1 and music[0][1] == "lyria-3.5" and music[0][4] is True


# ── deleting a project ─────────────────────────────────────────────────
@needs_ffmpeg
def test_deleting_a_project_removes_everything(app, client, fake_client, settings):
    pid = _song_project(client, app, settings, 16)
    client.post(f"/api/projects/{pid}/backups", json={"label": "x"})
    root = settings.projects_dir / str(pid)
    assert root.exists() and list(root.glob("music.*"))
    res = client.delete(f"/api/projects/{pid}")
    assert res.status_code == 200 and res.json()["ok"]
    assert not root.exists()
    db = app.state.services.repo.db
    for table in ("projects", "scenes", "jobs"):
        key = "id" if table == "projects" else "project_id"
        assert db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE {key} = ?", (pid,))["n"] == 0
    assert client.get(f"/api/projects/{pid}").status_code == 404
    assert pid not in [p["id"] for p in client.get("/api/projects").json()]


@needs_ffmpeg
def test_a_project_can_be_deleted_while_its_job_runs(app, client, fake_client, settings):
    from app import engine as app_engine
    pid = _setup(client)["id"]
    client.post(f"/api/projects/{pid}/plan")
    svc = app.state.services
    job = svc.repo.active_job(pid)
    svc.repo.update_job(job["id"], status="running")
    res = client.delete(f"/api/projects/{pid}")
    assert res.status_code == 200 and res.json()["jobs_stopped"] == 1
    # the job thread notices at its next step and stops instead of writing on
    with pytest.raises(app_engine.JobCanceled):
        svc.engine._progress(job, 0.5, "x")


def test_a_project_of_someone_else_cannot_be_deleted(app, client, fake_client):
    pid = _setup(client)["id"]
    assert client.post("/api/users", json={"username": "budi", "password": "budi-pass-123"}).status_code == 200
    other = type(client)(app)
    login(other, "budi", "budi-pass-123")
    assert other.delete(f"/api/projects/{pid}").status_code == 404
    assert client.get(f"/api/projects/{pid}").status_code == 200


@needs_ffmpeg
def test_a_retake_is_told_what_the_last_take_got_wrong(app, client, fake_client, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, True)
    board["scenes"][0]["visual_prompt"] = _RIG_SHOTS[1]
    board["scenes"][1]["visual_prompt"] = _RIG_SHOTS[2]
    monkeypatch.setattr(fake_client, "storyboard", board)
    _answers(fake_client, monkeypatch, '{"count":3}', '{"count":4}', '{"count":3}')
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    first, second, third = (c[1] for c in _videos(fake_client)[:3])
    assert "A previous take of this shot went wrong" not in first
    assert "A previous take of this shot went wrong (3 apples instead of 2)." in second
    assert "1 too many" in second and "At the last frame exactly two apples lie in the row" in second
    assert "(4 apples instead of 2). Earlier takes: 3 apples instead of 2." in third
    assert _RIG_SHOTS[1].split(" START:")[0] in third  # the shot itself is still sent as written


@needs_ffmpeg
def test_resume_remakes_a_wrong_scene_the_next_one_starts_from(app, client, fake_client, monkeypatch):
    # seen live (project 19): the render stopped on "balls 5, seharusnya 4", Resume skipped the finished
    # scene and the next shot started from the wrong count
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    monkeypatch.setattr(app_engine, "MAX_TAKES", 3)  # the limit is not what this test is about
    board = _bible_board(False, True)
    board["scenes"][0]["visual_prompt"] = _RIG_SHOTS[1]
    board["scenes"][1]["visual_prompt"] = _RIG_SHOTS[2]
    monkeypatch.setattr(fake_client, "storyboard", board)
    _answers(fake_client, monkeypatch, *(['{"count":3}'] * 3 + ['{"count":2}'] + ['{"count":3}'] * 4))
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    assert "jumlah masih salah" in client.get(f"/api/projects/{pid}").json()["jobs"][0]["message"]
    estimate = client.post(f"/api/projects/{pid}/render", json={}).json()["estimate"]
    assert estimate["redo_idx"] == [0] and estimate["pending_idx"] == [0, 1] and estimate["clips_to_generate"] == 2
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    remade = _videos(fake_client)[0][1]
    assert "A previous take of this shot went wrong (3 apples instead of 2)." in remade
    first = client.get(f"/api/projects/{pid}").json()["scenes"][0]
    assert first["version"] == 2 and first["clip_status"] == "done"


@needs_ffmpeg
def test_a_redrawn_keyframe_is_told_what_the_last_drawing_got_wrong(app, client, fake_client, monkeypatch):
    # seen live (project 19): the first frame was redrawn with the same prompt: 9, then 8 balls for 10
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    one, two = '{"count":1,"visible":{"basket":true}}', '{"count":2,"visible":{"basket":true}}'
    wrong = '{"count":3,"visible":{"basket":true}}'
    pid = _keyframe_project(app, client, fake_client, monkeypatch, one, one, wrong, '{"count":4,"visible":'
                            '{"basket":false}}', two, two)
    fake_client.calls = []
    _rendered(client, app, pid)
    edits = [c[2] for c in fake_client.calls if c[0] == "image" and c[1] == "edit"]
    assert len(edits) == 3
    assert "A previous drawing" not in edits[0]
    assert "A previous drawing of this frame was wrong (3 apples instead of 2)." in edits[1]
    assert "exactly two apples lying in the row (the last drawing had 3)" in edits[1]
    assert "(4 apples instead of 2; no basket in view)" in edits[2] and "the basket fully in view" in edits[2]


@needs_ffmpeg
def test_regenerate_only_makes_that_scene_and_stops(app, client, fake_client, monkeypatch, settings):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    pid = _planned_chain(app, client, fake_client, monkeypatch, False, True, True, False)
    _rendered(client, app, pid)
    final = settings.projects_dir / str(pid) / "final.mp4"
    before = final.stat().st_mtime_ns
    repo = app.state.services.repo
    fourth = next(s for s in repo.scenes(pid) if s["idx"] == 3)
    repo.bump_scene(pid, 3)  # an unfinished scene that is not built on scene 2
    fake_client.calls = []
    res = client.post(f"/api/projects/{pid}/scenes/1/regenerate", json={"only": True})
    assert res.status_code == 200 and res.json()["payload"]["only"] is True
    _run_jobs(app)
    prompts = [v[1] for v in _videos(fake_client)]
    assert len(prompts) == 1 and "shot 1" in prompts[0]           # scene 2 alone
    scenes = {s["idx"]: s for s in client.get(f"/api/projects/{pid}").json()["scenes"]}
    assert scenes[1]["clip_status"] == "done" and scenes[1]["version"] == 2
    assert scenes[2]["clip_status"] == "pending" and scenes[2]["version"] == 2  # built on it: waits for a render
    assert scenes[3]["clip_status"] == "pending"                                # untouched
    assert final.stat().st_mtime_ns == before and not [c for c in fake_client.calls if c[0] == "tts"]
    assert client.get(f"/api/projects/{pid}").json()["jobs"][0]["status"] == "succeeded"
    # a render afterwards makes the rest
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    assert len(_videos(fake_client)) == 2 and final.stat().st_mtime_ns != before


@needs_ffmpeg
def test_regenerate_without_only_still_goes_on_with_every_unfinished_scene(app, client, fake_client, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    pid = _planned_chain(app, client, fake_client, monkeypatch, False, True, True, False)
    _rendered(client, app, pid)
    app.state.services.repo.bump_scene(pid, 3)
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/scenes/1/regenerate", json={"only": False})
    _run_jobs(app)
    assert len(_videos(fake_client)) == 3  # scene 2, scene 3 built on it, and the unfinished scene 4


@needs_ffmpeg
def test_retakes_stop_as_soon_as_a_take_ends_right(app, client, fake_client, monkeypatch):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, True)
    board["scenes"][0]["visual_prompt"] = _RIG_SHOTS[1]
    board["scenes"][1]["visual_prompt"] = _RIG_SHOTS[2]
    monkeypatch.setattr(fake_client, "storyboard", board)
    # two wrong takes, the third ends right (before MAX_TAKES = 4), then the next shot ends right at once
    _answers(fake_client, monkeypatch, *['{"count":3}'] * 2, '{"count":2}', '{"count":3}')
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded", detail["jobs"][0]["message"]
    assert len(_videos(fake_client)) == 4  # three takes of scene 1, one of scene 2
    first = detail["scenes"][0]
    assert first["clip_file"].endswith("_retake2.mp4") and first["clip_attempts"] == 3 and not first["clip_error"]


@needs_ffmpeg
def test_a_song_timed_counting_shot_uses_the_compact_prompt_and_the_next_one_starts_from_the_hug(
        app, client, fake_client, monkeypatch, settings):
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    step = ("Table; the camera stays still. START: Rani stands behind the table; Dita stands behind its left half; exactly {a} large red apples in a "
            "row on the table; exactly {b} large red apples in a low open basket on a stool. ACTION: Rani takes one "
            "apple from the basket, places it directly to the left of the {n}. END: exactly {c} large red apples in "
            "a row on the table; exactly {d} large red apples in a low open basket on a stool.")
    board = _bible_board(False, True, True)
    board["bible"]["character"] = "Rani: a teacher. Dita: a girl."
    still = ("Rani stands behind the table; Dita stands behind its left half; exactly one large red apple in a row "
             "on the table; exactly four large red apples in a low open basket on a stool.")
    board["scenes"][0]["visual_prompt"] = (f"Table; the camera stays still. START: {still} ACTION: Rani and Dita "
                                           f"smile. END: {still}")
    board["scenes"][1]["visual_prompt"] = step.format(a=1, b=4, n="first", c=2, d=3)
    board["scenes"][2]["visual_prompt"] = step.format(a=2, b=3, n="second", c=3, d=2)
    for s in board["scenes"]:
        s["duration"] = 4
    monkeypatch.setattr(fake_client, "storyboard", board)
    monkeypatch.setattr(app_engine.Engine, "_retake_broken", lambda *a, **k: None)  # the prompts are the point
    login(client)
    profile = client.post("/api/profiles", json={
        "name": "router", "base_url": "https://ai.example.com", "api_key": "sk-test", "chat_model": "kimi",
        "video_model": "seedance-2.5", "tts_model": "edge-tts", "clip_seconds": 5}).json()
    pid = client.post("/api/projects", json={
        "prompt": "Berhitung apel", "preset": "tiktok", "target_seconds": 12, "profile_id": profile["id"],
        "options": {"continuity": True, "music_style": "song", "music_mode": "external", "music_prompt": "song",
                    "lyrics": "[0:01] Satu apel\n[0:06] Dua apel\n[0:10] Tiga apel\n[0:12] "}}).json()["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    prompts = [v[1] for v in _videos(fake_client)]
    assert len(prompts) == 3, prompts
    assert "Timeline of this clip" in prompts[0] or "Shot:" in prompts[0]  # the first shot is no counting step
    assert prompts[1].startswith("3D. One continuous") and '"Dua" at second' in prompts[1]
    assert "clasps both hands together at waist height" in prompts[1] and "kneels beside" not in prompts[1] and "Shot:" not in prompts[1]
    assert "The first frame shows: exactly 2 large red apples" in prompts[2] and "lets go, stands up" not in prompts[2]
    clips = settings.projects_dir / str(pid) / "clips"
    sent = json.loads((clips / "scene_1_v1.mp4.json").read_text())
    assert sent["compact"] and sent["prompt"] == prompts[1]


@needs_ffmpeg
def test_a_failing_vision_model_falls_back_to_the_next_one(app, client, fake_client, monkeypatch):
    # seen live (project 19): one vision model failed 115 checks with 404/500/403 while another answered
    _basket_board(fake_client, monkeypatch)
    seen = []
    plain = fake_client.chat

    def chat(self, model, messages, temperature=0.7, max_tokens=4096):
        if isinstance(messages[-1]["content"], list):
            seen.append(model)
            if model == "eye-broken":
                raise ProviderError("not found", status=404)
            return '{"count":2,"visible":{"basket":true}}'
        return plain(self, model, messages, temperature, max_tokens)

    monkeypatch.setattr(fake_client, "chat", chat)
    project = _setup(client, continuity=True)
    res = client.patch(f"/api/profiles/{project['profile_id']}",
                       json={"vision_model": "eye-broken", "vision_fallbacks": " eye-good , eye-broken,eye-good "})
    assert res.json()["vision_fallbacks"] == "eye-good,eye-broken"
    client.post(f"/api/projects/{project['id']}/plan")
    _run_jobs(app)
    scene = _rendered(client, app, project["id"])["scenes"][0]
    assert seen[:2] == ["eye-broken", "eye-good"]       # the vision model first, then its fallback
    assert "eye-broken" not in seen[2:]                   # the model that answered goes first after that
    assert scene["clip_status"] == "done" and not scene["clip_error"]
    too_many = client.patch(f"/api/profiles/{project['profile_id']}", json={"vision_fallbacks": "a,b,c,d,e"})
    assert too_many.status_code == 422


@needs_ffmpeg
def test_a_provider_failure_on_a_retake_is_asked_again_not_the_end_of_retakes(app, client, fake_client, monkeypatch):
    # seen live (project 19): one muse 504 on the first retake ended every retake, "after 1 take"
    monkeypatch.setattr(media, "seam_gap", lambda prev, nxt: 0.0)
    board = _bible_board(False, True)
    board["scenes"][0]["visual_prompt"] = _RIG_SHOTS[1]
    board["scenes"][1]["visual_prompt"] = _RIG_SHOTS[2]
    monkeypatch.setattr(fake_client, "storyboard", board)
    _answers(fake_client, monkeypatch, '{"count":3}', '{"count":2}', '{"count":3}')
    pid = _setup(client, continuity=True)["id"]
    client.post(f"/api/projects/{pid}/plan")
    _run_jobs(app)
    real = fake_client.generate_video
    state = {"n": 0}

    def flaky(self, *a, **k):
        state["n"] += 1
        if state["n"] == 2:  # the first retake request fails once
            raise ProviderError("muse timeout", status=504, retryable=True)
        return real(self, *a, **k)

    monkeypatch.setattr(fake_client, "generate_video", flaky)
    fake_client.calls = []
    client.post(f"/api/projects/{pid}/render", json={"confirm": True})
    _run_jobs(app)
    detail = client.get(f"/api/projects/{pid}").json()
    assert detail["jobs"][0]["status"] == "succeeded", detail["jobs"][0]["message"]
    assert detail["scenes"][0]["clip_file"].endswith("_retake.mp4") and not detail["scenes"][0]["clip_error"]


@needs_ffmpeg
def test_a_still_image_saved_as_a_clip_is_not_a_video(tmp_path):
    # seen live (project 24): the router sent a WebP still for three clips; it froze the final video
    import subprocess
    still = tmp_path / "scene_8_v1.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=64x36", "-frames:v", "1",
                    "-f", "webp", str(still)], check=True)
    assert media.duration(still) == 0.0  # what let it through before
    with pytest.raises(media.MediaError, match="bukan video"):
        media.video_seconds(still)
    clip = tmp_path / "real.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=64x36:d=2", "-pix_fmt", "yuv420p",
                    str(clip)], check=True)
    assert media.video_seconds(clip) == pytest.approx(2.0, abs=0.1)
