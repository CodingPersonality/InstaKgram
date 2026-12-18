"""Google Gemini video analysis service for generating Reels captions and hashtags."""

from __future__ import annotations

import asyncio
import json
import mimetypes
import re
import time
from pathlib import Path

from google import genai
from google.genai import types
import httpx
from pydantic import BaseModel, Field

DEFAULT_FALLBACK_MODEL = "gemini-3.5-flash-lite"
MAX_INSTAGRAM_CAPTION_CHARS = 2200


class CaptionResult(BaseModel):
    """Structured output returned by Gemini for a single Reel video."""

    caption: str = Field(description="Engaging Instagram Reel caption relevant to the video.")
    hashtags: list[str] = Field(
        description="Relevant, high-reach, and niche-specific Instagram hashtags without spaces."
    )


def normalize_hashtags(raw_tags: list[str], limit: int) -> list[str]:
    """Normalize hashtags into clean '#tag' tokens without duplicates or spaces."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for tag in raw_tags:
        token = re.sub(r"[^a-zA-Z0-9_]", "", tag.lstrip("#").strip())
        if not token:
            continue
        lowered = token.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        cleaned.append(f"#{token}")
        if len(cleaned) >= limit:
            break
    return cleaned


def build_full_caption(caption: str, hashtags: list[str]) -> str:
    """Combine caption and hashtags while staying within Instagram's 2,200-char limit."""
    clean_caption = caption.strip()
    hashtag_block = " ".join(hashtags).strip()
    if not hashtag_block:
        return clean_caption[:MAX_INSTAGRAM_CAPTION_CHARS]

    separator = "\n\n" if clean_caption else ""
    allowed_caption_len = MAX_INSTAGRAM_CAPTION_CHARS - len(separator) - len(hashtag_block)
    if allowed_caption_len <= 0:
        return hashtag_block[:MAX_INSTAGRAM_CAPTION_CHARS]
    if len(clean_caption) > allowed_caption_len:
        clean_caption = clean_caption[: max(0, allowed_caption_len - 3)].rstrip() + "..."
    return f"{clean_caption}{separator}{hashtag_block}"


def _generate_sync(
    video_path: str,
    api_key: str,
    model_name: str,
    hashtag_count: int,
    niche_hint: str,
    caption_tone: str,
) -> tuple[str, list[str], str]:
    if not api_key.strip():
        raise ValueError("GEMINI_API_KEY is missing. Add your free Google AI Studio key in Settings.")

    path = Path(video_path)
    if not path.exists():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    client = genai.Client(api_key=api_key.strip())
    mime_type, _ = mimetypes.guess_type(str(path))
    if not mime_type:
        mime_type = "video/quicktime" if path.suffix.lower() == ".mov" else "video/mp4"

    # Pass an open binary stream + explicit mime_type so google-genai does not
    # put non-ASCII filenames into the ASCII-only X-Goog-Upload-File-Name header.
    uploaded_file = None
    last_upload_err: Exception | None = None
    for attempt in range(3):
        try:
            with path.open("rb") as video_stream:
                uploaded_file = client.files.upload(
                    file=video_stream,
                    config=types.UploadFileConfig(mime_type=mime_type),
                )
            break
        except (OSError, httpx.TransportError) as exc:
            last_upload_err = exc
            if attempt < 2:
                time.sleep(2 * (attempt + 1))
    if uploaded_file is None:
        raise last_upload_err or RuntimeError("Failed to upload video to Gemini.")

    try:
        deadline = time.monotonic() + 300  # 5 min max wait for Gemini file processing
        while getattr(uploaded_file.state, "name", "") == "PROCESSING":
            if time.monotonic() > deadline:
                raise TimeoutError("Timed out waiting for Gemini to process the video.")
            time.sleep(3)
            uploaded_file = client.files.get(name=uploaded_file.name)

        state_name = getattr(uploaded_file.state, "name", "")
        if state_name == "FAILED":
            err = getattr(uploaded_file, "error", None)
            msg = getattr(err, "message", "Unknown Gemini video processing error")
            raise RuntimeError(f"Gemini video processing failed: {msg}")

        niche_clause = f"Channel/account niche context: {niche_hint.strip()}." if niche_hint.strip() else ""
        prompt = (
            "Watch and listen to this short vertical video carefully and write metadata for an Instagram Reel.\n"
            f"Tone: {caption_tone}.\n"
            f"{niche_clause}\n"
            "Requirements:\n"
            "1. Write a hook-first, authentic Instagram Reel caption (1-3 short lines, natural emojis if helpful, optional short call-to-action).\n"
            f"2. Provide exactly {hashtag_count} hashtags mixing:\n"
            "   - Specific keywords describing what actually appears or is spoken in this video\n"
            "   - Popular high-discovery / evergreen Reels hashtags in this niche (avoid spammy unrelated tags).\n"
            "3. Do not include hashtags inside the `caption` field; put them only in the `hashtags` array."
        )

        gen_config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=CaptionResult,
            temperature=0.7,
        )
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=[uploaded_file, prompt],
                config=gen_config,
            )
        except Exception as exc:
            msg = str(exc)
            if (
                model_name != DEFAULT_FALLBACK_MODEL
                and ("NOT_FOUND" in msg or "no longer available" in msg.lower())
            ):
                response = client.models.generate_content(
                    model=DEFAULT_FALLBACK_MODEL,
                    contents=[uploaded_file, prompt],
                    config=gen_config,
                )
            else:
                raise

        parsed = json.loads(response.text)
        result = CaptionResult(**parsed)
        tags = normalize_hashtags(result.hashtags, limit=hashtag_count)
        full_caption = build_full_caption(result.caption, tags)
        return result.caption.strip(), tags, full_caption
    finally:
        # Clean up remote Gemini file immediately to preserve free-tier file quota
        try:
            if getattr(uploaded_file, "name", None):
                client.files.delete(name=uploaded_file.name)
        except Exception:
            pass


async def generate_caption_for_video(
    video_path: str,
    api_key: str,
    model_name: str,
    hashtag_count: int = 8,
    niche_hint: str = "",
    caption_tone: str = "engaging, concise, creator-friendly",
) -> tuple[str, list[str], str]:
    """Async wrapper around Gemini video upload and caption/hashtag generation."""
    return await asyncio.to_thread(
        _generate_sync,
        video_path,
        api_key,
        model_name,
        hashtag_count,
        niche_hint,
        caption_tone,
    )
