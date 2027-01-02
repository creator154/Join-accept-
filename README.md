# Natural English–Hindi PDF Telegram Bot

Send an English, selectable-text PDF to the bot. It preserves the exact original English page on the left and places fluent, teacher-style Hindi on the right.

## Run

```bash
cp .env.example .env
# Add BOT_TOKEN and OPENAI_API_KEY to .env
pip install -r requirements.txt
python bot.py
```

Scanned/image PDFs need OCR and are not processed by this first version.

## Heroku deploy

```bash
heroku login
heroku create your-pdf-bot-name
heroku config:set BOT_TOKEN="123:ABC" OPENAI_API_KEY="sk-..."
git init
git add .
git commit -m "Initial PDF translation bot"
git push heroku main
heroku ps:scale worker=1
heroku logs --tail --dyno worker
```

Do not put `.env` or API keys in GitHub. Heroku Config Vars are used for secrets.
