# InstaKgram — Automated Instagram Reels Publisher

A local-first **FastAPI** web application that scans a folder of videos, generates context-aware captions and hashtags using **Google Gemini**, and publishes Reels to **Instagram** one by one through Meta's official **Instagram Graph API** with built-in rate-limit safety.

Built to run **100% free of hosting or third-party scheduling fees** on your own machine.

---

## Dashboard Preview

![InstaKgram Dashboard Preview](docs/dashboard-preview.png)

---

## Key Features

- **Local Folder Scanner & Deduplication**
  - Scans `.mp4` and `.mov` files with natural filename sorting and file-size validation (up to Meta's 1 GB Reels limit).
  - Computes partial SHA-256 fingerprints in SQLite (`data/instakgram.db`) so already-published videos are never uploaded twice.
- **Multimodal Video Understanding (Google Gemini)**
  - Streams each video directly to Gemini (`gemini-3.5-flash-lite`, with automatic fallback & retry on transient socket resets) using `google-genai` — no FFmpeg installation required.
  - Generates structured JSON (`caption` + normalized `#hashtags`), respects Instagram's 2,200-character limit, and cleans up remote temporary files immediately after generation.
- **Official Meta Resumable Reels Upload**
  - Implements Meta's 4-step Graph API pipeline (`POST /{ig_user_id}/media` with `upload_type=resumable` → binary chunk streaming to `rupload.facebook.com` → container status polling → `POST /{ig_user_id}/media_publish`).
  - Handles non-ASCII / stylized Unicode filenames safely via binary file streams.
- **Safer Rate-Limiting & Fixed Delay Scheduler**
  - Queries `GET /{ig_user_id}/content_publishing_limit` live before publishing.
  - Enforces a configurable daily safety cap (default `9` per rolling 24h, automatically capped at `<= 85%` of Meta's live quota) plus a fixed inter-upload cooldown (default `25` minutes).
- **Web Dashboard & Silent Windows Auto-Start**
  - Single-page dashboard (`http://127.0.0.1:8000`) with queue filtering, live logs, in-browser video preview, caption/hashtag editor, and bulk `Re-Queue All Failed`.
  - Windowless Windows Task Scheduler integration (`pythonw.exe` + `schtasks.exe` with `CREATE_NO_WINDOW`) with an in-UI auto-start toggle and shutdown control.

---

## Tech Stack

- **Backend:** Python 3.11+, FastAPI, Uvicorn, Pydantic, SQLite
- **AI / Multimodal:** Google GenAI SDK (`google-genai`)
- **HTTP & Streaming:** `httpx` (async streaming uploads & mockable transport)
- **Frontend:** Vanilla HTML5 / CSS3 / JavaScript
- **Testing:** `pytest`, `pytest-asyncio`, FastAPI `TestClient`, `httpx.MockTransport`

---

## Project Structure

```text
InstaKgram/
├── app/
│   ├── main.py                # FastAPI routes & static web serving
│   ├── config.py              # Environment + SQLite runtime configuration & safety math
│   ├── database.py            # SQLite persistence (videos, settings, activity logs)
│   ├── scanner.py             # Local folder scanner & file fingerprinting
│   ├── gemini_service.py      # Gemini video upload, structured captioning & retries
│   ├── instagram_service.py   # Meta Graph API & rupload.facebook.com resumable client
│   ├── worker.py              # Sequential async background scheduler with safety gates
│   ├── autostart_service.py   # Silent Windows Task Scheduler helper (CREATE_NO_WINDOW)
│   └── static/                # Web UI (index.html, style.css, app.js)
├── scripts/
│   └── setup_autostart.ps1    # Windows Task Scheduler installer/manager
├── tests/
│   └── test_app.py            # Unit & integration tests (mocked Gemini/Meta transports)
├── run_background.py          # Windowless pythonw launcher with log rotation
├── SETUP_GUIDE.md             # Step-by-step Gemini & Meta Developer setup instructions
└── pyproject.toml
```

---

## Quick Start

1. **Install dependencies** (using [`uv`](https://docs.astral.sh/uv/)):
   ```powershell
   uv sync
   ```

2. **Configure API credentials** (optional `.env`, or enter directly in the Web UI):
   - Follow [SETUP_GUIDE.md](SETUP_GUIDE.md) to get a free **Google Gemini API Key** and **Meta Instagram Graph API** credentials.
   - Optionally copy `.env.example` to `.env` and fill in your values.

3. **Run the server:**
   ```powershell
   uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
   ```
   Open **http://127.0.0.1:8000** in your browser.

4. *(Optional, Windows)* **Run silently on login:**
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\setup_autostart.ps1 -Action Install
   powershell -ExecutionPolicy Bypass -File scripts\setup_autostart.ps1 -Action Start
   ```

---

## Running Tests

```powershell
uv run pytest -v
```
