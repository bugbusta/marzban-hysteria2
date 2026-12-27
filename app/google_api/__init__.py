"""Google API section of the panel: settings of the Google Drive sync bot, the Telegram bot token / allowed ids, the mirror of the
bot's database, and the access policy engine (active-time timer + hour/day schedule) that both the panel and the bot manage."""
CAPABILITIES = {
    "google_api": 1,
    "access_policy": 1,
    "user_rename": True,
    "user_index": True,
    "mirror": True,
}
