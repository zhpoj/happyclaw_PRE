"""诊断脚本：确认 SQLite 是否真的连上、库文件是否落在预期路径。

用法：
    uv run python scripts/check_db.py

输出刻意保持纯 ASCII —— Windows 控制台（GBK 代码页）会把中文输出解码成乱码，
例如 "SQLite 版本" 会显示成 "SQLite 汾"，影响判断。
"""

import asyncio

from sqlalchemy import inspect, text

from backend.db import check_connection, get_engine, init_db
from shared.config import get_settings


async def main() -> None:
    settings = get_settings()
    db_dir = settings.paths.db_dir
    db_file = db_dir / settings.database.filename

    print("=" * 62)
    print("HappyClaw / SQLite connection check")
    print("=" * 62)
    print(f"URL          : {settings.database.url}")
    print(f"Target file  : {db_file}")
    print()

    engine = get_engine()
    connected = await check_connection(engine)

    print(f"CONNECTED    : {'YES' if connected else 'NO'}")
    if not connected:
        await engine.dispose()
        print("\nFAILED - cannot reach the database.")
        return

    async with engine.connect() as conn:
        version = (await conn.execute(text("SELECT sqlite_version()"))).scalar()
    print(f"SQLite       : {version}")

    # 步骤 5 已定义 users/user_sessions/invite_codes/auth_audit_log 四张表，
    # init_db 会把它们建出来（若已存在则跳过）。
    await init_db(engine)
    async with engine.connect() as conn:
        tables = await conn.run_sync(lambda c: inspect(c).get_table_names())

    print(f"Tables       : {len(tables)}  {tables}")
    print()

    print(f"File exists  : {db_file.exists()}")
    if db_file.exists():
        print(f"File size    : {db_file.stat().st_size} bytes")
    print(f"data/db      : {sorted(p.name for p in db_dir.iterdir())}")
    print()

    ok = connected and db_file.exists()
    print("=" * 62)
    print(f"RESULT: {'OK - database is reachable and on disk' if ok else 'PROBLEM - see above'}")
    print("=" * 62)

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
