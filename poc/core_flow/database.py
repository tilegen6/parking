"""Create or drop the throwaway database: database.py create|drop NAME."""

import asyncio
import os
import sys

import asyncpg


async def main(action: str, name: str) -> None:
    if not name.startswith("poc_"):
        raise SystemExit("only poc_* databases")
    conn = await asyncpg.connect(
        host=os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", "postgres"),
        database="postgres",
    )
    await conn.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    if action == "create":
        await conn.execute(f"CREATE DATABASE {name}")
    await conn.close()


asyncio.run(main(*sys.argv[1:]))
