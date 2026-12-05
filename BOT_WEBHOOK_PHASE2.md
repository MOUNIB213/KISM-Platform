# KISM Telegram + Neon integration

## Included

- Existing Aiogram handlers and inline keyboards are retained.
- Telegram webhook validates `X-Telegram-Bot-Api-Secret-Token` using constant-time comparison.
- Local development can use polling with `WEBHOOK_MODE=false`.
- Bot persistence now uses Neon PostgreSQL through `pg_compat.py`; there is no SQLite fallback. Tables are managed by Alembic revision `0004_telegram_bot_tables`.
- Tables: `bot_users`, `channels`, `files`, `grades`, `announcements`, `auth_sessions`.
- `/link CODE` consumes a single-use challenge created by FastAPI for a signed-in Firebase user.

## Required variables

- `DATABASE_URL`: Neon PostgreSQL URL with TLS (`sslmode=require` is normalized for asyncpg).
- `BOT_TOKEN`: Telegram bot token, stored as a hosting secret.
- `ADMIN_IDS`: comma-separated Telegram numeric admin IDs.
- `WEBHOOK_MODE=true` on Cloud Run; `false` for local polling.
- `PUBLIC_BASE_URL`: HTTPS Cloud Run service URL.
- `WEBHOOK_PATH=/telegram/webhook`.
- `TELEGRAM_WEBHOOK_SECRET`: random value of at least 32 characters.
- `WEB_HOST=0.0.0.0`; Cloud Run `PORT` is mapped to `WEB_PORT` by `Dockerfile.bot`.
- `FIREBASE_PROJECT_ID` and `FIREBASE_SERVICE_ACCOUNT_JSON` for Firebase ID-token verification on the Flutter file-pipe endpoints.

Generate a webhook secret locally with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(36))"
```

Never commit `.env`, bot tokens, Firebase service-account JSON, database URLs, or webhook secrets.

## Deployment boundary

The bot's persistent tables are now PostgreSQL-backed and suitable for a Cloud Run container from a persistence standpoint. This does not mean the entire KISM application is ready: Flutter still contains Firestore-backed services, and the FastAPI domain API is not yet the sole path for every app operation. Deploy both services to a staging environment only after setting secrets and applying `alembic upgrade head`.

## Validation status

Python source compilation and SQL placeholder translation were checked locally. No asyncpg package, Neon credentials, Firebase service account, Telegram token, Flutter/Dart SDK, or Cloud Run credentials were available in this environment. Therefore no live database, webhook, Firebase, or APK build test is claimed.
