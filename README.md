# Doomsday ticket alert

Every 5 minutes, checks Cinepolis Fun Republic Mall (Coimbatore) for Avengers: Doomsday shows starting 4:30 PM–10 PM on 17 Dec 2026, using District.in and cinepolisindia.com, and sends a Telegram message when a new show appears or a sold-out show frees seats.

- Settings are at the top of `doomsday_alert.py`.
- The Telegram bot token and chat ID are stored as repository secrets (`TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`).
- `state.json` remembers what was already reported, so each show is reported once.
- The workflow does nothing after the last watched date.
