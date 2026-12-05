# KISM System Architecture

## Target architecture

- **Neon PostgreSQL:** authoritative persistent database shared by the API and Telegram service.
- **Firebase Authentication:** identity provider; FastAPI verifies Firebase ID tokens.
- **FastAPI:** central identity, role and domain API.
- **Telegram service:** Aiogram handlers and compatibility REST API; bot business tables are now stored in Neon, not local SQLite.
- **Telegram account linking:** one-time challenge created for an authenticated Firebase user and consumed by the bot from the actual Telegram sender update.
- **Transactional Outbox:** downstream Firestore projection events, with retry and idempotency support.
- **Firestore:** optional server-published projection for downstream realtime consumers. Flutter has no direct Firestore access in production; client rules are default-deny. Neon owns user profiles and all domain data.

## Implemented in this working revision

1. Added a small asyncpg adapter for the existing bot query style.
2. Replaced bot SQLite schema and access with Neon PostgreSQL tables: `bot_users`, `channels`, `files`, `grades`, `announcements`, and `auth_sessions`.
3. Kept Telegram handlers, inline keyboards, file storage channel behavior, login approval and legacy REST routes.
4. Added the Cloud Run webhook path with secret-header validation; polling remains available for local development.
5. Added two verified Telegram-link paths: a Firebase session can be paired with an approved Telegram login token, and an existing active Firebase account can use a one-time challenge plus `/link CODE`. Challenges are hashed, expire after ten minutes, and are consumed once.
6. Added Flutter UI/API support for Telegram linking and migrated the content, grades, announcements, teachers, streams, class files, chats/messages, notifications, channel configuration, admin-user and profile-edit services to FastAPI/Neon.
7. Added bot-originated outbox projections for grades, announcements, Telegram uploads, channel configuration and linked user-role changes. Chat messages project to the existing nested Firestore path.
8. Added migrations for Telegram linking, bot tables and central user profile fields.
9. Added bot and outbox-job container definitions plus Cloud Run deployment notes; removed the old Render deployment manifest.

## Remaining integration work before production

- Run Dart formatting, Flutter analysis/tests and build on a machine with Flutter SDK.
- Add automated API integration tests and live authorization tests for teacher ownership, chat participants, file visibility and notifications.
- Provision the actual Firebase project, Android app configuration, Neon database and Cloud Run services in the owner's accounts.
- Apply Alembic migrations and complete live end-to-end tests against staging services.

## Operating rule

Do not call the system production-ready or switch user traffic until Flutter analysis/tests/build, live service integration tests and authorization checks pass. No legacy data migration is required for this clean start, but schema creation and deployment configuration are still required.
