"""FastAPI web server and REST API for InstaKgram."""

from __future__ import annotations

from contextlib import asynccontextmanager
import asyncio
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.autostart_service import get_autostart_status, set_autostart_enabled
from app.config import AppConfig
from app.database import Database
from app.gemini_service import build_full_caption, normalize_hashtags
from app.instagram_service import InstagramClient
from app.scanner import scan_folder
from app.worker import AutomationWorker

STATIC_DIR = Path(__file__).resolve().parent / "static"


class SettingsUpdateRequest(BaseModel):
    folder_path: str | None = None
    include_subfolders: bool | None = None
    gemini_api_key: str | None = None
    gemini_model: str | None = None
    ig_user_id: str | None = None
    ig_access_token: str | None = None
    meta_graph_version: str | None = None
    ig_api_host: str | None = None
    max_uploads_per_24h: int | None = Field(default=None, ge=1, le=90)
    delay_minutes: int | None = Field(default=None, ge=1, le=1440)
    hashtag_count: int | None = Field(default=None, ge=1, le=30)
    niche_hint: str | None = None
    caption_tone: str | None = None
    share_to_feed: bool | None = None


class ScanRequest(BaseModel):
    folder_path: str | None = None
    include_subfolders: bool | None = None


class VideoEditRequest(BaseModel):
    caption: str
    hashtags: str


class PublishNowRequest(BaseModel):
    bypass_delay: bool = True


def create_app(
    db_path: Path | None = None,
    worker_instance: AutomationWorker | None = None,
) -> FastAPI:
    db = Database(db_path) if db_path else Database()
    worker = worker_instance or AutomationWorker(db=db)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        worker.start()
        try:
            yield
        finally:
            await worker.stop()

    app = FastAPI(title="InstaKgram Auto-Reels", version="0.1.0", lifespan=lifespan)
    app.state.db = db
    app.state.worker = worker

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    def _public_config(cfg: AppConfig) -> dict[str, Any]:
        data = cfg.model_dump()
        data["has_gemini_key"] = bool(cfg.gemini_api_key.strip())
        data["has_ig_token"] = bool(cfg.ig_access_token.strip())
        data["gemini_api_key"] = ""
        data["ig_access_token"] = ""
        return data

    @app.get("/api/state")
    async def get_state() -> dict[str, Any]:
        cfg = db.load_config()
        return {
            "config": _public_config(cfg),
            "counts": db.status_counts(),
            "worker": worker.get_runtime_status(),
            "videos": db.list_videos(),
            "logs": db.list_logs(limit=60),
        }

    @app.post("/api/settings")
    async def update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
        cfg = db.load_config()
        updates = payload.model_dump(exclude_unset=True)
        # Keep existing secrets if UI sends blank string
        if "gemini_api_key" in updates and not updates["gemini_api_key"].strip():
            updates.pop("gemini_api_key")
        if "ig_access_token" in updates and not updates["ig_access_token"].strip():
            updates.pop("ig_access_token")

        merged = cfg.model_copy(update=updates)
        saved = db.save_config(merged)
        db.add_log("INFO", "Updated application settings.")
        worker.wake()
        return {"config": _public_config(saved), "worker": worker.get_runtime_status()}

    @app.post("/api/scan")
    async def scan_videos(payload: ScanRequest) -> dict[str, Any]:
        cfg = db.load_config()
        folder = (payload.folder_path if payload.folder_path is not None else cfg.folder_path).strip()
        if not folder:
            raise HTTPException(status_code=400, detail="Please enter a folder path first.")
        include_sub = (
            payload.include_subfolders
            if payload.include_subfolders is not None
            else cfg.include_subfolders
        )
        if folder != cfg.folder_path or include_sub != cfg.include_subfolders:
            cfg = db.save_config(
                cfg.model_copy(update={"folder_path": folder, "include_subfolders": include_sub})
            )
        try:
            result = scan_folder(db, folder, include_subfolders=include_sub)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        worker.wake()
        return {
            "scan": result,
            "counts": db.status_counts(),
            "videos": db.list_videos(),
        }

    @app.post("/api/verify-instagram")
    async def verify_instagram() -> dict[str, Any]:
        cfg = db.load_config()
        client = worker.client_factory(cfg)
        try:
            result = await client.verify_account()
        except Exception as exc:
            db.add_log("ERROR", f"Instagram connection check failed: {exc}")
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        limit = result["limit"]
        worker.last_meta_limit = limit
        safe_cap = cfg.safe_daily_limit(limit.quota_total)
        username = result["account"].get("username") or cfg.ig_user_id
        db.add_log(
            "SUCCESS",
            f"Connected to @{username}. Meta 24h quota: {limit.quota_usage}/{limit.quota_total} (Safe cap: {safe_cap}/day).",
        )
        return {
            "account": result["account"],
            "quota_usage": limit.quota_usage,
            "quota_total": limit.quota_total,
            "safe_daily_cap": safe_cap,
        }

    @app.post("/api/worker/start")
    async def start_worker() -> dict[str, Any]:
        cfg = db.load_config()
        if not cfg.gemini_api_key.strip():
            raise HTTPException(status_code=400, detail="Add your free Gemini API key in Settings first.")
        if not cfg.ig_user_id.strip() or not cfg.ig_access_token.strip():
            raise HTTPException(status_code=400, detail="Add your IG User ID and Meta Access Token in Settings first.")
        db.save_config(cfg.model_copy(update={"auto_run": True}))
        db.add_log("INFO", "Auto-upload started.")
        worker.wake()
        return {"worker": worker.get_runtime_status()}

    @app.post("/api/worker/pause")
    async def pause_worker() -> dict[str, Any]:
        cfg = db.load_config()
        db.save_config(cfg.model_copy(update={"auto_run": False}))
        db.add_log("INFO", "Auto-upload paused.")
        worker.wake()
        return {"worker": worker.get_runtime_status()}

    @app.get("/api/autostart")
    async def autostart_status() -> dict[str, Any]:
        return await get_autostart_status()

    @app.post("/api/autostart/disable")
    async def disable_autostart() -> dict[str, Any]:
        try:
            res = await set_autostart_enabled(False)
            db.add_log("INFO", "Disabled Windows Task Scheduler auto-start (InstaKgramAutoReels).")
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/autostart/enable")
    async def enable_autostart() -> dict[str, Any]:
        try:
            res = await set_autostart_enabled(True)
            db.add_log("INFO", "Enabled Windows Task Scheduler auto-start (InstaKgramAutoReels).")
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/server/stop")
    async def stop_background_server() -> dict[str, bool]:
        db.add_log("INFO", "Background server shutdown requested from Web UI.")
        await worker.stop()
        loop = asyncio.get_running_loop()
        loop.call_later(0.3, os._exit, 0)
        return {"stopping": True}

    @app.post("/api/videos/{video_id}/generate")
    async def generate_video_caption(video_id: int) -> dict[str, Any]:
        try:
            video = await worker.generate_caption_only(video_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"video": video}

    @app.post("/api/videos/{video_id}/publish")
    async def publish_video_now(video_id: int, payload: PublishNowRequest | None = None) -> dict[str, Any]:
        bypass = payload.bypass_delay if payload else True
        try:
            video = await worker.process_single_video(video_id, bypass_delay=bypass)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"video": video}

    @app.post("/api/videos/retry-failed")
    async def retry_all_failed() -> dict[str, int]:
        count = db.retry_all_failed()
        db.add_log("INFO", f"Re-queued {count} failed video(s).")
        worker.wake()
        return {"requeued": count}

    @app.post("/api/videos/{video_id}/retry")
    async def retry_video(video_id: int) -> dict[str, Any]:
        video = db.get_video(video_id)
        if not video:
            raise HTTPException(status_code=404, detail="Video not found")
        next_status = "ready" if video.get("full_caption") else "queued"
        updated = db.update_video(video_id, status=next_status, error_message="")
        db.add_log("INFO", f"Re-queued {video['file_name']} ({next_status}).", video_id)
        worker.wake()
        return {"video": updated}

    @app.post("/api/videos/{video_id}/skip")
    async def skip_video(video_id: int) -> dict[str, Any]:
        video = db.get_video(video_id)
        if not video:
            raise HTTPException(status_code=404, detail="Video not found")
        updated = db.update_video(video_id, status="skipped")
        db.add_log("INFO", f"Skipped {video['file_name']}.", video_id)
        return {"video": updated}

    @app.patch("/api/videos/{video_id}")
    async def edit_video_metadata(video_id: int, payload: VideoEditRequest) -> dict[str, Any]:
        video = db.get_video(video_id)
        if not video:
            raise HTTPException(status_code=404, detail="Video not found")
        raw_tags = payload.hashtags.replace(",", " ").split()
        tags = normalize_hashtags(raw_tags, limit=30)
        full_caption = build_full_caption(payload.caption, tags)
        new_status = video["status"] if video["status"] == "published" else "ready"
        updated = db.update_video(
            video_id,
            caption=payload.caption.strip(),
            hashtags=" ".join(tags),
            full_caption=full_caption,
            status=new_status,
        )
        db.add_log("INFO", f"Updated caption/hashtags for {video['file_name']}.", video_id)
        return {"video": updated}

    @app.delete("/api/videos/{video_id}")
    async def remove_video(video_id: int) -> dict[str, bool]:
        if not db.delete_video(video_id):
            raise HTTPException(status_code=404, detail="Video not found")
        return {"deleted": True}

    @app.get("/api/videos/{video_id}/stream")
    async def stream_video(video_id: int) -> FileResponse:
        video = db.get_video(video_id)
        if not video:
            raise HTTPException(status_code=404, detail="Video not found")
        path = Path(video["file_path"])
        if not path.exists():
            raise HTTPException(status_code=404, detail="Video file no longer exists on disk")
        return FileResponse(path)

    return app


app = create_app()
