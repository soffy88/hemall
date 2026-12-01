"""把秤标签商品号 -> HEMALL SKU 映射灌入 scale_label_item_map。

用法（CSV 列: sku,item_code,plu,name，首行表头）：
  HEMALL_PG_DSN=postgresql://... python scripts/seed_scale_label_map.py --csv map.csv [--apply]
默认 dry-run；写生产须 HEMALL_IMPORT_ALLOW_PROD=1 + --apply。
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import os
import sys


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--dsn", default=os.environ.get("HEMALL_PG_DSN", ""))
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    with open(args.csv, encoding="utf-8-sig") as fh:
        rows = [r for r in csv.DictReader(fh) if r.get("item_code") and r.get("sku")]
    print(f"CSV 映射 {len(rows)} 行")
    if not args.apply:
        print("[dry-run] 未写库")
        return 0
    if not args.dsn:
        print("缺 HEMALL_PG_DSN", file=sys.stderr)
        return 2
    import asyncpg

    from app.scale_barcode import ensure_scale_label_map_schema

    class _Pool:
        def __init__(self, pool):
            self._pool = pool

        def acquire(self):
            return self._pool.acquire()

    raw = await asyncpg.create_pool(args.dsn.replace("+asyncpg", ""))
    try:
        await ensure_scale_label_map_schema(_Pool(raw))
        async with raw.acquire() as conn:
            for r in rows:
                await conn.execute(
                    """
                    INSERT INTO scale_label_item_map (item_code, sku_code, note)
                    VALUES ($1, $2, $3)
                    ON CONFLICT (item_code) DO UPDATE
                    SET sku_code = EXCLUDED.sku_code, note = EXCLUDED.note,
                        updated_at = now()
                    """,
                    r["item_code"].strip(),
                    r["sku"].strip(),
                    (r.get("name") or "").strip(),
                )
        print(f"已写入 {len(rows)} 条映射")
    finally:
        await raw.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
