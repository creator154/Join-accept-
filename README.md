# Telegram Auto Join-Request Approver

This bot automatically approves Telegram group/channel join requests.

## Telegram setup

1. Create a bot with `@BotFather` and copy its token.
2. Add the bot as an administrator to the target group/channel.
3. Give it permission to **Invite Users via Link** (this is required to approve join requests).
4. Create an invite link with **Approve New Members** enabled.

## Run locally or in Termux

```bash
pip install -r requirements.txt
export BOT_TOKEN="YOUR_BOT_TOKEN"
python bot.py
```

To limit it to specific chats:

```bash
export ALLOWED_CHAT_IDS="-1001234567890,-1009876543210"
```

## Deploy on Heroku

Create a worker app, upload these files, then set the config var:

```text
BOT_TOKEN=YOUR_BOT_TOKEN
```

The `Procfile` starts the bot as a worker.

Never publish the bot token in code or screenshots. If it gets exposed, regenerate it immediately with `@BotFather`.
