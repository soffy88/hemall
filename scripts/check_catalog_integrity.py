#!/usr/bin/env python3
"""目录价格/库存完整性校验（2026-12-18 内容精品化第一批）。

口径与商城/小程序商品列表一致：已发布、非测试商品，可售 = 有可用库存
（active、非测试、未过期、质检非 failed 的批次 stock-reserved > 0）
且有售价（变体 unit_price_cents / 批次 retail_price_cents /
变体 reference_price_cents 任一 > 0）。零库存/无价品不进前台列表，
本脚本把它们列出来供补货补价，避免「挂着卖不了」。

用法（生产容器内，DSN 走环境变量 HEMALL_PG_DSN 或 DATABASE_URL）：
    docker exec hemal-api-1 python scripts/check_catalog_integrity.py
    docker exec hemal-api-1 python scripts/check_catalog_integrity.py --strict

退出码：有「有库存但无价」商品（真会挡销售）时为 1；--strict 时
只要有已发布无价品即为 1；其余为 0。只读，不改数据。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys

SQL = """
WITH pub AS (
    SELECT p.id, p.title, pc.slug AS category_slug,
        COALESCE((
            SELECT SUM(ib.stock_qty - ib.reserved_qty)
            FROM product_variant pv
            JOIN inventory_batch ib ON ib.variant_id = pv.id
            WHERE pv.product_id = p.id AND pv.deleted_at IS NULL
              AND pv.status = 'active' AND ib.deleted_at IS NULL
              AND ib.status = 'active'
              AND COALESCE(ib.is_test_batch, FALSE) = FALSE
              AND (ib.expiration_time IS NULL OR ib.expiration_time > NOW())
              AND ib.inspection_status <> 'failed'
              AND ib.stock_qty - ib.reserved_qty > 0
        ), 0) AS stock,
        EXISTS (
            SELECT 1 FROM product_variant pv
            WHERE pv.product_id = p.id AND pv.deleted_at IS NULL
              AND pv.status = 'active'
              AND (COALESCE(pv.unit_price_cents, 0) > 0
                   OR COALESCE(pv.reference_price_cents, 0) > 0)
        ) OR EXISTS (
            SELECT 1 FROM product_variant pv
            JOIN inventory_batch ib ON ib.variant_id = pv.id
            WHERE pv.product_id = p.id AND pv.deleted_at IS NULL
              AND pv.status = 'active' AND ib.deleted_at IS NULL
              AND ib.status = 'active'
              AND COALESCE(ib.is_test_batch, FALSE) = FALSE
              AND ib.inspection_status <> 'failed'
              AND (ib.expiration_time IS NULL OR ib.expiration_time > NOW())
              AND COALESCE(ib.retail_price_cents, 0) > 0
        ) AS has_price
    FROM product p
    LEFT JOIN product_category pc
      ON pc.id = p.category_id AND pc.deleted_at IS NULL
    WHERE p.deleted_at IS NULL AND p.status = 'published'
      AND COALESCE(p.is_test, FALSE) = FALSE
)
SELECT title, category_slug, stock, has_price FROM pub ORDER BY category_slug, title
"""


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true", help="已发布无价品即失败")
    args = parser.parse_args()

    dsn = os.environ.get("HEMALL_PG_DSN") or os.environ.get("DATABASE_URL")
    if not dsn:
        print("缺少 HEMALL_PG_DSN / DATABASE_URL 环境变量", file=sys.stderr)
        return 2

    import asyncpg

    conn = await asyncpg.connect(dsn)
    try:
        rows = await conn.fetch(SQL)
    finally:
        await conn.close()

    sellable = [r for r in rows if r["stock"] > 0 and r["has_price"]]
    zero_stock = [r for r in rows if r["stock"] <= 0]
    no_price = [r for r in rows if not r["has_price"]]
    stock_no_price = [r for r in rows if r["stock"] > 0 and not r["has_price"]]

    print(f"已发布 {len(rows)} 品；可售(有库存有价) {len(sellable)} 品；"
          f"零库存隐藏 {len(zero_stock)} 品；无价 {len(no_price)} 品")
    for label, items in (("有库存但无价（挡销售，须补价）", stock_no_price),
                         ("无价（不进前台列表）", no_price),
                         ("零库存（不进前台列表）", zero_stock)):
        if items:
            print(f"\n{label} {len(items)} 品：")
            for r in items:
                print(f"  - {r['title']} [{r['category_slug'] or '无类目'}] 库存={r['stock']}")

    if stock_no_price or (args.strict and no_price):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
