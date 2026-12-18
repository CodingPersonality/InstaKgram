"""Background scheduler and worker for rate-limited, sequential Reels publishing."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.config import AppConfig
from app.database import Database, utc_now_iso
from app.gemini_service import generate_caption_for_video
from app.instagram_service import InstagramClient, PublishingLimit


class AutomationWorker:
    """Sequential background worker with safe 24h cap and fixed inter-upload delay."""

    def __init__(
        self,
        db: Database,
        caption_fn: Callable[..., Any] = generate_caption_for_video,
        client_factory: Callable[[AppConfig], InstagramClient] | None = None,
    ) -> None:
        self.db = db
        self.caption_fn = caption_fn
        self.client_factory = client_factory or self._default_client_factory
        self._wake_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._stop_requested = False
        self._lock = asyncio.Lock()

        self.current_state: str = "idle"  # idle | generating | waiting_delay | limit_reached | uploading | error
        self.current_video_id: int | None = None
        self.status_message: str = "Automation paused. Click Start Auto-Upload when ready."
        self.next_upload_at: str | None = None
        self.last_meta_limit: PublishingLimit | None = None

    @staticmethod
    def _default_client_factory(cfg: AppConfig) -> InstagramClient:
        return InstagramClient(
            ig_user_id=cfg.ig_user_id,
            access_token=cfg.ig_access_token,
            graph_version=cfg.meta_graph_version,
            api_host=cfg.ig_api_host,
        )

    def start(self) -> None:
        self.db.reset_stuck_jobs()
        self._stop_requested = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_loop(), name="instakgram-worker")

    async def stop(self) -> None:
        self._stop_requested = True
        self._wake_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def wake(self) -> None:
        self._wake_event.set()

    def get_runtime_status(self) -> dict[str, Any]:
        cfg = self.db.load_config()
        local_24h = self.db.count_published_last_24h()
        meta_total = self.last_meta_limit.quota_total if self.last_meta_limit else None
        meta_used = self.last_meta_limit.quota_usage if self.last_meta_limit else None
        safe_cap = cfg.safe_daily_limit(meta_total)
        effective_used = max(local_24h, meta_used or 0)
        return {
            "auto_run": cfg.auto_run,
            "state": self.current_state,
            "current_video_id": self.current_video_id,
            "status_message": self.status_message,
            "next_upload_at": self.next_upload_at,
            "local_published_24h": local_24h,
            "meta_quota_usage": meta_used,
            "meta_quota_total": meta_total,
            "safe_daily_cap": safe_cap,
            "remaining_safe_today": max(0, safe_cap - effective_used),
            "delay_minutes": cfg.delay_minutes,
        }

    async def _sleep_interruptibly(self, seconds: float) -> None:
        self._wake_event.clear()
        try:
            await asyncio.wait_for(self._wake_event.wait(), timeout=max(1.0, seconds))
        except asyncio.TimeoutError:
            pass

    async def _ensure_caption(self, video: dict[str, Any], cfg: AppConfig) -> dict[str, Any]:
        if video.get("full_caption"):
            return video
        video_id = int(video["id"])
        self.current_state = "generating"
        self.current_video_id = video_id
        self.status_message = f"Generating Gemini caption & hashtags for {video['file_name']}..."
        self.db.update_video(video_id, status="generating", error_message="")
        self.db.add_log("INFO", f"Analyzing video with Gemini: {video['file_name']}", video_id)

        caption, hashtags, full_caption = await self.caption_fn(
            video_path=video["file_path"],
            api_key=cfg.gemini_api_key,
            model_name=cfg.gemini_model,
            hashtag_count=cfg.hashtag_count,
            niche_hint=cfg.niche_hint,
            caption_tone=cfg.caption_tone,
        )
        updated = self.db.update_video(
            video_id,
            status="ready",
            caption=caption,
            hashtags=" ".join(hashtags),
            full_caption=full_caption,
            error_message="",
        )
        self.db.add_log("INFO", f"Generated caption & {len(hashtags)} hashtags for {video['file_name']}", video_id)
        return updated or video

    async def _check_safety_gates(self, cfg: AppConfig) -> tuple[bool, float, str]:
        """Check 24h safe upload cap and fixed inter-upload delay.

        Returns (can_upload_now, wait_seconds, reason).
        """
        client = self.client_factory(cfg)
        meta_limit: PublishingLimit | None = None
        if cfg.ig_user_id and cfg.ig_access_token:
            try:
                meta_limit = await client.get_publishing_limit()
                self.last_meta_limit = meta_limit
            except Exception as exc:
                self.db.add_log("WARN", f"Could not refresh Meta quota check (using local counter): {exc}")

        local_24h = self.db.count_published_last_24h()
        meta_total = meta_limit.quota_total if meta_limit else None
        meta_used = meta_limit.quota_usage if meta_limit else 0
        safe_cap = cfg.safe_daily_limit(meta_total)
        effective_used = max(local_24h, meta_used)

        if effective_used >= safe_cap:
            return (
                False,
                300.0,
                f"Safe daily cap reached ({effective_used}/{safe_cap} uploads in 24h; Meta limit={meta_total or 'default'}). Waiting...",
            )

        last_pub = self.db.last_published_at()
        if last_pub is not None:
            next_allowed = last_pub + timedelta(minutes=cfg.delay_minutes)
            now = datetime.now(timezone.utc)
            if now < next_allowed:
                remaining = (next_allowed - now).total_seconds()
                self.next_upload_at = next_allowed.isoformat()
                return (
                    False,
                    min(remaining, 60.0),
                    f"Cooldown active ({cfg.delay_minutes}m delay). Next upload at {next_allowed.strftime('%H:%M:%S UTC')}.",
                )

        self.next_upload_at = None
        return True, 0.0, "Ready to upload"

    async def process_single_video(self, video_id: int, bypass_delay: bool = False) -> dict[str, Any]:
        """Manually generate caption (if needed) and publish a specific video immediately."""
        async with self._lock:
            cfg = self.db.load_config()
            video = self.db.get_video(video_id)
            if not video:
                raise ValueError(f"Video {video_id} not found")
            if video["status"] == "published":
                return video

            if not bypass_delay:
                allowed, _, reason = await self._check_safety_gates(cfg)
                if not allowed:
                    raise RuntimeError(reason)
            else:
                # Still respect daily cap even on manual trigger unless Meta allows
                client = self.client_factory(cfg)
                if cfg.ig_user_id and cfg.ig_access_token:
                    try:
                        self.last_meta_limit = await client.get_publishing_limit()
                    except Exception:
                        pass
                meta_total = self.last_meta_limit.quota_total if self.last_meta_limit else None
                meta_used = self.last_meta_limit.quota_usage if self.last_meta_limit else 0
                safe_cap = cfg.safe_daily_limit(meta_total)
                effective_used = max(self.db.count_published_last_24h(), meta_used)
                if effective_used >= safe_cap:
                    raise RuntimeError(f"Safe daily cap reached ({effective_used}/{safe_cap}).")

            return await self._caption_and_publish(video, cfg)

    async def generate_caption_only(self, video_id: int) -> dict[str, Any]:
        """Generate or regenerate caption/hashtags for one video without uploading."""
        async with self._lock:
            cfg = self.db.load_config()
            video = self.db.get_video(video_id)
            if not video:
                raise ValueError(f"Video {video_id} not found")
            # Clear existing caption so _ensure_caption regenerates
            video["full_caption"] = ""
            try:
                updated = await self._ensure_caption(video, cfg)
                self.current_state = "idle"
                self.current_video_id = None
                self.status_message = f"Caption ready for {video['file_name']}."
                return updated
            except Exception as exc:
                self.db.update_video(
                    video_id,
                    status="failed",
                    error_message=str(exc),
                    attempts=int(video.get("attempts", 0)) + 1,
                )
                self.db.add_log("ERROR", f"Caption generation failed for {video['file_name']}: {exc}", video_id)
                self.current_state = "error"
                self.current_video_id = None
                self.status_message = f"Error: {exc}"
                raise

    async def _caption_and_publish(self, video: dict[str, Any], cfg: AppConfig) -> dict[str, Any]:
        video_id = int(video["id"])
        try:
            video = await self._ensure_caption(video, cfg)
            self.current_state = "uploading"
            self.current_video_id = video_id
            self.status_message = f"Uploading {video['file_name']} to Instagram Reels..."
            self.db.update_video(video_id, status="uploading", error_message="")
            self.db.add_log("INFO", f"Starting Instagram Reel upload: {video['file_name']}", video_id)

            client = self.client_factory(cfg)
            container_id, media_id = await client.publish_reel(
                video_path=video["file_path"],
                caption=video["full_caption"],
                share_to_feed=cfg.share_to_feed,
            )

            published = self.db.update_video(
                video_id,
                status="published",
                ig_container_id=container_id,
                ig_media_id=media_id,
                published_at=utc_now_iso(),
                error_message="",
            )
            self.db.add_log(
                "SUCCESS",
                f"Published {video['file_name']} (IG Media ID: {media_id})",
                video_id,
            )
            self.current_state = "idle"
            self.current_video_id = None
            self.status_message = f"Published {video['file_name']} successfully."
            return published or video
        except Exception as exc:
            attempts = int(video.get("attempts", 0)) + 1
            self.db.update_video(
                video_id,
                status="failed",
                error_message=str(exc),
                attempts=attempts,
            )
            self.db.add_log("ERROR", f"Failed {video['file_name']}: {exc}", video_id)
            self.current_state = "error"
            self.current_video_id = None
            self.status_message = f"Failed {video['file_name']}: {exc}"
            raise

    async def _run_loop(self) -> None:
        while not self._stop_requested:
            try:
                cfg = self.db.load_config()
                if not cfg.auto_run:
                    self.current_state = "idle"
                    self.current_video_id = None
                    self.next_upload_at = None
                    self.status_message = "Automation paused. Click Start Auto-Upload when ready."
                    await self._sleep_interruptibly(30.0)
                    continue

                next_video = self.db.get_next_pending_video()
                if not next_video:
                    self.current_state = "idle"
                    self.current_video_id = None
                    self.next_upload_at = None
                    self.status_message = "Queue empty — all pending videos processed."
                    await self._sleep_interruptibly(20.0)
                    continue

                # Pre-generate caption for the next queued video even while in cooldown,
                # so the user can see upcoming captions in the dashboard!
                if next_video["status"] == "queued":
                    async with self._lock:
                        try:
                            await self._ensure_caption(next_video, cfg)
                        except Exception as exc:
                            self.db.update_video(
                                int(next_video["id"]),
                                status="failed",
                                error_message=str(exc),
                                attempts=int(next_video.get("attempts", 0)) + 1,
                            )
                            self.db.add_log(
                                "ERROR",
                                f"Caption generation failed for {next_video['file_name']}: {exc}",
                                int(next_video["id"]),
                            )
                            self.current_state = "error"
                            self.status_message = f"Caption error on {next_video['file_name']}: {exc}"
                            await self._sleep_interruptibly(10.0)
                            continue
                    # Refresh after caption generation
                    next_video = self.db.get_video(int(next_video["id"])) or next_video

                allowed, wait_secs, reason = await self._check_safety_gates(cfg)
                if not allowed:
                    self.current_state = (
                        "limit_reached" if "cap reached" in reason.lower() else "waiting_delay"
                    )
                    self.current_video_id = None
                    self.status_message = reason
                    await self._sleep_interruptibly(wait_secs)
                    continue

                async with self._lock:
                    try:
                        await self._caption_and_publish(next_video, cfg)
                    except Exception:
                        # Error already logged and stored on the video row; continue to next item
                        await self._sleep_interruptibly(10.0)
                        continue

                # Brief pause before checking next cooldown
                await self._sleep_interruptibly(3.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.current_state = "error"
                self.status_message = f"Worker error: {exc}"
                self.db.add_log("ERROR", f"Unexpected worker loop error: {exc}")
                await self._sleep_interruptibly(15.0)
