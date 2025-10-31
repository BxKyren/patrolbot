# PatrolBot 🚨

A Discord patrol attendance bot with:
- Optional start time (UK GMT, 24h)
- Live countdown
- Auto DM reminder 10 minutes before start
- Button-based attendance (Attending / Not Attending)
- `/dm_all` to DM users (supports image URL + file attachments)
- Railway-ready deployment

## Quick Deploy (Railway)
1. Push this repo to GitHub.
2. Go to https://railway.app → New Project → Deploy from GitHub → select this repo.
3. In **Variables**, add: `TOKEN = <your_discord_bot_token>`
4. Deploy.

## Discord Developer Portal
- Enable **Server Members Intent** (and Presence if you want)
- Invite your bot with the `applications.commands` scope.

## Local Run (optional)
```
python3 -m pip install -r requirements.txt
export TOKEN=YOUR_BOT_TOKEN
python3 patrolbot.py
```

## Notes
- Commands are synced to a single guild for fast updates. Change `GUILD_ID` in `patrolbot.py` if needed.
- Never commit your token to the repo. Keep it in env vars only.
