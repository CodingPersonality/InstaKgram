from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.autostart_service import CREATE_NO_WINDOW, get_autostart_status_sync, set_autostart_enabled_sync
from app.config import AppConfig
from app.database import Database
from app.gemini_service import _generate_sync, build_full_caption, normalize_hashtags
from app.instagram_service import InstagramClient
from app.main import create_app
from app.scanner import scan_folder
from app.worker import AutomationWorker


def test_safe_daily_limit_calculates_safer_cap():
    cfg = AppConfig(max_uploads_per_24h=20)
    # If Meta quota is 10, 85% is 8 (never >= 10)
    assert cfg.safe_daily_limit(10) == 8
    # If Meta quota is 50, 85% is 42, capped by user max 20
    assert cfg.safe_daily_limit(50) == 20
    # Default max 9 stays 9 even when Meta allows 100
    default_cfg = AppConfig()
    assert default_cfg.safe_daily_limit(100) == 9


def test_normalize_hashtags_and_caption_truncation():
    tags = normalize_hashtags(["#FitnessTips", "fitness_tips", "gym motivation!", "#Reels"], limit=3)
    assert tags == ["#FitnessTips", "#fitness_tips", "#gymmotivation"]

    long_caption = "A" * 2500
    full = build_full_caption(long_caption, ["#Reels", "#Fitness"])
    assert len(full) <= 2200
    assert full.endswith("#Reels #Fitness")


def test_scan_folder_skips_duplicates_and_empty_files(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    (tmp_path / "reel1.mp4").write_bytes(b"video-one-bytes")
    (tmp_path / "reel2.MOV").write_bytes(b"video-two-bytes")
    (tmp_path / "empty.mp4").write_bytes(b"")
    (tmp_path / "notes.txt").write_text("ignore me")

    res1 = scan_folder(db, str(tmp_path))
    assert res1["added"] == 2
    assert res1["skipped_existing"] == 0
    assert len(res1["rejected"]) == 1

    # Re-scan same folder should not duplicate
    res2 = scan_folder(db, str(tmp_path))
    assert res2["added"] == 0
    assert res2["skipped_existing"] == 2


@pytest.mark.asyncio
async def test_instagram_resumable_upload_flow(tmp_path: Path):
    video_file = tmp_path / "sample.mp4"
    video_bytes = b"0123456789abcdef" * 100
    video_file.write_bytes(video_bytes)

    calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append((request.method, url, dict(request.headers)))

        if request.method == "POST" and url.endswith("/12345/media"):
            return httpx.Response(
                200,
                json={
                    "id": "container_999",
                    "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/container_999",
                },
            )
        if request.method == "POST" and url.startswith("https://rupload.facebook.com/"):
            assert request.headers["authorization"] == "OAuth test-token"
            assert request.headers["file_size"] == str(len(video_bytes))
            assert request.headers["offset"] == "0"
            assert request.content == video_bytes
            return httpx.Response(200, json={"success": True})
        if request.method == "GET" and "/container_999" in url:
            return httpx.Response(200, json={"id": "container_999", "status_code": "FINISHED"})
        if request.method == "POST" and url.endswith("/12345/media_publish"):
            return httpx.Response(200, json={"id": "published_777"})
        if request.method == "GET" and "/content_publishing_limit" in url:
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 2, "config": {"quota_total": 10}}]},
            )
        return httpx.Response(404, json={"error": {"message": f"Unexpected {request.method} {url}"}})

    transport = httpx.MockTransport(handler)
    client = InstagramClient(
        ig_user_id="12345",
        access_token="test-token",
        transport=transport,
    )

    limit = await client.get_publishing_limit()
    assert limit.quota_usage == 2
    assert limit.quota_total == 10

    container_id, media_id = await client.publish_reel(
        video_path=video_file,
        caption="Test Reel #reels",
        poll_interval=0.01,
    )
    assert container_id == "container_999"
    assert media_id == "published_777"
    assert len(calls) == 5


def test_fastapi_end_to_end_scan_generate_publish(tmp_path: Path):
    videos_dir = tmp_path / "reels"
    videos_dir.mkdir()
    (videos_dir / "clip1.mp4").write_bytes(b"fake-mp4-data")

    db = Database(tmp_path / "app.db")

    async def fake_caption_fn(video_path: str, **_kwargs):
        return "Morning workout routine", ["#Fitness", "#Reels"], "Morning workout routine\n\n#Fitness #Reels"

    def mock_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/content_publishing_limit" in url:
            return httpx.Response(200, json={"data": [{"quota_usage": 1, "config": {"quota_total": 10}}]})
        if url.endswith("/999/media"):
            return httpx.Response(200, json={"id": "c_1", "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/c_1"})
        if url.startswith("https://rupload.facebook.com/"):
            return httpx.Response(200, json={"success": True})
        if "/c_1" in url:
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if url.endswith("/999/media_publish"):
            return httpx.Response(200, json={"id": "m_1"})
        if "/999" in url:
            return httpx.Response(200, json={"id": "999", "username": "creator_demo"})
        return httpx.Response(404, json={"error": {"message": "not found"}})

    transport = httpx.MockTransport(mock_handler)
    worker = AutomationWorker(
        db=db,
        caption_fn=fake_caption_fn,
        client_factory=lambda cfg: InstagramClient(
            ig_user_id=cfg.ig_user_id,
            access_token=cfg.ig_access_token,
            transport=transport,
        ),
    )

    app = create_app(db_path=tmp_path / "app.db", worker_instance=worker)
    with TestClient(app) as client:
        # Home page serves HTML
        home = client.get("/")
        assert home.status_code == 200
        assert "InstaKgram Auto-Reels" in home.text

        # Save settings
        resp = client.post(
            "/api/settings",
            json={
                "gemini_api_key": "fake-gemini",
                "ig_user_id": "999",
                "ig_access_token": "fake-ig-token",
                "max_uploads_per_24h": 9,
            },
        )
        assert resp.status_code == 200

        # Verify Meta connection & safer cap (85% of 10 = 8, even though user typed 9)
        verify = client.post("/api/verify-instagram")
        assert verify.status_code == 200
        assert verify.json()["safe_daily_cap"] == 8

        # Scan folder
        scan = client.post("/api/scan", json={"folder_path": str(videos_dir)})
        assert scan.status_code == 200
        assert scan.json()["scan"]["added"] == 1
        video_id = scan.json()["videos"][0]["id"]

        # Generate caption + publish
        pub = client.post(f"/api/videos/{video_id}/publish", json={"bypass_delay": True})
        assert pub.status_code == 200
        video = pub.json()["video"]
        assert video["status"] == "published"
        assert video["ig_media_id"] == "m_1"
        assert "#Fitness" in video["full_caption"]


def test_gemini_upload_handles_non_ascii_filename(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace
    from google.genai import _extra_utils

    weird_video = tmp_path / "# ᴿᵉᵃᵈʸ ᵗᵒ ᵇᵘᶦˡᵈ • ᴴᵒʷᵃʳᵈ.mp4"
    weird_video.write_bytes(b"fake-mp4-bytes")

    captured: dict = {}

    class FakeFiles:
        def upload(self, *, file, config):
            http_opts, size_bytes, mime_type = _extra_utils.prepare_resumable_upload(
                file,
                user_http_options=config.http_options,
                user_mime_type=config.mime_type,
            )
            # Every header must be ASCII-encodable without error
            for k, v in (http_opts.headers or {}).items():
                k.encode("ascii")
                v.encode("ascii")
            captured["size_bytes"] = size_bytes
            captured["mime_type"] = mime_type
            return SimpleNamespace(name="files/abc123", state=SimpleNamespace(name="ACTIVE"))

        def get(self, *, name):
            return SimpleNamespace(name=name, state=SimpleNamespace(name="ACTIVE"))

        def delete(self, *, name):
            captured["deleted"] = name

    class FakeModels:
        def generate_content(self, **_kwargs):
            return SimpleNamespace(
                text=json.dumps({"caption": "Build your foundation!", "hashtags": ["Acting", "Reels"]})
            )

    class FakeClient:
        def __init__(self, api_key: str):
            self.files = FakeFiles()
            self.models = FakeModels()

    monkeypatch.setattr("app.gemini_service.genai.Client", FakeClient)

    caption, tags, full_caption = _generate_sync(
        video_path=str(weird_video),
        api_key="test-key",
        model_name="gemini-2.5-flash",
        hashtag_count=5,
        niche_hint="",
        caption_tone="engaging",
    )

    assert caption == "Build your foundation!"
    assert tags == ["#Acting", "#Reels"]
    assert "#Acting" in full_caption
    assert captured["mime_type"] == "video/mp4"
    assert captured["deleted"] == "files/abc123"


def test_gemini_deprecated_model_falls_back_to_35_flash_lite(tmp_path: Path, monkeypatch):
    from types import SimpleNamespace

    sample_video = tmp_path / "clip.mp4"
    sample_video.write_bytes(b"fake-mp4-bytes")
    models_called: list[str] = []

    class FakeFiles:
        def upload(self, *, file, config):
            return SimpleNamespace(name="files/xyz", state=SimpleNamespace(name="ACTIVE"))

        def get(self, *, name):
            return SimpleNamespace(name=name, state=SimpleNamespace(name="ACTIVE"))

        def delete(self, *, name):
            pass

    class FakeModels:
        def generate_content(self, *, model, **_kwargs):
            models_called.append(model)
            if model == "gemini-2.5-flash":
                raise RuntimeError("404 NOT_FOUND: This model models/gemini-2.5-flash is no longer available to new users.")
            return SimpleNamespace(
                text=json.dumps({"caption": "Fallback worked!", "hashtags": ["Reels"]})
            )

    class FakeClient:
        def __init__(self, api_key: str):
            self.files = FakeFiles()
            self.models = FakeModels()

    monkeypatch.setattr("app.gemini_service.genai.Client", FakeClient)

    caption, tags, _ = _generate_sync(
        video_path=str(sample_video),
        api_key="test-key",
        model_name="gemini-2.5-flash",
        hashtag_count=3,
        niche_hint="",
        caption_tone="engaging",
    )
    assert caption == "Fallback worked!"
    assert tags == ["#Reels"]
    assert models_called == ["gemini-2.5-flash", "gemini-3.5-flash-lite"]


def test_retry_failed_endpoint(tmp_path: Path):
    videos_dir = tmp_path / "reels"
    videos_dir.mkdir()
    (videos_dir / "a.mp4").write_bytes(b"video-a")
    db = Database(tmp_path / "retry.db")
    app = create_app(db_path=tmp_path / "retry.db", worker_instance=AutomationWorker(db=db))
    with TestClient(app) as client:
        scan = client.post("/api/scan", json={"folder_path": str(videos_dir)})
        vid = scan.json()["videos"][0]["id"]
        db.update_video(vid, status="failed", error_message="boom")
        res = client.post("/api/videos/retry-failed")
        assert res.status_code == 200
        assert res.json()["requeued"] == 1
        assert db.get_video(vid)["status"] == "queued"


def test_autostart_uses_schtasks_without_console_window(monkeypatch):
    import subprocess

    calls: list[tuple[list[str], int]] = []
    current_status = ["Ready"]

    def fake_run(cmd, **_kwargs):
        calls.append((cmd, _kwargs.get("creationflags", 0)))
        if "/Change" in cmd and "/DISABLE" in cmd:
            current_status[0] = "Disabled"
        elif "/Change" in cmd and "/ENABLE" in cmd:
            current_status[0] = "Ready"
        return subprocess.CompletedProcess(
            args=cmd,
            returncode=0,
            stdout=f"TaskName:      \\InstaKgramAutoReels\nStatus:        {current_status[0]}\n",
            stderr="",
        )

    monkeypatch.setattr("app.autostart_service.os.name", "nt")
    monkeypatch.setattr("app.autostart_service.subprocess.run", fake_run)

    status = get_autostart_status_sync()
    assert status["installed"] is True
    assert status["enabled"] is True
    assert calls[-1][0][0] == "schtasks.exe"
    assert calls[-1][1] == CREATE_NO_WINDOW

    disabled = set_autostart_enabled_sync(False)
    assert disabled["enabled"] is False
    assert disabled["status"] == "Disabled"
    assert all(c[0][0] == "schtasks.exe" and c[1] == CREATE_NO_WINDOW for c in calls)

