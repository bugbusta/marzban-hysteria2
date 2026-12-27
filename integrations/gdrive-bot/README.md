# Google Drive bot (unified with the panel)
Runs as the `gdrive-bot` service of the panel's docker-compose (same image, `python supervisor.py`).
Nothing to type: the panel creates the `google-bot` admin and writes `/var/lib/marzban/gdrive-bot/config.json`.
Bot token, Telegram IDs and Drive keys are entered in the dashboard (menu -> Google API). Data: `/var/lib/marzban/gdrive-bot/data.db`
(included in `marzban backup`). Update: `marzban update` / panel -> System -> Updates updates panel and bot together.
