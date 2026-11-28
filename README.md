# Multimodal Job Scout

An automated AI scout that monitors Facebook groups for job postings, gigs, and casting calls—analyzing both **post text and attached images/flyers**—and sends matching opportunities directly to **Telegram**.

It can be configured in minutes to hunt for **any type of job or opportunity** (freelance gigs, tech roles, design/creative work, apartments, local services, etc.) in any language.

---

## Architecture

```text
[Facebook Groups] ──▶ Playwright (System Chrome + Persistent Profile)
                           │
                           ▼
               Text + Image Extraction (DOM Cleanup & Flyer Download)
                           │
                           ▼
             SQLite State Store (Deduplication, Cooldowns, Retention)
                           │
                           ▼
              Gemini Multimodal Filter (Text + Flyer Vision Scoring)
                           │
                           ▼
                Telegram Bot Alert (Formatted Match + Direct Link)
```

## Features

- **Multimodal AI Filtering:** Uses Gemini to read both the post copy and attached flyers/screenshots, filtering out spam, self-promotion, and irrelevant posts based on your custom criteria.
- **Persistent Facebook Session:** Uses your local Chrome browser profile so you only log in once—no passwords stored in config files.
- **Instant Telegram Alerts:** Sends clean, formatted job summaries with direct links to matching posts.
- **Smart Deduplication & Cooldowns:** Tracks seen posts and delivery history in a local SQLite database (`data/state.db`) so you never receive duplicate alerts.
- **One-Click Mac Launchers:** Includes double-clickable `.command` scripts for logging into Facebook and running manual scans without using the terminal.

---

## Project Structure

```text
multimodal-job-scout/
├── config/
│   ├── criteria.example.json  # Example target job criteria & scoring rules
│   └── sources.example.json   # Example list of Facebook groups to monitor
├── scripts/                 # Double-clickable .command launchers for macOS
├── src/
│   ├── collectors/
│   │   └── facebook.py      # Playwright + Chrome group scraper & lock cleanup
│   ├── main.py              # Main runner, logging, and CLI flags
│   └── ...                  # AI analyzer, SQLite state store, Telegram notifier
├── .env.example             # Template for API keys and Telegram credentials
├── requirements.txt         # Python dependencies
└── README.md

```

---

## Setup Guide (macOS)

### 1. Prerequisites

* **macOS** with **Google Chrome** installed
* **Python 3.10+**
* A **Gemini API Key** (from Google AI Studio)
* A **Telegram Bot Token** (from `@BotFather`) and your **Telegram Chat ID**

### 2. Install Dependencies

Open Terminal inside the project folder and run:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium

```

### 3. Configure Environment Variables

Copy the example environment file and add your keys:

```bash
cp .env.example .env

```

Edit `.env` and fill in your credentials:

```env
GEMINI_API_KEY=your_gemini_api_key_here
TELEGRAM_BOT_TOKEN=your_telegram_bot_token_here
TELEGRAM_CHAT_ID=your_telegram_chat_id_here

```

### 4. Customize What Jobs You Want
Copy the example configuration files to create your personal local configs:

```bash
cp config/sources.example.json config/sources.json
cp config/criteria.example.json config/criteria.json
```
1. Add your Facebook groups in config/sources.json:

- Set "url" to each group's URL and "enabled": true.

2. Define your target roles and filters in config/criteria.json:

- Update your role description, skills, location, experience level, languages, and dealbreakers so the AI only alerts you on relevant matches.


*(Make sure `config/sources.json` and `config/criteria.json` are listed in your `.gitignore`—and match the exact filenames `src/main.py` loads—so personal configs stay private on each user's Mac.)*



### 5. Log Into Facebook (One-Time Setup)

Double-click the **`Re-login Facebook.command`** launcher (or run in Terminal):

```bash
source .venv/bin/activate
python -m src.main --login

```

A Chrome window will open. Log into your Facebook account normally, then **close the browser window** to save your session locally in `data/fb_profile/`.

*(Note: The first time you double-click a `.command` file on macOS, you may need to right-click it and select **Open**, or run `chmod +x scripts/*.command` once in Terminal.)*

---

## Usage

### Run a Scan Manually

Double-click **`Run Agent Now.command`**, or run via Terminal:

```bash
source .venv/bin/activate
python -m src.main --force

```

### Useful CLI Options

* `python -m src.main --login` — Open Chrome to log into Facebook or refresh an expired session.
* `python -m src.main --force` — Run a scan immediately, ignoring the regular cooldown window.
* `python -m src.main --headed` — Run with a visible browser window for troubleshooting.
* `python -m src.main --limit-groups 2` — Scan only the first 2 enabled groups (helpful when testing new criteria).

### Optional: Automatic Background Schedule (`launchd`)

To run the scout automatically every few hours on macOS, create a `launchd` `.plist` in `~/Library/LaunchAgents/` pointing to `.venv/bin/python -m src.main` inside your project folder.

---

## Troubleshooting

* **Facebook session expired or security check:** Run `--login` (or double-click `Re-login Facebook.command`). Stale browser lock files are cleared automatically before opening Chrome.
* **0 posts collected from a group:** Make sure your Facebook account is an approved member of that group and avoid running many back-to-back manual tests in a short period, as Facebook may temporarily throttle feed loading.
* **Logs:** Check `logs/agent.log` (automatically rotated daily, keeping the last 14 days) for detailed run history and filter decisions.

---

## Privacy & Security

* Your `.env` file, Facebook browser profile (`data/fb_profile/`), SQLite database (`data/state.db`), and logs (`logs/`) are excluded via `.gitignore` and never committed to Git.