# InstaKgram Auto-Reels — Free Setup Guide

This guide walks you through setting up everything **for \$0** so InstaKgram can analyze your local videos with **Google Gemini (Free Tier)** and upload them one by one to **Instagram Reels** via Meta's official Graph API.

---

## Step 1: Get a Free Google Gemini API Key
1. Go to [Google AI Studio](https://aistudio.google.com/apikey) and sign in with your Google account.
2. Click **Create API key** and copy it.
3. Keep it handy—you will paste it into the InstaKgram Web UI (or `.env` as `GEMINI_API_KEY`).

---

## Step 2: Prepare Your Instagram & Facebook Accounts (Free)
Because InstaKgram uploads local `.mp4` / `.mov` files directly from your PC using Meta's Resumable Upload (`rupload.facebook.com`), Meta requires:
1. **Switch Instagram to a Professional Account (Business):**
   - Open the Instagram mobile app → **Settings and activity** → **Account type and tools** → **Switch to professional account**.
   - Choose **Business** (recommended by Meta for full Content Publishing API support).
2. **Link your Instagram Business Account to a Facebook Page:**
   - If you don't have a Facebook Page, create a free one in Facebook (you don't have to post on it).
   - In **Instagram Settings → Account Center / Business tools** (or Facebook Page **Settings → Linked Accounts → Instagram**), connect your Instagram Business account to that Facebook Page.

---

## Step 3: Create a Free Meta Developer App & Get Your Token
1. Go to [Meta for Developers](https://developers.facebook.com/) and sign in with your Facebook account (register as a developer if prompted — it's free).
2. Click **My Apps** → **Create App**.
3. Choose **Other** (or **Authenticate and request data from users with Facebook Login**) → select **Business** app type → enter an App Name (e.g. `MyReelsUploader`) → **Create App**.
4. On the App Dashboard, add the **Facebook Login for Business** (or **Instagram Graph API**) product if not already added.
5. Open **Tools → Graph API Explorer** (`https://developers.facebook.com/tools/explorer/`):
   - In the top-right **Meta App** dropdown, select the app you just created.
   - Under **User or Page**, click **Generate Access Token**.
   - Grant these permissions when prompted:
     - `instagram_basic`
     - `instagram_content_publish`
     - `pages_show_list`
     - `pages_read_engagement`
     - `business_management` (if your Page is in a Meta Business Portfolio)
   - Select the Facebook Page linked to your Instagram Business account and approve.

### Find Your `IG_USER_ID`
In Graph API Explorer, run a `GET` query:
```text
me/accounts?fields=id,name,instagram_business_account
```
Look in the JSON response for `instagram_business_account.id` (a long number like `17841400000000000`). That is your **`IG_USER_ID`**.

### (Recommended) Exchange for a 60-Day Long-Lived Token
Short-lived tokens from Graph API Explorer expire in ~1–2 hours. To extend it to **60 days** for free:
1. In your Meta App Dashboard → **App settings → Basic**, copy your **App ID** and **App Secret**.
2. Open this URL in your browser (or run via `curl`), replacing the placeholders:
   ```text
   https://graph.facebook.com/v22.0/oauth/access_token?grant_type=fb_exchange_token&client_id=YOUR_APP_ID&client_secret=YOUR_APP_SECRET&fb_exchange_token=YOUR_SHORT_LIVED_TOKEN
   ```
3. Copy the returned `access_token` — that is your 60-day **`IG_ACCESS_TOKEN`**.

> **Note:** Because your Meta App is in **Development Mode**, you can publish directly to your own Instagram Business account (the app admin/tester account) without needing Meta App Review.

---

## Step 4: Run InstaKgram Locally
In `d:\CODING\InstaKgram`:

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Then open **http://127.0.0.1:8000** in your browser:
1. Paste your **Folder Path** (e.g., `D:\Videos\Reels`) and click **Scan Folder**.
2. Paste your **Gemini API Key**, **Instagram Business User ID**, and **Meta Access Token**.
3. Set your **Safe Max Uploads per 24h** (default `8`, and automatically capped at `<= 85%` of Meta's live `content_publishing_limit`) and **Fixed Delay Between Uploads** (default `90` minutes).
4. Click **Save Settings** → **Test Meta Connection** to verify your Instagram account & live daily quota.
5. Click **Start Auto-Upload**. InstaKgram will process each video one by one: analyze the video with Gemini, write the caption + hashtags, upload to Instagram Reels, and wait for the fixed delay before the next video.

---

## Reel Video Compatibility Tips
Meta's Graph API accepts `.mp4` and `.mov` files up to **1 GB**, **3 seconds to 15 minutes**, **H.264/HEVC video**, and **AAC audio** (9:16 vertical recommended). If Meta rejects a video during processing, check the error message in the queue card.
