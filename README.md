# 🎓 University Notice & Instagram / Telegram Automation

Automated pipeline that monitors university announcements and circulars, converts notices and multi-page PDFs into high-resolution Instagram carousel slides (1080x1350, 4:5 portrait), posts them directly to your Instagram page (via Buffer Official API or direct login), and sends instant notifications (Telegram Bot & Channel / Discord) whenever a new notice is published.

---

## ✨ Features

- 🔍 **Live Monitor**: Checks university announcement boards, notice pages, and circular attachments.
- 📄 **PDF-to-Instagram Conversion**: Automatically converts all pages of uploaded PDFs into crisp 1080x1350 (4:5 portrait) Instagram slides with page counter badges (`1/4`, `2/4`, etc.).
- 🎨 **Branded Card Generator**: If an announcement contains only text (no PDF/image attached), automatically generates a branded graphic flyer.
- 📱 **Instagram Auto-Publishing**:
  - **Buffer Official GraphQL API**: Safe and official publishing without account checkpoint risks.
  - **Direct Login**: Session cookie authentication via `instagrapi` with session persistence.
  - Supports single image posts and multi-page carousels (up to 10 slides).
- 🔔 **Instant Telegram Notifications**:
  - **Telegram Bot & Channel**: Sends real-time push alerts to your phone and posts directly to your university channel with the announcement title, direct links, and the official PDF document attached.
- 🛡️ **Deduplication**: Built-in SQLite database ensures notices are never posted or alerted twice.
- 🌐 **Web Control Dashboard**: Responsive web control center to view notices, preview slides, edit captions, and post with 1 click.

---

## 🚀 Quick Setup for Any University

All settings are fully configurable via `.env`:

### 1. Configure Credentials (`.env`)

```env
# 1. University Branding & Identity
UNIVERSITY_NAME=Your University Name
UNIVERSITY_SHORT_NAME=UNINAME
UNIVERSITY_WEBSITE=https://youruniversity.edu
UNIVERSITY_TAGLINE=Official Notice & Automation Dashboard
UNIVERSITY_CITY=Your City

# 2. Instagram Configuration
INSTAGRAM_ENABLED=true
INSTAGRAM_USERNAME=your_university_handle
INSTAGRAM_PASSWORD=your_password
INSTAGRAM_HASHTAGS=#University #Campus #HigherEducation #Admissions #Notice

# 3. Telegram Configuration
TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=your_bot_token_from_botfather
TELEGRAM_CHAT_ID=your_chat_id, @your_channel_handle
TELEGRAM_CHANNEL=@your_channel_handle

# 4. Buffer API (For Official Instagram Publishing)
USE_BUFFER=true
BUFFER_ACCESS_TOKEN=your_buffer_access_token
BUFFER_CHANNEL_ID=your_buffer_channel_id

# 5. Mode
DRY_RUN=false
```

---

## 🌐 Web Control Dashboard

Launch the web control dashboard:

```bash
./venv/bin/python3 web_app.py
```
Open **[http://localhost:5050](http://localhost:5050)** in your browser.

From the web dashboard:
- 📅 **Filter notices**: Switch between **Today**, **Yesterday**, and **Older (2+ Days)**.
- 🖼️ **Slide Previews**: View the converted 1080×1350 carousel slides right on the screen.
- 📱 **1-Click Instagram Post**: Review/edit captions and post carousels directly to your Instagram account.
- ✈️ **1-Click Telegram Send**: Send any notice with its official PDF attachment directly to your Telegram channel and personal chat.
- 🍪 **Cookie Manager**: Paste fresh session cookies with 1 click.


---

## 🛠️ Terminal Usage

### Test Run (Safe Dry-Run)
Checks the website, downloads PDFs, and prepares carousel images without posting:
```bash
./venv/bin/python3 main.py --dry-run
```

### Run a Single Live Check
Checks for any newly added announcements and publishes them:
```bash
./venv/bin/python3 main.py --check-now
```

### Run as a Continuous Daemon
Runs continuously in the background, checking every 15 minutes:
```bash
./venv/bin/python3 main.py --daemon
```

### Check Database History
View recently processed announcements:
```bash
./venv/bin/python3 main.py --status
```

### Convert Any Specific PDF to Instagram Carousel
Want to manually convert a PDF circular into Instagram slides?
```bash
./venv/bin/python3 main.py --test-pdf "https://sau.int/wp-content/uploads/2026/10/WINTER-PROGRAM-AI-LAW_BROCHURE1.pdf"
```
The slides will be generated in `output/manual_test/`.

---

## ☁️ 24/7 Free Cloud Automation (GitHub Actions)

You don't need to leave your computer running! This repository includes `.github/workflows/sau_monitor.yml`:

1. Push this project to a **Private** GitHub repository.
2. Go to **Settings > Secrets and variables > Actions** in your GitHub repo.
3. Add the following secrets:
   - `INSTAGRAM_USERNAME`
   - `INSTAGRAM_PASSWORD`
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
4. The workflow will automatically check `sau.int` every 30 minutes, process any new notice, post to Instagram, and alert your phone!

---

## 📂 Project Structure

```
sau/
├── config.py              # Environment variables & configuration
├── scraper.py             # Scrapes sau.int notices & download links
├── pdf_processor.py       # Converts PDFs to 1080x1350 Instagram slides
├── instagram_publisher.py # Handles Instagram carousel & photo uploads
├── notifier.py            # Telegram & Discord real-time alerts
├── storage.py             # SQLite deduplication database
├── main.py                # Main CLI runner (dry-run, check, daemon)
├── requirements.txt       # Python dependencies
├── .env.example           # Example config template
└── .github/workflows/     # 24/7 Cloud runner
    └── sau_monitor.yml
```
