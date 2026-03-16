# 🦋 NatureID Telegram Bot

A full-featured species identification bot for Telegram.
Send a photo → get instant species ID. Search by name.
Find species near your location. Log your sightings.

---

## What users can do

| Feature | How |
|---|---|
| 📷 Identify any species | Send a photo |
| 🔍 Search by name | Type any common/scientific name |
| 📍 Nearby species | Share location → see what's around |
| 🦋 Browse butterflies | Tap menu button |
| 🌿 Browse plants | Tap menu button |
| 🐦 Browse birds | Tap menu button |
| 📋 Personal sighting log | Log any species you see |
| 🔎 Inline search | Type `@YourBot blue mormon` in any chat |
| ❤️ Donate | `/donate` command |

---

## Setup (5 minutes)

### 1. Create your bot

1. Open Telegram, search **@BotFather**
2. Send `/newbot`
3. Choose a name: `NatureID`
4. Choose a username: `natureid_kerala_bot` (must end in `bot`)
5. Copy the token BotFather gives you

### 2. Configure

```bash
cp .env.example .env
# Edit .env and paste your token
```

### 3. Install and run locally

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
python bot.py
```

You should see: `🦋 NatureID Bot is running…`

Open Telegram, find your bot, send `/start` — it works!

---

## Deploy free (Railway)

1. Push this folder to a GitHub repo
2. Go to [railway.app](https://railway.app) → New Project → Deploy from GitHub
3. Add environment variable: `TELEGRAM_BOT_TOKEN=your_token`
4. Deploy — done. Always-on for $5/month (free trial available)

## Deploy free (Render)

1. Push to GitHub
2. Go to [render.com](https://render.com) → New → Web Service
3. Build command: `pip install -r requirements.txt`
4. Start command: `python bot.py`
5. Add env var `TELEGRAM_BOT_TOKEN`
6. Deploy (free tier — spins down after inactivity)

## Deploy free (Fly.io)

```bash
fly launch
fly secrets set TELEGRAM_BOT_TOKEN=your_token
fly deploy
```

---

## Bot commands to set with BotFather

Send these to @BotFather → `/setcommands`:

```
start - Welcome and main menu
search - Search a species by name
nearby - Find species near your location
sightings - Your personal sighting log
donate - Support NatureID
about - About this project
help - How to use the bot
```

---

## Project structure

```
natureid-bot/
├── bot.py            ← All bot logic
├── requirements.txt  ← Python dependencies
├── .env.example      ← Environment variables template
├── Dockerfile        ← For containerised deployment
└── README.md
```

---

## Extending the bot

### Connect to your FastAPI backend

Replace the direct iNaturalist calls with your own API:

```python
# In bot.py, replace inat_search_text() with:
async def search_species_api(query: str):
    async with httpx.AsyncClient() as client:
        r = await client.get(f"{NATUREID_URL}/api/search", params={"q": query})
        return r.json()["results"]
```

### Add persistent sighting storage

Replace the in-memory `user_sightings` dict with a database call:

```python
import asyncpg  # or use SQLAlchemy async

async def save_sighting(user_id: int, taxon_id: str, notes: str):
    # INSERT INTO sightings ...
    pass
```

### Add photo to sighting log

After `/log`, ask the user to send a photo:

```python
# Use ConversationHandler for multi-step flows
SIGHTING_PHOTO, SIGHTING_NOTES = range(2)
```

---

## Tech stack

- **python-telegram-bot** v21 — async Telegram library
- **httpx** — async HTTP for iNaturalist + Wikipedia APIs
- **iNaturalist API** — free, no key needed for basic use
- **Wikipedia REST API** — free species descriptions
- **python-dotenv** — environment variable management

---

## Data sources

- 🔬 Species identification: [iNaturalist Computer Vision](https://www.inaturalist.org)
- 📖 Descriptions: [Wikipedia REST API](https://en.wikipedia.org/api/rest_v1/)
- 🗺 Observations: [iNaturalist Observations API](https://api.inaturalist.org/v1/docs/)
