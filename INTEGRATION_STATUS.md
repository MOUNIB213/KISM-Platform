# KISM integration status

## Implemented in the working source

- Neon PostgreSQL is the only authoritative database for user profiles, roles, bot tables and app domain records.
- Fresh Alembic schema includes users/identities, domain records, outbox, Telegram link challenges and the bot's channels/files/grades/announcements/auth sessions tables. No legacy SQLite data import is required.
- Telegram bot uses the shared Neon database through `pg_compat.py`; polling is local-development-only and Cloud Run uses a secret-protected Telegram webhook.
- FastAPI verifies Firebase ID tokens, provisions Neon users, applies server-side role/status checks and exposes profile, content, user-management, chat, notification and Telegram-link APIs.
- Flutter production service paths use the central API for auth profiles, grades, announcements, teachers, streams, class files, chats/messages, unread counts, file notifications, channels and admin workflows.
- Firebase Firestore client rules are default-deny. The Admin SDK outbox worker can publish derived projections with retry/backoff.
- Bot and app updates are synchronized for linked user roles/profile fields, grade/announcement records, class-file metadata and channel configuration.
- Telegram account linking uses either an approved Telegram login session plus Firebase ID token, or a short-lived single-use challenge consumed by the real Telegram sender.

## Checks completed in this workspace

- Python source compilation and AST parsing: passed.
- PostgreSQL placeholder translation smoke checks: passed.
- Neon URL normalization smoke check: passed.
- Alembic revision-chain static check: passed.
- GitHub Actions workflow YAML parse: passed.
- Dart delimiter scan: passed (this is not a Dart compiler or analyzer).
- Secret-pattern scan and local-secret file scan: no matches.

## Checks still required before production

The current workspace does not contain the required live credentials or toolchains, so these are not claimed as passed:

1. Install Flutter SDK and run `dart format`, `flutter analyze`, `flutter test`, then build the signed release APK through GitHub Actions.
2. Install backend/bot requirements in the deployment environment and run Alembic migrations against the new Neon database.
3. Configure the Firebase project, Android app, Authentication providers, SHA-1 fingerprint, Firestore database/rules and Admin service account.
4. Deploy FastAPI, Telegram webhook service and scheduled Outbox Cloud Run Job; configure Secret Manager and budget alerts.
5. Run live tests for login/approval, Telegram linking, role changes, file upload/download/private access, grades, announcements, chats/read receipts, notifications and channel settings.

The source archive is a complete working revision for review and CI, not a claim that cloud resources have already been provisioned or that live services are running.
