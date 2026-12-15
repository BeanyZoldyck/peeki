import json
from datetime import datetime, timezone
from uuid import uuid4

import asyncpg

from peeki.config import ROOT, Settings

HAS_SNAPSHOT = """EXISTS(SELECT 1 FROM snapshots s WHERE s.observation_id=o.id
    AND s.expires_at > now()) AS has_snapshot"""


def utcnow():
    return datetime.now(timezone.utc)


def public(row):
    return dict(row) if row else None


class Pool(asyncpg.Pool):
    # asyncpg waits forever for a timed-out query's server cancel when Neon is
    # unreachable, which froze the vision loop. A bounded release drops the connection.
    release_timeout = 30.0

    async def release(self, connection, *, timeout=None):
        return await super().release(connection, timeout=timeout or self.release_timeout)


class Database:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.pool = None
        self.error = "Neon connection needed"

    async def open(self):
        if not self.settings.database_url:
            return

        async def init(connection):
            await connection.set_type_codec(
                "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
            )

        self.pool = await Pool(
            self.settings.database_url,
            min_size=1,
            max_size=5,
            max_queries=50000,
            max_inactive_connection_lifetime=300.0,
            connect=None,
            setup=None,
            reset=None,
            loop=None,
            connection_class=asyncpg.Connection,
            record_class=asyncpg.Record,
            command_timeout=20,
            statement_cache_size=0,
            init=init,
        )
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(73433599)")
                await conn.execute(
                    "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)"
                )
                for path in sorted((ROOT / "migrations").glob("*.sql")):
                    if not await conn.fetchval(
                        "SELECT 1 FROM schema_migrations WHERE name=$1", path.name
                    ):
                        await conn.execute(path.read_text())
                        await conn.execute("INSERT INTO schema_migrations VALUES ($1)", path.name)
                await conn.execute(
                    "INSERT INTO devices(id,name) VALUES($1,$2) ON CONFLICT(id) DO UPDATE SET name=$2",
                    self.settings.device_id,
                    self.settings.device_name,
                )
        self.error = ""

    def ready(self):
        if self.pool is None:
            raise RuntimeError("Connect Neon using NEON_DATABASE_URL, then restart the server.")
        return self.pool

    async def close(self):
        if self.pool:
            await self.pool.close()

    async def watches(self):
        return [
            dict(r)
            for r in await self.ready().fetch(
                "SELECT * FROM watches WHERE device_id=$1 ORDER BY created_at DESC",
                self.settings.device_id,
            )
        ]

    async def search(self, query="", start=None, end=None, limit=50, before=None):
        rows = await self.ready().fetch(
            f"""SELECT *, {HAS_SNAPSHOT} FROM observations o WHERE device_id=$1
            AND ($2::timestamptz IS NULL OR observed_at >= $2)
            AND ($3::timestamptz IS NULL OR observed_at < $3)
            AND ($4='' OR to_tsvector('english', description || ' ' || change_description)
                 @@ websearch_to_tsquery('english', $4)
                 OR description ILIKE '%' || $4 || '%')
            AND ($6::timestamptz IS NULL OR observed_at < $6)
            ORDER BY observed_at DESC, id DESC LIMIT $5""",
            self.settings.device_id,
            start,
            end,
            query,
            min(max(limit, 1), 100),
            before,
        )
        return [dict(r) for r in rows]

    async def history(self, chat_id):
        rows = await self.ready().fetch(
            "SELECT role, content, created_at FROM conversations WHERE chat_id=$1 ORDER BY id DESC LIMIT 40",
            chat_id,
        )
        return [dict(r) for r in reversed(rows)]

    async def turn(self, chat_id, request_id, role, content):
        await self.ready().execute(
            """INSERT INTO conversations(chat_id,request_id,role,content) VALUES($1,$2,$3,$4)
            ON CONFLICT(chat_id,request_id,role) DO NOTHING""",
            chat_id,
            request_id,
            role,
            content,
        )

    async def enqueue(self, kind, key, payload, conn=None):
        return await (conn or self.ready()).fetchval(
            """INSERT INTO jobs(id,dedupe_key,kind,payload) VALUES($1,$2,$3,$4)
            ON CONFLICT(dedupe_key) DO NOTHING RETURNING id""",
            uuid4(),
            key,
            kind,
            payload,
        )

    async def claim(self):
        await self.ready().execute(
            """UPDATE jobs SET status='failed',error='Retry limit reached after worker interruption'
            WHERE status='running' AND lease_until < now() AND attempts >= 8"""
        )
        row = await self.ready().fetchrow(
            """WITH next AS (
              SELECT id FROM jobs WHERE ((status='pending' AND available_at <= now())
                OR (status='running' AND lease_until < now())) AND attempts < 8
              ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1
            ) UPDATE jobs SET status='running', attempts=attempts+1,
              lease_until=now()+interval '3 minutes', lease_token=$1
              FROM next WHERE jobs.id=next.id RETURNING jobs.*""",
            uuid4(),
        )
        return public(row)
