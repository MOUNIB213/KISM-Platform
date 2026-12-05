"""Small asyncpg adapter for the existing KISM bot query style.

It intentionally supports only the execute/fetch API used by kism.bot.
PostgreSQL is the sole persistent database; no SQLite fallback exists.
"""
from __future__ import annotations

import re
import json
from uuid import uuid4
from typing import Any

import asyncpg
from sqlalchemy.engine import make_url

_pool: asyncpg.Pool | None = None


def _database_dsn() -> str:
    from os import getenv
    raw = getenv("DATABASE_URL", "").strip()
    if not raw:
        raise RuntimeError("DATABASE_URL is required; SQLite is not supported")
    url = make_url(raw)
    if url.drivername in {"postgres", "postgresql", "postgresql+asyncpg"}:
        url = url.set(drivername="postgresql")
    query = dict(url.query)
    sslmode = query.pop("sslmode", None)
    query.pop("channel_binding", None)
    if sslmode and "ssl" not in query:
        query["ssl"] = sslmode
    return url.set(query=query).render_as_string(hide_password=False)


async def init_pool() -> None:
    global _pool
    if _pool is None:
        _pool = await asyncpg.create_pool(
            dsn=_database_dsn(), min_size=1, max_size=3,
            command_timeout=30, max_inactive_connection_lifetime=300,
        )


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def ensure_schema() -> None:
    """Verify Alembic-managed bot tables exist and seed default channels."""
    await init_pool()
    assert _pool is not None
    required = (
        "bot_users", "channels", "files", "grades",
        "announcements", "auth_sessions", "users", "user_identities",
        "telegram_link_challenges", "domain_records", "outbox_events",
    )
    async with _pool.acquire() as conn:
        for table in required:
            exists = await conn.fetchval("SELECT to_regclass($1)", f"public.{table}")
            if exists is None:
                raise RuntimeError(
                    f"Required table {table!r} is missing. Run 'alembic upgrade head' before starting KISM."
                )
        for key, title in (
            ("public_class", "القناة العامة للقسم"),
            ("teachers_only", "قناة الأساتذة الخاصة"),
            ("combined", "القناة المشتركة (أساتذة وتلاميذ)"),
            ("storage", "قناة التخزين الخاصة للملفات"),
        ):
            await conn.execute(
                "INSERT INTO channels(key,title) VALUES($1,$2) ON CONFLICT(key) DO NOTHING",
                key, title,
            )


class RowFactory:
    pass

Row = RowFactory


class Cursor:
    def __init__(self, rows: list[Any] | None = None):
        self._rows = rows or []
        self._index = 0

    async def fetchone(self):
        if self._index >= len(self._rows):
            return None
        row = self._rows[self._index]
        self._index += 1
        return row

    async def fetchall(self):
        rows = self._rows[self._index:]
        self._index = len(self._rows)
        return rows


class Connection:
    def __init__(self, conn):
        self._conn = conn
        self.row_factory = None

    @staticmethod
    def _translate(sql: str) -> str:
        sql = sql.strip()
        ignore_insert = bool(re.search(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", sql, flags=re.I))
        sql = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", sql, flags=re.I)
        if ignore_insert and "ON CONFLICT" not in sql.upper():
            sql = sql.rstrip(";") + " ON CONFLICT DO NOTHING"
        parts = sql.split("?")
        if len(parts) > 1:
            sql = parts[0] + "".join(f"${i}{part}" for i, part in enumerate(parts[1:], 1))
        return sql

    async def execute(self, sql: str, params=()):
        statement = self._translate(sql)
        if re.match(r"^(SELECT|WITH|SHOW)\b", statement, re.I) or re.search(r"\bRETURNING\b", statement, re.I):
            rows = await self._conn.fetch(statement, *(params or ()))
            return Cursor(rows)
        await self._conn.execute(statement, *(params or ()))
        return Cursor()

    async def executescript(self, sql: str):
        await self._conn.execute(sql)

    async def commit(self):
        # asyncpg statements are committed individually unless an explicit
        # transaction is opened; current bot handlers do not span transactions.
        return None

    async def close(self):
        return None


class _ConnectContext:
    def __init__(self):
        self._acquire = None
        self._conn = None

    async def __aenter__(self):
        if _pool is None:
            await init_pool()
        assert _pool is not None
        self._acquire = _pool.acquire()
        self._conn = await self._acquire.__aenter__()
        return Connection(self._conn)

    async def __aexit__(self, exc_type, exc, tb):
        return await self._acquire.__aexit__(exc_type, exc, tb)


def connect(*args, **kwargs):
    return _ConnectContext()

async def consume_telegram_link_code(code: str, telegram_id: int) -> bool:
    """Atomically consume a Firebase-issued code using the Telegram sender ID."""
    import hashlib
    if _pool is None:
        await init_pool()
    assert _pool is not None
    code_hash = hashlib.sha256(code.encode()).hexdigest()
    async with _pool.acquire() as conn:
        async with conn.transaction():
            existing = await conn.fetchrow(
                "SELECT user_id FROM user_identities WHERE provider='telegram' AND provider_subject=$1",
                str(telegram_id),
            )
            if existing:
                return False
            challenge = await conn.fetchrow(
                "UPDATE telegram_link_challenges SET consumed_at=NOW() "
                "WHERE code_hash=$1 AND consumed_at IS NULL AND expires_at>NOW() "
                "AND user_id IN (SELECT id FROM users WHERE status='active' AND is_banned=FALSE) "
                "RETURNING user_id",
                code_hash,
            )
            if not challenge:
                return False
            user_id = challenge["user_id"]
            already_linked = await conn.fetchrow(
                "SELECT id FROM user_identities WHERE user_id=$1 AND provider='telegram' LIMIT 1",
                user_id,
            )
            if already_linked:
                return False
            inserted = await conn.fetchrow(
                "INSERT INTO user_identities(user_id,provider,provider_subject) "
                "VALUES($1,'telegram',$2) ON CONFLICT DO NOTHING RETURNING id",
                user_id, str(telegram_id),
            )
            if not inserted:
                return False
            firebase_identity = await conn.fetchrow(
                "SELECT provider_subject FROM user_identities "
                "WHERE user_id=$1 AND provider='firebase' LIMIT 1",
                user_id,
            )
            if firebase_identity:
                event_payload = {
                    "collection": "identities",
                    "document_id": f"tg_{telegram_id}",
                    "data": {
                        "firebaseUid": firebase_identity["provider_subject"],
                        "telegramId": telegram_id,
                    },
                }
                await conn.execute(
                    "INSERT INTO outbox_events(id,event_type,aggregate_type,aggregate_id,payload) "
                    "VALUES($1,$2,$3,$4,$5)",
                    uuid4(), "identity.linked", "telegram_identity",
                    str(telegram_id), json.dumps(event_payload),
                )
            await conn.execute(
                "INSERT INTO bot_users(telegram_id,role,real_name) "
                "SELECT $1, role, display_name FROM users WHERE id=$2 "
                "ON CONFLICT(telegram_id) DO UPDATE SET role=EXCLUDED.role, "
                "real_name=CASE WHEN bot_users.real_name='' THEN EXCLUDED.real_name ELSE bot_users.real_name END",
                telegram_id, user_id,
            )
    return True


async def linked_firebase_identity_for_telegram(telegram_id: int):
    """Return (central user UUID, Firebase UID) for a linked Telegram ID."""
    if _pool is None:
        await init_pool()
    assert _pool is not None
    async with _pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT t.user_id, f.provider_subject AS firebase_uid "
            "FROM user_identities t JOIN user_identities f ON f.user_id=t.user_id "
            "WHERE t.provider='telegram' AND t.provider_subject=$1 AND f.provider='firebase' LIMIT 1",
            str(telegram_id),
        )
        return (row["user_id"], row["firebase_uid"]) if row else (None, None)


async def linked_user_for_firebase(firebase_uid: str):
    if _pool is None:
        await init_pool()
    assert _pool is not None
    async with _pool.acquire() as conn:
        return await conn.fetchval(
            "SELECT user_id FROM user_identities WHERE provider='firebase' AND provider_subject=$1",
            firebase_uid,
        )


async def project_record(kind: str, external_id: str, payload: dict, owner_user_id=None):
    """Persist a bot-originated item in the shared domain store and outbox."""
    import json
    from datetime import datetime, timezone
    if _pool is None:
        await init_pool()
    assert _pool is not None
    record_id = uuid4()
    now = datetime.now(timezone.utc)
    data = {**payload, "recordId": str(record_id)}
    if owner_user_id is not None:
        data["ownerUserId"] = str(owner_user_id)
    event_payload = {
        "collection": kind,
        "document_id": external_id,
        "data": data,
    }
    async with _pool.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO domain_records(id,kind,owner_user_id,external_id,payload,created_at,updated_at,is_deleted) "
                "VALUES($1,$2,$3,$4,$5::jsonb,$6,$6,FALSE)",
                record_id, kind, owner_user_id, external_id, json.dumps(payload), now,
            )
            await conn.execute(
                "INSERT INTO outbox_events(id,event_type,aggregate_type,aggregate_id,payload) "
                "VALUES($1,$2,$3,$4,$5::jsonb)",
                uuid4(), f"{kind}.created", kind, str(record_id), json.dumps(event_payload),
            )
    return record_id

async def sync_linked_profile_from_bot(telegram_id: int, *, role: str | None = None, subject: str | None = None, is_banned: bool | None = None) -> bool:
    """Propagate trusted bot-admin changes to the central user and Firestore projection."""
    import json
    if _pool is None:
        await init_pool()
    assert _pool is not None
    async with _pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT u.id,u.email,u.display_name,u.stream,u.subject,u.status,u.role,u.is_banned,f.provider_subject AS firebase_uid "
                "FROM user_identities t JOIN user_identities f ON f.user_id=t.user_id AND f.provider='firebase' "
                "JOIN users u ON u.id=t.user_id WHERE t.provider='telegram' AND t.provider_subject=$1 LIMIT 1",
                str(telegram_id),
            )
            if not row:
                return False
            new_role = role or row["role"]
            new_subject = subject if subject is not None else row["subject"]
            new_status = ("banned" if is_banned else "active") if is_banned is not None else row["status"]
            new_banned = bool(is_banned) if is_banned is not None else bool(row["is_banned"])
            await conn.execute(
                "UPDATE users SET role=$1,subject=$2,status=$3,is_banned=$4,updated_at=NOW() WHERE id=$5",
                new_role, new_subject, new_status, new_banned, row["id"],
            )
            data = {
                "uid": row["firebase_uid"], "email": row["email"] or "",
                "realName": row["display_name"] or "", "role": new_role,
                "stream": row["stream"] or "", "subject": new_subject or "",
                "status": "ok" if new_status == "active" else new_status,
            }
            await conn.execute(
                "INSERT INTO outbox_events(id,event_type,aggregate_type,aggregate_id,payload) "
                "VALUES($1,$2,$3,$4,$5::jsonb)",
                uuid4(), "user.bot_admin_updated", "user", str(row["id"]),
                json.dumps({"collection":"users","document_id":row["firebase_uid"],"data":data}),
            )
    return True

async def upsert_projected_record(kind: str, external_id: str, payload: dict, owner_user_id=None):
    """Upsert a stable projected record and enqueue its Firestore projection."""
    import json
    from datetime import datetime, timezone
    if _pool is None:
        await init_pool()
    assert _pool is not None
    async with _pool.acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow(
                "SELECT id FROM domain_records WHERE kind=$1 AND external_id=$2 AND is_deleted=FALSE FOR UPDATE",
                kind, external_id,
            )
            if row:
                record_id = row["id"]
                await conn.execute(
                    "UPDATE domain_records SET payload=$1::jsonb,updated_at=NOW(),owner_user_id=COALESCE($2,owner_user_id) WHERE id=$3",
                    json.dumps(payload), owner_user_id, record_id,
                )
                event_type = f"{kind}.updated"
            else:
                record_id = uuid4()
                now = datetime.now(timezone.utc)
                await conn.execute(
                    "INSERT INTO domain_records(id,kind,owner_user_id,external_id,payload,created_at,updated_at,is_deleted) "
                    "VALUES($1,$2,$3,$4,$5::jsonb,$6,$6,FALSE)",
                    record_id, kind, owner_user_id, external_id, json.dumps(payload), now,
                )
                event_type = f"{kind}.created"
            data = {**payload, "recordId": str(record_id)}
            if owner_user_id is not None:
                data["ownerUserId"] = str(owner_user_id)
            await conn.execute(
                "INSERT INTO outbox_events(id,event_type,aggregate_type,aggregate_id,payload) VALUES($1,$2,$3,$4,$5::jsonb)",
                uuid4(), event_type, kind, str(record_id),
                json.dumps({"collection":kind,"document_id":external_id,"data":data}),
            )
    return record_id


async def sync_bot_channels_projection() -> None:
    if _pool is None:
        await init_pool()
    assert _pool is not None
    async with _pool.acquire() as conn:
        rows = await conn.fetch("SELECT key,title,invite_link FROM channels")
    channels = {row["key"]: row for row in rows}
    public = channels.get("public_class")
    teachers = channels.get("teachers_only")
    await upsert_projected_record(
        "config", "channels",
        {
            "publicTitle": public["title"] if public else "",
            "publicInvite": public["invite_link"] if public else "",
            "teachersTitle": teachers["title"] if teachers else "",
            "teachersInvite": teachers["invite_link"] if teachers else "",
        },
    )
