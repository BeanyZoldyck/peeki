"""Erase Peeki's memory for a clean test slate.

Removes visual logs, inference records, conversation context and queued
notifications, then bumps the device memory epoch so a reply being composed
cannot resurface forgotten content. The device row is always kept. Watches are
kept by default (with their active/notification state cleared) unless
--include-watches is given.

Stop the agent (and ideally the server) before running, and restart them after,
so their in-memory frame and conversation caches are dropped.

    uv run scripts/reset_memory.py --dry-run
    uv run scripts/reset_memory.py            # interactive confirmation
    uv run scripts/reset_memory.py --yes
    uv run scripts/reset_memory.py --include-watches --yes
"""

import argparse
import asyncio
import sys
from pathlib import Path

import asyncpg
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
DEVICE_TABLES = ("observations", "inference_runs", "privacy_events")
GLOBAL_TABLES = ("conversations", "jobs")


def load_env():
    return {**dotenv_values(ROOT / ".env"), **dotenv_values(ROOT / ".env.local")}


async def gather_counts(conn, device_id, include_watches):
    counts = {}
    for table in DEVICE_TABLES:
        counts[table] = await conn.fetchval(
            f"SELECT count(*) FROM {table} WHERE device_id=$1", device_id
        )
    for table in GLOBAL_TABLES:
        counts[table] = await conn.fetchval(f"SELECT count(*) FROM {table}")
    if include_watches:
        counts["watches"] = await conn.fetchval(
            "SELECT count(*) FROM watches WHERE device_id=$1", device_id
        )
    return counts


async def wipe(conn, device_id, include_watches):
    for table in DEVICE_TABLES:
        await conn.execute(f"DELETE FROM {table} WHERE device_id=$1", device_id)
    for table in GLOBAL_TABLES:
        await conn.execute(f"DELETE FROM {table}")
    if include_watches:
        await conn.execute("DELETE FROM watches WHERE device_id=$1", device_id)
    else:
        # Kept watches must not stay latched active, or they never re-notify.
        await conn.execute(
            "UPDATE watches SET active=false, last_matched_at=NULL WHERE device_id=$1",
            device_id,
        )
    return await conn.fetchval(
        "UPDATE devices SET memory_epoch=memory_epoch+1 WHERE id=$1 RETURNING memory_epoch",
        device_id,
    )


def confirm(device_id, include_watches):
    scope = "and all watches" if include_watches else "keeping watches"
    print(f"About to erase Peeki memory for device '{device_id}' ({scope}).")
    print("This cannot be undone.")
    return input("Type 'reset' to continue: ").strip().lower() == "reset"


async def reset(args, dsn, device_id):
    conn = await asyncpg.connect(dsn, statement_cache_size=0)
    try:
        transaction = conn.transaction()
        await transaction.start()
        try:
            counts = await gather_counts(conn, device_id, args.include_watches)
            epoch = None
            if args.dry_run:
                await transaction.rollback()
            else:
                epoch = await wipe(conn, device_id, args.include_watches)
                await transaction.commit()
        except BaseException:
            await transaction.rollback()
            raise
    finally:
        await conn.close()
    return counts, epoch


def report(args, device_id, counts, epoch):
    total = sum(counts.values())
    verb = "Would erase" if args.dry_run else "Erased"
    print(f"{verb} for device '{device_id}':")
    for table, count in counts.items():
        print(f"  {table:14} {count}")
    print(f"  {'total':14} {total}")
    if args.dry_run:
        print("Dry run: no changes committed.")
        return
    if epoch is None:
        print("Warning: device row not found; memory_epoch was not bumped.")
    else:
        print(f"Device memory_epoch is now {epoch}.")
    print("Restart the server and agent to drop their in-memory caches.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", help="Override NEON_DATABASE_URL")
    parser.add_argument("--device-id", help="Override PEEKI_DEVICE_ID")
    parser.add_argument(
        "--include-watches", action="store_true", help="Delete watches instead of keeping them"
    )
    parser.add_argument("--dry-run", action="store_true", help="Count rows and change nothing")
    parser.add_argument("--yes", action="store_true", help="Skip the interactive confirmation")
    args = parser.parse_args()

    env = load_env()
    dsn = args.database_url or env.get("NEON_DATABASE_URL")
    device_id = args.device_id or env.get("PEEKI_DEVICE_ID", "peeki-cam")
    if not dsn:
        raise SystemExit("NEON_DATABASE_URL is not set (use --database-url or .env/.env.local)")

    if not args.dry_run and not args.yes:
        if not sys.stdin.isatty():
            raise SystemExit("Refusing to reset without --yes in a non-interactive shell")
        if not confirm(device_id, args.include_watches):
            raise SystemExit("Aborted")

    counts, epoch = asyncio.run(reset(args, dsn, device_id))
    report(args, device_id, counts, epoch)


if __name__ == "__main__":
    main()
