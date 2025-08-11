# MF Collages

Two ways to run your Mindfolk collage bot:

## 1) Gateway Bot (discord.py) — no public key needed
- Commands: `!collage3` and `!collage9`
- Caches your collection from Helius on startup
- Builds 3×3 or 9×9 collages by Mindfolk numbers, with a larger center image

### Setup
```bash
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# edit .env with your keys
python bot.py
```

## 2) HTTP Interactions (FastAPI) — uses your Discord Public Key
- Slash commands: `/collage3` and `/collage9` (string option `numbers`)
- Verify requests with your Discord Public Key
- Edit Interactions Endpoint URL in Developer Portal

### Run
```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements_server.txt
cp .env.example .env
# edit .env
uvicorn server:app --host 0.0.0.0 --port 8000
```

---

## Environment
Create `.env` from `.env.example` and fill in:
```
DISCORD_TOKEN=your_bot_token_if_using_gateway
DISCORD_PUBLIC_KEY=your_public_key_if_using_http
HELIUS_API_KEY=your_helius_api_key
UPDATE_AUTHORITY=FoLKcxYogtAJxFupj63oEpovopznRPiRWBjkyfwSkVVr
```

## Usage

### Gateway bot
In any channel the bot can read/write:
```
!collage3 101 202 303 404 505 606 707 808 2920
!collage9 1 2 3 4 5 6 7 8 9
```

### HTTP slash commands
- Create two application commands in your app:
  - `/collage3` with a **string** option `numbers`
  - `/collage9` with a **string** option `numbers`
- Then call:
```
/collage3 numbers: 101,202,303,404,505,606,707,808,2920
/collage9 numbers: 1,2,3,4,5,6,7,8,9
```

## Notes
- If fewer than needed numbers are provided, images repeat to fill the grid.
- Adjust `center_scale` and `tile` for the size/pop of the center image and output resolution.
- The bot caches Helius results to reduce API calls.
