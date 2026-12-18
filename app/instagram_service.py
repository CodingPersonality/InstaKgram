"""Instagram Graph API client for Reels resumable uploads and rate-limit checks."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from typing import AsyncIterator

import httpx


class InstagramAPIError(RuntimeError):
    """Raised when Meta Graph API returns an error response."""

    def __init__(self, message: str, code: int | None = None, subcode: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.subcode = subcode


@dataclass
class PublishingLimit:
    quota_usage: int
    quota_total: int
    quota_duration: int = 86400


async def _iter_file_chunks(path: Path, chunk_size: int = 1024 * 1024) -> AsyncIterator[bytes]:
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            yield chunk


def _raise_for_meta_error(payload: dict, fallback: str) -> None:
    if "error" in payload and isinstance(payload["error"], dict):
        err = payload["error"]
        msg = err.get("error_user_msg") or err.get("message") or fallback
        raise InstagramAPIError(
            msg,
            code=err.get("code"),
            subcode=err.get("error_subcode"),
        )


class InstagramClient:
    """Async client for Meta Instagram Graph API Reels publishing."""

    def __init__(
        self,
        ig_user_id: str,
        access_token: str,
        graph_version: str = "v22.0",
        api_host: str = "graph.facebook.com",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.ig_user_id = ig_user_id.strip()
        self.access_token = access_token.strip()
        self.graph_version = graph_version.strip() or "v22.0"
        self.api_host = api_host.strip() or "graph.facebook.com"
        self.transport = transport

    @property
    def base_url(self) -> str:
        return f"https://{self.api_host}/{self.graph_version}"

    def _validate_credentials(self) -> None:
        if not self.ig_user_id:
            raise ValueError("IG_USER_ID is missing. Set it in Settings.")
        if not self.access_token:
            raise ValueError("IG_ACCESS_TOKEN is missing. Set it in Settings.")

    def _client(self, timeout_seconds: float = 60.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout_seconds, transport=self.transport)

    async def verify_account(self) -> dict:
        """Verify credentials and return basic IG account info + publishing quota."""
        self._validate_credentials()
        async with self._client(30.0) as client:
            resp = await client.get(
                f"{self.base_url}/{self.ig_user_id}",
                params={"fields": "id,username,name", "access_token": self.access_token},
            )
            data = resp.json()
            _raise_for_meta_error(data, f"Account verification failed (HTTP {resp.status_code})")
            if resp.status_code >= 400:
                raise InstagramAPIError(f"Account verification failed (HTTP {resp.status_code})")

        limit = await self.get_publishing_limit()
        return {"account": data, "limit": limit}

    async def get_publishing_limit(self) -> PublishingLimit:
        """Query Meta's rolling 24-hour content publishing quota."""
        self._validate_credentials()
        async with self._client(30.0) as client:
            resp = await client.get(
                f"{self.base_url}/{self.ig_user_id}/content_publishing_limit",
                params={"fields": "quota_usage,config", "access_token": self.access_token},
            )
            data = resp.json()
            _raise_for_meta_error(data, f"Failed to fetch publishing limit (HTTP {resp.status_code})")
            if resp.status_code >= 400:
                raise InstagramAPIError(f"Failed to fetch publishing limit (HTTP {resp.status_code})")

        entry = data["data"][0] if isinstance(data.get("data"), list) and data["data"] else data
        config = entry.get("config") or {}
        return PublishingLimit(
            quota_usage=int(entry.get("quota_usage", 0)),
            quota_total=int(config.get("quota_total", 100)),
            quota_duration=int(config.get("quota_duration", 86400)),
        )

    async def create_resumable_reel_container(
        self, caption: str, share_to_feed: bool = True
    ) -> tuple[str, str]:
        """Step 1: Initialize a resumable Reels media container and return (container_id, upload_uri)."""
        self._validate_credentials()
        payload = {
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": caption,
            "share_to_feed": "true" if share_to_feed else "false",
            "access_token": self.access_token,
        }
        async with self._client(60.0) as client:
            resp = await client.post(f"{self.base_url}/{self.ig_user_id}/media", data=payload)
            data = resp.json()
            _raise_for_meta_error(data, f"Container creation failed (HTTP {resp.status_code})")
            if resp.status_code >= 400 or "id" not in data:
                raise InstagramAPIError(f"Container creation failed: {data}")

        container_id = str(data["id"])
        upload_uri = str(
            data.get("uri")
            or f"https://rupload.facebook.com/ig-api-upload/{self.graph_version}/{container_id}"
        )
        return container_id, upload_uri

    async def upload_binary_to_rupload(self, upload_uri: str, video_path: Path) -> dict:
        """Step 2: Stream local video binary directly to Meta's rupload endpoint."""
        if not video_path.exists():
            raise FileNotFoundError(f"Video file not found: {video_path}")
        file_size = os.path.getsize(video_path)
        headers = {
            "Authorization": f"OAuth {self.access_token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Length": str(file_size),
            "Content-Type": "application/octet-stream",
        }
        async with self._client(600.0) as client:
            resp = await client.post(
                upload_uri,
                headers=headers,
                content=_iter_file_chunks(video_path),
            )
            try:
                data = resp.json()
            except Exception:
                data = {"raw": resp.text}
            _raise_for_meta_error(data, f"Binary upload failed (HTTP {resp.status_code})")
            if resp.status_code >= 400:
                raise InstagramAPIError(f"Binary upload failed (HTTP {resp.status_code}): {data}")
            if data.get("success") is False:
                raise InstagramAPIError(f"Binary upload rejected: {data}")
            return data

    async def wait_for_container_ready(
        self, container_id: str, poll_interval: float = 12.0, max_wait_seconds: float = 600.0
    ) -> None:
        """Step 3: Poll container status until Meta finishes processing the video."""
        elapsed = 0.0
        async with self._client(30.0) as client:
            while elapsed <= max_wait_seconds:
                resp = await client.get(
                    f"{self.base_url}/{container_id}",
                    params={"fields": "status_code,status", "access_token": self.access_token},
                )
                data = resp.json()
                _raise_for_meta_error(data, f"Status check failed (HTTP {resp.status_code})")

                status_code = str(data.get("status_code", "")).upper()
                if status_code == "FINISHED":
                    return
                if status_code in {"ERROR", "EXPIRED"}:
                    detail = data.get("status") or data
                    raise InstagramAPIError(f"Meta video processing failed ({status_code}): {detail}")

                await asyncio.sleep(poll_interval)
                elapsed += poll_interval

        raise TimeoutError(f"Timed out waiting for Instagram container {container_id} to finish processing.")

    async def publish_container(self, container_id: str) -> str:
        """Step 4: Publish the processed Reels container and return the published media ID."""
        payload = {
            "creation_id": container_id,
            "access_token": self.access_token,
        }
        async with self._client(60.0) as client:
            resp = await client.post(f"{self.base_url}/{self.ig_user_id}/media_publish", data=payload)
            data = resp.json()
            _raise_for_meta_error(data, f"Publish failed (HTTP {resp.status_code})")
            if resp.status_code >= 400 or "id" not in data:
                raise InstagramAPIError(f"Publish failed: {data}")
        return str(data["id"])

    async def publish_reel(
        self,
        video_path: str | Path,
        caption: str,
        share_to_feed: bool = True,
        poll_interval: float = 12.0,
    ) -> tuple[str, str]:
        """Full 4-step Reels upload and publish pipeline. Returns (container_id, media_id)."""
        path = Path(video_path)
        container_id, upload_uri = await self.create_resumable_reel_container(
            caption=caption, share_to_feed=share_to_feed
        )
        await self.upload_binary_to_rupload(upload_uri, path)
        await self.wait_for_container_ready(container_id, poll_interval=poll_interval)
        media_id = await self.publish_container(container_id)
        return container_id, media_id
