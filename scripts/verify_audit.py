"""Verify the entire ledger against an optional previously saved checkpoint."""

import argparse
import asyncio
import json

from app.audit.log import get_all_records
from app.database import close_db, get_session_factory


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", help="Previously recorded row hash from independent storage")
    args = parser.parse_args()
    try:
        async with get_session_factory()() as session:
            rows = await get_all_records(session)
        invalid = [row["id"] for row in rows if not row["hash_valid"]]
        anchored = args.checkpoint is None or any(row["record_hash"] == args.checkpoint for row in rows)
        print(json.dumps({
            "records": len(rows),
            "invalid_rows": invalid,
            "checkpoint_found": anchored if args.checkpoint else None,
            "head": rows[-1]["record_hash"] if rows else None,
        }))
        return 0 if anchored and not invalid else 1
    finally:
        await close_db()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
