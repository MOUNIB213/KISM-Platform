# KISM deployment architecture

KISM is deployed as two Cloud Run services that share one Neon PostgreSQL database:

- `kism-api`: FastAPI identity and application API (`backend/Dockerfile`).
- `kism-telegram`: Telegram bot and compatibility API (`Dockerfile.bot`).

Both services must receive the same `DATABASE_URL` from Secret Manager. The bot
uses PostgreSQL directly through `pg_compat.py`; SQLite is not used and there is
no local-disk persistence requirement. Telegram updates arrive through the
secret-protected webhook, so Cloud Run can scale to zero and wake on requests.

## Required secrets / variables

### Both services
- `DATABASE_URL`: Neon PostgreSQL URL with TLS enabled.

### Telegram service
- `BOT_TOKEN`
- `FIREBASE_PROJECT_ID` and `FIREBASE_SERVICE_ACCOUNT_JSON` (the file API accepts Firebase ID tokens)
- `ADMIN_IDS` (comma-separated Telegram numeric IDs)
- `WEBHOOK_MODE=true`
- `PUBLIC_BASE_URL`: HTTPS Cloud Run service URL
- `TELEGRAM_WEBHOOK_SECRET`: random value of at least 32 characters
- `WEBHOOK_PATH=/telegram/webhook`

### FastAPI service
- `FIREBASE_PROJECT_ID`
- `FIREBASE_SERVICE_ACCOUNT_JSON`
- `ADMIN_FIREBASE_UIDS`: initial administrator Firebase UIDs
- `CORS_ORIGINS`: exact production app/web origins, if applicable

## Build and deploy

Build the API from the repository root using `backend/Dockerfile` with backend
requirements/context adjusted to the backend folder, and deploy it on port 8000.
Build the bot from the repository root using `Dockerfile.bot`; Cloud Run supplies
`PORT`, mapped to `WEB_PORT` by the container command.

Run database migrations (`alembic upgrade head`) before switching traffic.
Build `backend/Dockerfile.worker` as a Cloud Run Job and schedule it with Cloud
Scheduler (for example, once per minute) to drain up to 100 Firestore outbox
events per run. Do not run an always-on worker unless you intentionally accept
the associated instance cost. Then verify `/health/live` and `/health/ready`
on the API and `/api/health` on the Telegram service. Confirm Telegram's webhook
is configured and test `/start`.

## Cost and safety

Neon and Cloud Run free allowances have quotas and can change; they are not an
unlimited always-on guarantee. Configure Google Cloud budget alerts. Store all
secrets in Secret Manager and never commit `.env`, service-account JSON, bot
keys, or signing keys. Use Firestore only for projections/realtime delivery;
PostgreSQL remains the source of truth.

## Current integration boundary

The Telegram bot uses Neon PostgreSQL tables (`bot_users`, `channels`, `files`,
`grades`, `announcements`, `auth_sessions`). FastAPI owns Firebase identity,
roles, profiles, domain records and chat/notification authorization. Flutter's
production services call the central API for these workflows; Firestore client
rules are default-deny and the trusted outbox worker may publish derived
projections. Do not consider production rollout complete until live Neon,
Firebase and Telegram integration tests plus a release APK build pass.

## Example `gcloud` deployment sequence

Replace `PROJECT_ID`, `REGION`, and Artifact Registry repository `kism` with the
values in the owner's Google Cloud project. Create the Artifact Registry repo
and Secret Manager secrets first:

```bash
gcloud artifacts repositories create kism --repository-format=docker --location=REGION
```

The Neon URL should be the runtime-compatible
pooled connection URL; use the direct connection URL for Alembic if required by
Neon's current connection guidance.

```bash
# API image (build context is backend/)
gcloud builds submit backend \
  --tag REGION-docker.pkg.dev/PROJECT_ID/kism/kism-api:latest

gcloud run deploy kism-api \
  --image REGION-docker.pkg.dev/PROJECT_ID/kism/kism-api:latest \
  --region REGION --port 8000 --allow-unauthenticated \
  --max-instances 1 --min 0 \
  --set-secrets DATABASE_URL=KISM_DATABASE_URL:latest,FIREBASE_SERVICE_ACCOUNT_JSON=KISM_FIREBASE_ADMIN_JSON:latest \
  --set-env-vars APP_ENV=production,FIREBASE_PROJECT_ID=YOUR_FIREBASE_PROJECT_ID,ADMIN_FIREBASE_UIDS=YOUR_ADMIN_FIREBASE_UID

# Bot image (build context is repository root)
gcloud builds submit . --config cloudbuild.bot.yaml \
  --substitutions=_IMAGE=REGION-docker.pkg.dev/PROJECT_ID/kism/kism-telegram:latest

# First create the service to obtain its canonical Cloud Run URL.
gcloud run deploy kism-telegram \
  --image REGION-docker.pkg.dev/PROJECT_ID/kism/kism-telegram:latest \
  --region REGION --port 8080 --allow-unauthenticated \
  --max-instances 1 --min 0 \
  --set-secrets DATABASE_URL=KISM_DATABASE_URL:latest,BOT_TOKEN=KISM_TELEGRAM_BOT_TOKEN:latest,TELEGRAM_WEBHOOK_SECRET=KISM_TELEGRAM_WEBHOOK_SECRET:latest,FIREBASE_SERVICE_ACCOUNT_JSON=KISM_FIREBASE_ADMIN_JSON:latest \
  --set-env-vars WEBHOOK_MODE=false,ADMIN_IDS=YOUR_TELEGRAM_ADMIN_ID,FIREBASE_PROJECT_ID=YOUR_FIREBASE_PROJECT_ID

# After obtaining the service URL, switch to webhook mode.
gcloud run services update kism-telegram --region REGION \
  --update-env-vars WEBHOOK_MODE=true,PUBLIC_BASE_URL=YOUR_TELEGRAM_SERVICE_URL,WEBHOOK_PATH=/telegram/webhook
```

Before the first deployment, apply migrations using the backend environment:

```bash
cd backend
DATABASE_URL='YOUR_NEON_DIRECT_OR_MIGRATION_URL' alembic upgrade head
cd ..
```

Build and create the scheduled outbox job (from the `backend/` directory):

```bash
cd backend
gcloud builds submit . --config cloudbuild.worker.yaml \
  --substitutions=_IMAGE=REGION-docker.pkg.dev/PROJECT_ID/kism/kism-outbox-worker:latest
gcloud run jobs create kism-outbox \
  --image REGION-docker.pkg.dev/PROJECT_ID/kism/kism-outbox-worker:latest \
  --region REGION --max-retries 1 --task-timeout 5m \
  --set-secrets DATABASE_URL=KISM_DATABASE_URL:latest,FIREBASE_SERVICE_ACCOUNT_JSON=KISM_FIREBASE_ADMIN_JSON:latest \
  --set-env-vars FIREBASE_PROJECT_ID=YOUR_FIREBASE_PROJECT_ID,OUTBOX_MODE=batch,OUTBOX_BATCH_LIMIT=100
# Run once to validate, then create a Cloud Scheduler job for the run API.
gcloud run jobs execute kism-outbox --region REGION
cd ..
```

Cloud Scheduler should call the Cloud Run Jobs `:run` API using OAuth with a
service account granted `roles/run.invoker` on the job. Do not put service-account JSON, Neon URLs, Telegram tokens,
or webhook secrets in shell history or committed files; use Secret Manager and
an interactive/secure secret-creation workflow.

## Firebase project setup checklist

Firebase projects must be created inside the owner's Google account; this
workspace has no access to create resources in that account. For the new project:

1. Create a Firebase project and register an Android app with package ID
   `com.threeamthree.app`. Add the SHA-1 fingerprint for the release signing
   keystore (and debug key if you test debug builds) before enabling Google sign-in.
2. Enable the Authentication providers used by the app: Email/Password, Google,
   and Anonymous (the last is used only for the Telegram-only session hand-off).
   Configure the Android OAuth client and verify the app's package name/SHA-1.
3. Create the default Cloud Firestore database in the selected region.
4. Add the Firebase Web app configuration values to GitHub Actions secrets:
   `FIREBASE_API_KEY`, `FIREBASE_AUTH_DOMAIN`, `FIREBASE_PROJECT_ID`,
   `FIREBASE_STORAGE_BUCKET`, `FIREBASE_MESSAGING_SENDER_ID`, `FIREBASE_APP_ID`.
5. Create a Firebase Admin service account and store its JSON in Secret Manager
   as `KISM_FIREBASE_ADMIN_JSON`; do not commit the JSON file. Grant the Cloud Run
   runtime service account access to this secret and the required Firestore access
   for the outbox projection worker.
6. Deploy the reviewed rules from the repository root with:

   ```bash
   firebase deploy --project YOUR_FIREBASE_PROJECT_ID --only firestore:rules
   ```

7. Put the initial administrator's Firebase UID in the server-only
   `ADMIN_FIREBASE_UIDS` setting. Do not grant admin status from the client.

The GitHub Actions workflow also needs `KISM_BOT_API_URL` and
`KISM_CENTRAL_API_URL` secrets pointing to the two deployed Cloud Run services,
plus the four Android signing secrets documented in the workflow.
