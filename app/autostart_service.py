"""Silent Windows Task Scheduler helper (uses schtasks.exe with CREATE_NO_WINDOW)."""

from __future__ import annotations

import asyncio
import os
import subprocess
from typing import Any

TASK_NAME = "InstaKgramAutoReels"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _run_schtasks(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["schtasks.exe", *args],
        capture_output=True,
        text=True,
        timeout=10,
        creationflags=CREATE_NO_WINDOW,
    )


def get_autostart_status_sync() -> dict[str, Any]:
    """Query Windows Task Scheduler silently without spawning any console window."""
    if os.name != "nt":
        return {
            "supported": False,
            "installed": False,
            "enabled": False,
            "status": "unsupported",
            "task_name": TASK_NAME,
        }

    proc = _run_schtasks(["/Query", "/TN", TASK_NAME, "/FO", "LIST"])
    if proc.returncode != 0:
        return {
            "supported": True,
            "installed": False,
            "enabled": False,
            "status": "not_installed",
            "task_name": TASK_NAME,
        }

    status_text = "unknown"
    for line in proc.stdout.splitlines():
        if line.lower().startswith("status:"):
            status_text = line.split(":", 1)[1].strip()
            break

    enabled = status_text.lower() != "disabled"
    return {
        "supported": True,
        "installed": True,
        "enabled": enabled,
        "status": status_text,
        "task_name": TASK_NAME,
    }


def set_autostart_enabled_sync(enabled: bool) -> dict[str, Any]:
    """Enable or disable the InstaKgramAutoReels scheduled task silently."""
    if os.name != "nt":
        raise RuntimeError("Windows Task Scheduler is only supported on Windows.")

    flag = "/ENABLE" if enabled else "/DISABLE"
    proc = _run_schtasks(["/Change", "/TN", TASK_NAME, flag])
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "Failed to update scheduled task").strip()
        raise RuntimeError(detail)
    return get_autostart_status_sync()


async def get_autostart_status() -> dict[str, Any]:
    return await asyncio.to_thread(get_autostart_status_sync)


async def set_autostart_enabled(enabled: bool) -> dict[str, Any]:
    return await asyncio.to_thread(set_autostart_enabled_sync, enabled)
