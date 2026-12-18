"""Local folder scanner for Instagram Reels video files."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Iterable

from app.database import Database

SUPPORTED_EXTENSIONS = {".mp4", ".mov"}
MAX_REEL_BYTES = 1024 * 1024 * 1024  # 1 GB Meta Graph API Reels limit


def _natural_sort_key(path: Path) -> list[int | str]:
    parts = re.split(r"(\d+)", path.name.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def compute_file_fingerprint(path: Path) -> str:
    """Fast fingerprint using file size plus head/tail chunks so duplicate videos aren't re-posted."""
    size = path.stat().st_size
    hasher = hashlib.sha256()
    hasher.update(str(size).encode("utf-8"))
    chunk_size = 65536
    with path.open("rb") as f:
        hasher.update(f.read(chunk_size))
        if size > chunk_size:
            f.seek(max(0, size - chunk_size))
            hasher.update(f.read(chunk_size))
    return hasher.hexdigest()


def iter_video_files(folder: Path, include_subfolders: bool = False) -> Iterable[Path]:
    entries = folder.rglob("*") if include_subfolders else folder.iterdir()
    files = [
        p for p in entries
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    return sorted(files, key=_natural_sort_key)


def scan_folder(db: Database, folder_path: str, include_subfolders: bool = False) -> dict[str, int | list[str]]:
    """Scan a local directory and queue valid .mp4/.mov files."""
    folder = Path(folder_path).expanduser()
    if not folder.exists() or not folder.is_dir():
        raise ValueError(f"Folder does not exist or is not a directory: {folder_path}")

    added = 0
    skipped_existing = 0
    rejected: list[str] = []

    for video_path in iter_video_files(folder, include_subfolders=include_subfolders):
        size = video_path.stat().st_size
        if size == 0:
            rejected.append(f"{video_path.name} (empty file)")
            continue
        if size > MAX_REEL_BYTES:
            rejected.append(f"{video_path.name} (> 1 GB Meta limit)")
            continue

        fingerprint = compute_file_fingerprint(video_path)
        was_added, _ = db.upsert_scanned_video(
            file_path=str(video_path.resolve()),
            file_name=video_path.name,
            file_size=size,
            file_fingerprint=fingerprint,
        )
        if was_added:
            added += 1
        else:
            skipped_existing += 1

    db.add_log(
        "INFO",
        f"Scanned '{folder}': {added} new video(s) queued, {skipped_existing} already tracked, {len(rejected)} rejected.",
    )
    return {
        "added": added,
        "skipped_existing": skipped_existing,
        "rejected": rejected,
    }
