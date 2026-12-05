# KISM Central Backend

FastAPI backend using PostgreSQL as the source of truth and Firebase Authentication to verify identity. Firestore is a downstream projection, never the authoritative database.

## Included in this increment
- Firebase ID-token verification with revoked-token checks.
- Server-side user provisioning and Firebase UID mapping.
- Server-owned roles; client role claims are not trusted.
- Initial admin bootstrap using the server-only `ADMIN_FIREBASE_UIDS` allowlist.
- PostgreSQL records for grades, announcements, teachers, streams, class files, subjects, notifications, chats and messages.
- Role-scoped API endpoints, admin user listing and role/status management.
- Transactional outbox insertion for Firestore projections.
- Liveness and readiness checks.

The Telegram bot now uses the same Neon database through its PostgreSQL adapter. Telegram-only app sessions are linked using their approved bot session token plus Firebase ID token; existing Firebase accounts can use the one-time challenge flow. Flutter production services now use the authenticated central API for profiles, content, admin workflows, notifications and chats. Firestore client rules are default-deny; the Admin SDK outbox worker may publish derived projections.

## Local run
```sh
cd backend
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Fill secrets locally, never commit .env
alembic upgrade head
uvicorn app.main:app --reload
```

## Endpoints
`GET /health/live`, `GET /health/ready`, `GET /v1/me`, `PATCH /v1/me/profile`, `GET/POST /v1/records/{kind}`, `PATCH /v1/records/{kind}/{id}`, `GET /v1/chats/{chat_id}/messages`, `GET /v1/chats/unread-count`, `POST /v1/chats/{chat_id}/messages`, `GET /v1/identities/telegram/{telegram_id}`, `GET /v1/admin/users`, `PATCH /v1/admin/users/firebase/{firebase_uid}`, `POST /v1/link/telegram/challenge`, `POST /v1/link/telegram/session`.

Kinds: grades, announcements, teachers, streams, classFiles, fileNotifications, chats, messages, subjects. Academic writes are authorized server-side by role and ownership. Teachers may create/update only their own grades, announcements and teacher-directory entries; administrators manage all records. Private records are owner-scoped. Only admins can change roles or soft-delete records.

## Production
Use Neon pooled connection URL. SQL pool is capped at 3 connections per Cloud Run instance; cap Cloud Run max instances to fit the Neon connection allowance. Store Firebase service-account JSON in Secret Manager. Apply Alembic migrations as a release step, not during application startup. Set a budget alert and review current free-tier quotas; free tiers are limited and not unlimited.
