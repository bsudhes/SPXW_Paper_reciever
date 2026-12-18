# SPXW Paper Trading Receiver

A small Flask webhook receiver for TradingView paper-trading alerts. It stores signals in SQLite and exposes protected endpoints for reviewing signals and recording paper entries/exits.

**Paper trading only. This service does not connect to Robinhood or place orders.**

## Deploy on Render

1. Push these four files to the root of a private GitHub repository.
2. In Render, create a new **Blueprint** from that repository, or create a Web Service using the settings in `render.yaml`.
3. If creating the Web Service manually:
   - Runtime: Python
   - Build command: `pip install -r requirements.txt`
   - Start command: `gunicorn app:app --workers 1 --threads 4 --timeout 30`
   - Add a persistent disk mounted at `/var/data` (1 GB).
4. Add environment variables:
   - `DB_PATH` = `/var/data/spxw_paper_trades.db`
   - `MAX_BUDGET_USD` = `150`
   - `WEBHOOK_TOKEN` = a long random secret
   - `ADMIN_TOKEN` = a different long random secret

Generate secrets locally with:
```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

Do not share either secret in chat or commit them to GitHub.

## TradingView webhook

Set the webhook URL to:

`https://YOUR-SERVICE.onrender.com/tv/YOUR_WEBHOOK_TOKEN`

Use TradingView's **Any alert() function call** trigger for Pine scripts that use `alert()`.

Expected JSON fields include `signal_id`, `engine` (`POWER` or `ASIA`), `right` (`CALL` or `PUT`), `signal`, `setup`, `chart_symbol`, `chart_price`, `estimated_spx`, `expiration`, `strike`, `estimated_premium`, and `bar_time_ms`.

## Admin API

Send the `ADMIN_TOKEN` in the `X-Admin-Token` request header.

- `GET /api/signals?limit=100`
- `GET /api/summary`
- `POST /api/signals/SIGNAL_ID/entry` with `{"entry_premium": 1.25}`
- `POST /api/signals/SIGNAL_ID/exit` with `{"exit_premium": 1.60}`

The receiver deduplicates by `signal_id`. Estimated contract premium is not a live option quote. Confirm actual contract availability and price independently before treating a paper signal as executable.
