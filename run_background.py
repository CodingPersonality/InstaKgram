"""Windowless background launcher for InstaKgram (safe for pythonw.exe / Task Scheduler)."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOG_PATH = DATA_DIR / "server.log"
PID_PATH = DATA_DIR / "server.pid"
HOST = "127.0.0.1"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.getenv("INSTAKGRAM_PORT", "8000"))


def _is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1.0)
        return sock.connect_ex((host, port)) == 0


def _rotate_log_if_large(log_path: Path, max_bytes: int = 5 * 1024 * 1024) -> None:
    if log_path.exists() and log_path.stat().st_size > max_bytes:
        backup = log_path.with_suffix(".log.old")
        if backup.exists():
            backup.unlink()
        log_path.replace(backup)


def main() -> None:
    os.chdir(BASE_DIR)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    _rotate_log_if_large(LOG_PATH)

    # Redirect stdout/stderr before importing uvicorn so pythonw.exe never has None streams
    log_file = LOG_PATH.open("a", encoding="utf-8", buffering=1)
    sys.stdout = log_file
    sys.stderr = log_file

    if _is_port_open(HOST, PORT):
        print(f"[launcher] {HOST}:{PORT} is already listening; skipping duplicate start.")
        return

    PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
    try:
        import uvicorn

        uvicorn.run(
            "app.main:app",
            host=HOST,
            port=PORT,
            log_level="info",
            use_colors=False,
        )
    finally:
        try:
            if PID_PATH.exists() and PID_PATH.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID_PATH.unlink()
        except Exception:
            pass
        log_file.close()


if __name__ == "__main__":
    main()
