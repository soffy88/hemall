"""hemall 读层 — 直接 SQL 查询，绕过 omodul 写引擎。

所有函数接收 obase.persistence.pool.PgPool，用 asyncpg 原生 fetch/fetchrow。
表名列名严格对齐 obase.commerce_batch_schema。
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any

from .ext.oskill import compute_batch_dynamic_rating
from .soldout import fetch_soldout_ids, is_sold_out


def _product_search_sql(search: str, params: list[Any]) -> str:
    """商品搜索：中文子串 + 别名；空格分词后要求每个词都命中。

    命中范围：标题 / 描述 / search_aliases（如 上海青→青菜、大蒜→蒜头）。
    """
    tokens = [t for t in search.split() if t] or [search]
    parts: list[str] = []
    for token in tokens:
        params.append(f"%{token}%")
        n = len(params)
        parts.append(
            f"(p.title ILIKE ${n} OR p.description ILIKE ${n} "
            f"OR EXISTS (SELECT 1 FROM unnest(p.search_aliases) a WHERE a ILIKE ${n}))"
        )
    return "(" + " AND ".join(parts) + ")"


async def list_products(
    pool: Any,
    *,
    status: str | None = None,
    search: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """商品列表：SPU + 变体 + 批次价格/库存聚合。"""
    async with pool.acquire() as conn:
        where_clauses = ["p.deleted_at IS NULL"]
        params: list[Any] = []

        if status:
            params.append(status)
            where_clauses.append(f"p.status = ${len(params)}")
        if search:
            where_clauses.append(_product_search_sql(search, params))

        where = " AND ".join(where_clauses)

        rows = await conn.fetch(
            f"""
            SELECT p.id, p.title, p.slug, p.description, p.category_id, p.status,
                   COALESCE(p.is_test, FALSE) AS is_test,
                   p.created_at, p.updated_at,
                   pc.name AS category_name, pc.slug AS category_slug,
                   EXISTS (
                       SELECT 1
                       FROM product_variant pv_nd
                       JOIN inventory_batch ib_nd ON ib_nd.variant_id = pv_nd.id
                       WHERE pv_nd.product_id = p.id
                         AND pv_nd.deleted_at IS NULL
                         AND ib_nd.deleted_at IS NULL
                         AND ib_nd.status = 'active'
                         AND COALESCE(ib_nd.is_test_batch, FALSE) = FALSE
                         AND (
                             pc.slug IN ('daily', 'electronics')
                             OR ib_nd.expiration_time IS NULL
                             OR BTRIM(COALESCE(ib_nd.origin_region, '')) = ''
                             OR BTRIM(COALESCE(ib_nd.storage_condition, '')) = ''
                             OR ib_nd.shelf_life_days IS NULL
                             OR ib_nd.shelf_life_days <= 0
                         )
                   ) AS needs_data,
                   COALESCE(options.options, '[]'::jsonb) AS options,
                   COALESCE(variants.variants, '[]'::jsonb) AS variants,
                   COALESCE(variants.total_stock, 0) AS total_stock,
                   COALESCE(variants.min_price, NULL) AS min_price_cents
            FROM product p
            LEFT JOIN product_category pc ON pc.id = p.category_id AND pc.deleted_at IS NULL
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object('id', po.id, 'name', po.name)) AS options
                FROM product_option po
                WHERE po.product_id = p.id AND po.deleted_at IS NULL
            ) options ON true
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', pv.id,
                    'sku_code', pv.sku_code,
                    'option_values', pv.option_values,
                    'reference_price_cents', pv.reference_price_cents,
                    'status', pv.status,
                    'batches', COALESCE(batches.batch_list, '[]'::jsonb),
                    'total_stock', COALESCE(batches.total_stock, 0),
                    'min_price_cents', COALESCE(batches.min_price, pv.reference_price_cents)
                )) AS variants,
                SUM(COALESCE(batches.total_stock, 0))::int AS total_stock,
                MIN(COALESCE(batches.min_price, pv.reference_price_cents))::int AS min_price
                FROM product_variant pv
                LEFT JOIN LATERAL (
                    SELECT jsonb_agg(jsonb_build_object(
                        'id', ib.id,
                        'batch_no', ib.batch_no,
                        'stock_qty', ib.stock_qty,
                        'reserved_qty', ib.reserved_qty,
                        'available_qty', ib.stock_qty - ib.reserved_qty,
                        'retail_price_cents', ib.retail_price_cents,
                        'cost_price_cents', ib.cost_price_cents,
                        'currency', ib.currency,
                        'location_id', ib.location_id,
                        'status', ib.status,
                        'inspection_status', ib.inspection_status,
                        'expiration_time', ib.expiration_time,
                        'origin_region', ib.origin_region,
                        'storage_condition', ib.storage_condition,
                        'shelf_life_days', ib.shelf_life_days,
                        'quality_certificate_url', ib.quality_certificate_url,
                        'is_test_batch', ib.is_test_batch,
                        'needs_data', CASE
                            WHEN pc.slug IN ('daily', 'electronics') THEN FALSE
                            WHEN ib.expiration_time IS NULL
                              OR BTRIM(COALESCE(ib.origin_region, '')) = ''
                              OR BTRIM(COALESCE(ib.storage_condition, '')) = ''
                              OR ib.shelf_life_days IS NULL
                              OR ib.shelf_life_days <= 0
                            THEN TRUE
                            ELSE FALSE
                        END,
                        'shelf_image_url', ib.shelf_image_url,
                        'media_assets', ib.media_assets,
                        'list_price_cents', ib.list_price_cents,
                        'discount_label', ib.discount_label,
                        'discount_updated_at', ib.discount_updated_at
                    )) AS batch_list,
                    SUM(ib.stock_qty - ib.reserved_qty)::int AS total_stock,
                    MIN(ib.retail_price_cents)::int AS min_price
                    FROM inventory_batch ib
                    WHERE ib.variant_id = pv.id AND ib.deleted_at IS NULL AND ib.status = 'active'
                ) batches ON true
                WHERE pv.product_id = p.id AND pv.deleted_at IS NULL
            ) variants ON true
            WHERE {where}
            ORDER BY p.created_at DESC
            LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
            """,
            *params,
            limit,
            offset,
        )
        return [_row_to_dict(r) for r in rows]


async def get_product(pool: Any, product_id: str) -> dict | None:
    """单个商品详情：含变体、批次、价格、库存。"""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT p.id, p.title, p.slug, p.description, p.category_id, p.status,
                   p.created_at, p.updated_at,
                   pc.name AS category_name, pc.slug AS category_slug,
                   COALESCE(options.options, '[]'::jsonb) AS options,
                   COALESCE(variants.variants, '[]'::jsonb) AS variants,
                   COALESCE(variants.total_stock, 0) AS total_stock,
                   COALESCE(variants.min_price, NULL) AS min_price_cents
            FROM product p
            LEFT JOIN product_category pc ON pc.id = p.category_id AND pc.deleted_at IS NULL
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object('id', po.id, 'name', po.name)) AS options
                FROM product_option po
                WHERE po.product_id = p.id AND po.deleted_at IS NULL
            ) options ON true
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', pv.id,
                    'sku_code', pv.sku_code,
                    'option_values', pv.option_values,
                    'reference_price_cents', pv.reference_price_cents,
                    'status', pv.status,
                    'batches', COALESCE(batches.batch_list, '[]'::jsonb),
                    'total_stock', COALESCE(batches.total_stock, 0),
                    'min_price_cents', COALESCE(batches.min_price, pv.reference_price_cents)
                )) AS variants,
                SUM(COALESCE(batches.total_stock, 0))::int AS total_stock,
                MIN(COALESCE(batches.min_price, pv.reference_price_cents))::int AS min_price
                FROM product_variant pv
                LEFT JOIN LATERAL (
                    SELECT jsonb_agg(jsonb_build_object(
                        'id', ib.id,
                        'batch_no', ib.batch_no,
                        'stock_qty', ib.stock_qty,
                        'reserved_qty', ib.reserved_qty,
                        'available_qty', ib.stock_qty - ib.reserved_qty,
                        'retail_price_cents', ib.retail_price_cents,
                        'cost_price_cents', ib.cost_price_cents,
                        'currency', ib.currency,
                        'location_id', ib.location_id,
                        'status', ib.status,
                        'shelf_image_url', ib.shelf_image_url,
                        'media_assets', ib.media_assets,
                        'list_price_cents', ib.list_price_cents,
                        'discount_label', ib.discount_label,
                        'discount_updated_at', ib.discount_updated_at
                    )) AS batch_list,
                    SUM(ib.stock_qty - ib.reserved_qty)::int AS total_stock,
                    MIN(ib.retail_price_cents)::int AS min_price
                    FROM inventory_batch ib
                    WHERE ib.variant_id = pv.id AND ib.deleted_at IS NULL AND ib.status = 'active'
                ) batches ON true
                WHERE pv.product_id = p.id AND pv.deleted_at IS NULL
            ) variants ON true
            WHERE p.id = $1 AND p.deleted_at IS NULL
            """,
            product_id,
        )
        return _row_to_dict(row) if row else None


async def list_storefront_products(
    pool: Any,
    *,
    search: str | None = None,
    min_price: int | None = None,
    max_price: int | None = None,
    include_alcohol: bool = False,
    strict_data_gate: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """商城/小程序公开商品列表：只返回有库存且有售价的在售商品。

    可见性口径：
    - 2026-12-18 整站内容精品化第一批（用户授权）：零库存、无价
      （变体 unit_price / 批次 retail / 变体 reference 三者皆空或 0）
      的已发布品不在列表展示；补库存/补价后自动恢复。商品表无
      预订/展示保留标记字段，故不设例外。后台列表、柜台待结算池、
      秤面走各自查询，不受影响；详情直链仍可打开（预订兜底）。
    - 隐藏测试商品/测试批次、全部批次质检未通过或已过期的商品；
    - 缺保质期/产地/储存条件等资料不隐藏，后台用 needs_data 标记；
    - ``strict_data_gate=True`` 时恢复严格资料门禁，默认关闭。
    - 排序（首页推荐）：周六会员日特价品置顶，其次有图+有库存，
      其次有库存无图，同档按创建时间倒序。
    """
    # 可见批次：active、非测试、未过期、质检非 failed（严格模式要求 passed）。
    batch_ok = (
        "ib_ok.status = 'active' "
        "AND COALESCE(ib_ok.is_test_batch, FALSE) = FALSE "
        "AND (ib_ok.expiration_time IS NULL OR ib_ok.expiration_time > NOW()) "
        + (
            "AND ib_ok.inspection_status = 'passed' "
            "AND (pc.slug IN ('daily', 'electronics') OR ("
            "ib_ok.expiration_time IS NOT NULL "
            "AND BTRIM(COALESCE(ib_ok.origin_region, '')) <> '' "
            "AND BTRIM(COALESCE(ib_ok.storage_condition, '')) <> '' "
            "AND ib_ok.shelf_life_days IS NOT NULL AND ib_ok.shelf_life_days > 0)) "
            if strict_data_gate
            else "AND ib_ok.inspection_status <> 'failed' "
        )
    )
    inner_batch_ok = (
        "ib.status = 'active' "
        "AND COALESCE(ib.is_test_batch, FALSE) = FALSE "
        "AND (ib.expiration_time IS NULL OR ib.expiration_time > NOW()) "
        + (
            "AND ib.inspection_status = 'passed' "
            "AND (pc.slug IN ('daily', 'electronics') OR ("
            "ib.expiration_time IS NOT NULL "
            "AND BTRIM(COALESCE(ib.origin_region, '')) <> '' "
            "AND BTRIM(COALESCE(ib.storage_condition, '')) <> '' "
            "AND ib.shelf_life_days IS NOT NULL AND ib.shelf_life_days > 0)) "
            if strict_data_gate
            else "AND ib.inspection_status <> 'failed' "
        )
    )
    async with pool.acquire() as conn:
        where_clauses = [
            "p.deleted_at IS NULL",
            "p.status = 'published'",
            "COALESCE(p.is_test, FALSE) = FALSE",
            "p.title NOT ILIKE '%测试%'",
            "p.title NOT ILIKE '%演示%'",
            "p.title NOT ILIKE '%CMD-%'",
            "p.slug NOT ILIKE '%CMD-%'",
            # 至少一个可售批次：可见 + 可用库存 > 0 + 有售价（三价任一 > 0，
            # 与前台展示价口径一致：称重看 unit_price、按件看批次 retail /
            # reference 兜底）。零库存/无价品由此不进列表，补货补价自动恢复。
            f"""
            EXISTS (
                SELECT 1
                FROM product_variant pv_ok
                JOIN inventory_batch ib_ok ON ib_ok.variant_id = pv_ok.id
                WHERE pv_ok.product_id = p.id
                  AND pv_ok.deleted_at IS NULL
                  AND pv_ok.status = 'active'
                  AND ib_ok.deleted_at IS NULL
                  AND {batch_ok}
                  AND (ib_ok.stock_qty - ib_ok.reserved_qty) > 0
                  AND (COALESCE(pv_ok.unit_price_cents, 0) > 0
                       OR COALESCE(ib_ok.retail_price_cents, 0) > 0
                       OR COALESCE(pv_ok.reference_price_cents, 0) > 0)
            )
            """,
        ]
        if not include_alcohol:
            where_clauses.append("COALESCE(pc.slug, '') <> 'drinks'")
        params: list[Any] = []

        if search:
            where_clauses.append(_product_search_sql(search, params))

        where = " AND ".join(where_clauses)

        from app.v2_member_day import is_member_day

        _member_day_active = is_member_day()
        params.append(_member_day_active)
        member_day_param = len(params)

        rows = await conn.fetch(
            f"""
            SELECT p.id, p.title, p.slug, p.description, p.category_id,
                   pc.name AS category_name, pc.slug AS category_slug,
                   COALESCE(variants.variants, '[]'::jsonb) AS variants,
                   COALESCE(variants.total_stock, 0) AS total_stock,
                   COALESCE(variants.min_price, NULL) AS min_price_cents
            FROM product p
            LEFT JOIN product_category pc ON pc.id = p.category_id AND pc.deleted_at IS NULL
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', pv.id,
                    'sku_code', pv.sku_code,
                    'option_values', pv.option_values,
                    'reference_price_cents', pv.reference_price_cents,
                    'pricing_mode', COALESCE(pv.pricing_mode, 'piece'),
                    'unit_price_cents', pv.unit_price_cents,
                    'member_day_price_cents', pv.member_day_price_cents,
                    'price_basis_grams', COALESCE(pv.price_basis_grams, 500),
                    'weight_options', COALESCE(pv.weight_options, '[]'::jsonb),
                    'image_url', (
                        SELECT COALESCE(NULLIF(ib_img.shelf_image_url, ''),
                                        ib_img.media_assets->>0)
                        FROM inventory_batch ib_img
                        WHERE ib_img.variant_id = pv.id AND ib_img.deleted_at IS NULL
                          AND ib_img.status = 'active'
                          AND ib_img.inspection_status <> 'failed'
                        ORDER BY (COALESCE(BTRIM(ib_img.shelf_image_url), '') <> ''
                                  OR COALESCE(BTRIM(ib_img.media_assets->>0), '') <> '') DESC,
                                 GREATEST(ib_img.stock_qty - ib_img.reserved_qty, 0) DESC,
                                 ib_img.created_at ASC
                        LIMIT 1
                    ),
                    'batches', COALESCE(batches.batch_list, '[]'::jsonb),
                    'total_stock', COALESCE(batches.total_stock, 0),
                    'min_price_cents', COALESCE(batches.min_price, pv.reference_price_cents)
                )) AS variants,
                SUM(COALESCE(batches.total_stock, 0))::int AS total_stock,
                MIN(COALESCE(batches.min_price, pv.reference_price_cents))::int AS min_price
                FROM product_variant pv
                LEFT JOIN LATERAL (
                    SELECT jsonb_agg(jsonb_build_object(
                        'id', ib.id,
                        'batch_no', ib.batch_no,
                        'available_qty', ib.stock_qty - ib.reserved_qty,
                        'retail_price_cents', ib.retail_price_cents,
                        'currency', ib.currency,
                        'shelf_image_url', ib.shelf_image_url,
                        'media_assets', ib.media_assets,
                        'expiration_time', ib.expiration_time,
                        'origin_region', ib.origin_region,
                        'storage_condition', ib.storage_condition,
                        'shelf_life_days', ib.shelf_life_days,
                        'quality_certificate_url', ib.quality_certificate_url,
                        'inspection_status', ib.inspection_status,
                        'inspection_note', ib.inspection_note,
                        'created_at', ib.created_at,
                        'list_price_cents', ib.list_price_cents,
                        'discount_label', ib.discount_label,
                        'discount_updated_at', ib.discount_updated_at
                    )) AS batch_list,
                    SUM(ib.stock_qty - ib.reserved_qty)::int AS total_stock,
                    MIN(ib.retail_price_cents)::int AS min_price
                    FROM inventory_batch ib
                    WHERE ib.variant_id = pv.id AND ib.deleted_at IS NULL
                      AND {inner_batch_ok}
                      AND (ib.stock_qty - ib.reserved_qty) > 0
                ) batches ON true
                WHERE pv.product_id = p.id AND pv.deleted_at IS NULL
                  AND pv.status = 'active'
            ) variants ON true
            WHERE {where}
            ORDER BY
              -- 周六会员日：特价品置顶（特价须低于标价，与前台标识口径一致）
              CASE WHEN ${member_day_param}::boolean AND EXISTS (
                  SELECT 1 FROM product_variant pv_sp
                  WHERE pv_sp.product_id = p.id
                    AND pv_sp.deleted_at IS NULL AND pv_sp.status = 'active'
                    AND COALESCE(pv_sp.member_day_price_cents, 0) > 0
                    AND pv_sp.member_day_price_cents < COALESCE(
                          NULLIF(pv_sp.unit_price_cents, 0),
                          NULLIF(pv_sp.reference_price_cents, 0),
                          pv_sp.member_day_price_cents + 1)
              ) THEN 0 ELSE 1 END,
              -- 有图优先（图在批次 shelf_image_url / media_assets，与前台取图一致）
              CASE WHEN EXISTS (
                  SELECT 1
                  FROM product_variant pv_img
                  JOIN inventory_batch ib_img ON ib_img.variant_id = pv_img.id
                  WHERE pv_img.product_id = p.id
                    AND pv_img.deleted_at IS NULL
                    AND ib_img.deleted_at IS NULL
                    AND ib_img.status = 'active'
                    AND ib_img.inspection_status <> 'failed'
                    AND (COALESCE(BTRIM(ib_img.shelf_image_url), '') <> ''
                         OR COALESCE(BTRIM(ib_img.media_assets->>0), '') <> '')
              ) THEN 0 ELSE 1 END,
              p.created_at DESC
            LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
            """,
            *params,
            limit,
            offset,
        )
        results = [_row_to_dict(r) for r in rows]
        soldout_ids = await fetch_soldout_ids(conn)
        for _r in results:
            _r["sold_out"] = str(_r["id"]) in soldout_ids
            _r["member_day_active"] = _member_day_active

        # 价格过滤（SQL 后过滤，因为 JSONB 聚合不便在 WHERE 中过滤）
        if min_price is not None:
            results = [
                r for r in results if r.get("min_price_cents") and r["min_price_cents"] >= min_price
            ]
        if max_price is not None:
            results = [
                r for r in results if r.get("min_price_cents") and r["min_price_cents"] <= max_price
            ]

        return results


async def get_storefront_product(
    pool: Any,
    product_id: str,
    *,
    include_alcohol: bool = False,
    strict_data_gate: bool = False,
) -> dict | None:
    """商城商品详情：可见性与列表同一口径（见 list_storefront_products）。"""
    batch_ok = (
        "ib_ok.status = 'active' "
        "AND COALESCE(ib_ok.is_test_batch, FALSE) = FALSE "
        "AND (ib_ok.expiration_time IS NULL OR ib_ok.expiration_time > NOW()) "
        + (
            "AND ib_ok.inspection_status = 'passed' "
            "AND (pc.slug IN ('daily', 'electronics') OR ("
            "ib_ok.expiration_time IS NOT NULL "
            "AND BTRIM(COALESCE(ib_ok.origin_region, '')) <> '' "
            "AND BTRIM(COALESCE(ib_ok.storage_condition, '')) <> '' "
            "AND ib_ok.shelf_life_days IS NOT NULL AND ib_ok.shelf_life_days > 0)) "
            if strict_data_gate
            else "AND ib_ok.inspection_status <> 'failed' "
        )
    )
    inner_batch_ok = (
        "ib.status = 'active' "
        "AND COALESCE(ib.is_test_batch, FALSE) = FALSE "
        "AND (ib.expiration_time IS NULL OR ib.expiration_time > NOW()) "
        + (
            "AND ib.inspection_status = 'passed' "
            "AND (pc.slug IN ('daily', 'electronics') OR ("
            "ib.expiration_time IS NOT NULL "
            "AND BTRIM(COALESCE(ib.origin_region, '')) <> '' "
            "AND BTRIM(COALESCE(ib.storage_condition, '')) <> '' "
            "AND ib.shelf_life_days IS NOT NULL AND ib.shelf_life_days > 0)) "
            if strict_data_gate
            else "AND ib.inspection_status <> 'failed' "
        )
    )
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"""
            SELECT p.id, p.title, p.slug, p.description, p.category_id,
                   pc.name AS category_name, pc.slug AS category_slug,
                   COALESCE(variants.variants, '[]'::jsonb) AS variants,
                   COALESCE(variants.total_stock, 0) AS total_stock,
                   COALESCE(variants.min_price, NULL) AS min_price_cents
            FROM product p
            LEFT JOIN product_category pc ON pc.id = p.category_id AND pc.deleted_at IS NULL
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', pv.id,
                    'sku_code', pv.sku_code,
                    'option_values', pv.option_values,
                    'reference_price_cents', pv.reference_price_cents,
                    'pricing_mode', COALESCE(pv.pricing_mode, 'piece'),
                    'unit_price_cents', pv.unit_price_cents,
                    'member_day_price_cents', pv.member_day_price_cents,
                    'price_basis_grams', COALESCE(pv.price_basis_grams, 500),
                    'weight_options', COALESCE(pv.weight_options, '[]'::jsonb),
                    'image_url', (
                        SELECT COALESCE(NULLIF(ib_img.shelf_image_url, ''),
                                        ib_img.media_assets->>0)
                        FROM inventory_batch ib_img
                        WHERE ib_img.variant_id = pv.id AND ib_img.deleted_at IS NULL
                          AND ib_img.status = 'active'
                          AND ib_img.inspection_status <> 'failed'
                        ORDER BY (COALESCE(BTRIM(ib_img.shelf_image_url), '') <> ''
                                  OR COALESCE(BTRIM(ib_img.media_assets->>0), '') <> '') DESC,
                                 GREATEST(ib_img.stock_qty - ib_img.reserved_qty, 0) DESC,
                                 ib_img.created_at ASC
                        LIMIT 1
                    ),
                    'batches', COALESCE(batches.batch_list, '[]'::jsonb),
                    'total_stock', COALESCE(batches.total_stock, 0),
                    'min_price_cents', COALESCE(batches.min_price, pv.reference_price_cents)
                )) AS variants,
                SUM(COALESCE(batches.total_stock, 0))::int AS total_stock,
                MIN(COALESCE(batches.min_price, pv.reference_price_cents))::int AS min_price
                FROM product_variant pv
                LEFT JOIN LATERAL (
                    SELECT jsonb_agg(jsonb_build_object(
                        'id', ib.id,
                        'batch_no', ib.batch_no,
                        'available_qty', ib.stock_qty - ib.reserved_qty,
                        'retail_price_cents', ib.retail_price_cents,
                        'currency', ib.currency,
                        'shelf_image_url', ib.shelf_image_url,
                        'media_assets', ib.media_assets,
                        'expiration_time', ib.expiration_time,
                        'origin_region', ib.origin_region,
                        'storage_condition', ib.storage_condition,
                        'shelf_life_days', ib.shelf_life_days,
                        'quality_certificate_url', ib.quality_certificate_url,
                        'inspection_status', ib.inspection_status,
                        'inspection_note', ib.inspection_note,
                        'created_at', ib.created_at,
                        'list_price_cents', ib.list_price_cents,
                        'discount_label', ib.discount_label,
                        'discount_updated_at', ib.discount_updated_at
                    )) AS batch_list,
                    SUM(ib.stock_qty - ib.reserved_qty)::int AS total_stock,
                    MIN(ib.retail_price_cents)::int AS min_price
                    FROM inventory_batch ib
                    WHERE ib.variant_id = pv.id AND ib.deleted_at IS NULL
                      AND {inner_batch_ok}
                      AND (ib.stock_qty - ib.reserved_qty) > 0
                ) batches ON true
                WHERE pv.product_id = p.id AND pv.deleted_at IS NULL
                  AND pv.status = 'active'
            ) variants ON true
            WHERE p.id = $1 AND p.deleted_at IS NULL AND p.status = 'published'
              AND COALESCE(p.is_test, FALSE) = FALSE
              AND p.title NOT ILIKE '%测试%'
              AND p.title NOT ILIKE '%演示%'
              AND p.title NOT ILIKE '%CMD-%'
              AND p.slug NOT ILIKE '%CMD-%'
              AND EXISTS (
                  SELECT 1
                  FROM product_variant pv_ok
                  JOIN inventory_batch ib_ok ON ib_ok.variant_id = pv_ok.id
                  WHERE pv_ok.product_id = p.id
                    AND pv_ok.deleted_at IS NULL
                    AND pv_ok.status = 'active'
                    AND ib_ok.deleted_at IS NULL
                    AND {batch_ok}
              )
              AND ($2 OR COALESCE(pc.slug, '') <> 'drinks')
            """,
            product_id,
            include_alcohol,
        )
        if row is None:
            return None
        result = _row_to_dict(row)
        result["sold_out"] = await is_sold_out(conn, str(result["id"]))
        from app.v2_member_day import is_member_day

        result["member_day_active"] = is_member_day()
        return result


async def list_orders(
    pool: Any,
    *,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """订单列表：含行项摘要。"""
    async with pool.acquire() as conn:
        where_clauses = ["1=1"]
        params: list[Any] = []

        if status:
            params.append(status)
            where_clauses.append(f"o.status = ${len(params)}")

        where = " AND ".join(where_clauses)

        rows = await conn.fetch(
            f"""
            SELECT o.id, o.cart_id, o.customer_id, o.region_code, o.currency,
                   o.status, o.subtotal_cents, o.discount_cents, o.tax_cents,
                   o.shipping_cents, o.grand_total_cents,
                   o.payment_provider_name, o.billing_address, o.shipping_address,
                   o.shipping_method_code, o.weigh_status,
                   o.pickup_arrived_at,
                   o.created_at, o.updated_at,
                   COALESCE(items.line_items, '[]'::jsonb) AS line_items
            FROM customer_order o
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', oli.id,
                    'quantity', oli.quantity,
                    'unit_price_cents', oli.unit_price_cents,
                    'line_total_cents', oli.line_total_cents,
                    'pricing_mode', COALESCE(oli.pricing_mode, 'piece'),
                    'unit_price_cents_per_jin', oli.unit_price_cents_per_jin,
                    'estimated_weight_grams', oli.estimated_weight_grams,
                    'actual_weight_grams', oli.actual_weight_grams,
                    'estimated_amount_cents', oli.estimated_amount_cents,
                    'actual_amount_cents', oli.actual_amount_cents,
                    'weight_diff_cents', oli.weight_diff_cents,
                    'settlement_status', COALESCE(oli.settlement_status, 'not_required'),
                    'product_title', prod.title,
                    'variant_sku', pv.sku_code,
                    'option_values', pv.option_values
                )) AS line_items
                FROM order_line_item oli
                LEFT JOIN inventory_batch ib ON oli.batch_id = ib.id
                LEFT JOIN product_variant pv ON ib.variant_id = pv.id
                LEFT JOIN product prod ON pv.product_id = prod.id
                WHERE oli.order_id = o.id
            ) items ON true
            WHERE {where}
            ORDER BY o.created_at DESC
            LIMIT ${len(params) + 1} OFFSET ${len(params) + 2}
            """,
            *params,
            limit,
            offset,
        )
        return [_row_to_dict(r) for r in rows]


async def get_order(pool: Any, order_id: str) -> dict | None:
    """单个订单详情。"""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT o.id, o.cart_id, o.customer_id, o.region_code, o.currency,
                   o.status, o.subtotal_cents, o.discount_cents, o.tax_cents,
                   o.shipping_cents, o.grand_total_cents,
                   o.payment_provider_name, o.payment_intent_id,
                   o.payment_verified_at, p.status AS payment_status,
                   o.billing_address, o.shipping_address,
                   o.shipping_method_code, o.weigh_status,
                   o.created_at, o.updated_at,
                   COALESCE(items.line_items, '[]'::jsonb) AS line_items
            FROM customer_order o
            LEFT JOIN payment_intent p ON p.id::text = o.payment_intent_id
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', oli.id,
                    'quantity', oli.quantity,
                    'unit_price_cents', oli.unit_price_cents,
                    'line_total_cents', oli.line_total_cents,
                    'pricing_mode', COALESCE(oli.pricing_mode, 'piece'),
                    'unit_price_cents_per_jin', oli.unit_price_cents_per_jin,
                    'estimated_weight_grams', oli.estimated_weight_grams,
                    'actual_weight_grams', oli.actual_weight_grams,
                    'estimated_amount_cents', oli.estimated_amount_cents,
                    'actual_amount_cents', oli.actual_amount_cents,
                    'weight_diff_cents', oli.weight_diff_cents,
                    'settlement_status', COALESCE(oli.settlement_status, 'not_required'),
                    'product_title', prod.title,
                    'variant_sku', pv.sku_code,
                    'option_values', pv.option_values
                )) AS line_items
                FROM order_line_item oli
                LEFT JOIN inventory_batch ib ON oli.batch_id = ib.id
                LEFT JOIN product_variant pv ON ib.variant_id = pv.id
                LEFT JOIN product prod ON pv.product_id = prod.id
                WHERE oli.order_id = o.id
            ) items ON true
            WHERE o.id = $1
            """,
            order_id,
        )
        return _row_to_dict(row) if row else None


async def get_order_by_receipt_token(
    pool: Any, token: str, jwt_secret: str, jwt_algorithm: str
) -> dict | None:
    """凭收据 token 查单。

    白名单校验：必须是 typ=receipt 的能力令牌。这里曾经只读 payload 里的
    order_id 而不校验令牌类型，于是任何一条能验签通过的 JWT（staff token、
    pickup 取货码……）都能当收据令牌查任意订单。
    """
    from app.security.tokens import TOKEN_TYPE_RECEIPT, decode_token

    try:
        payload = decode_token(
            token,
            typ=TOKEN_TYPE_RECEIPT,
            secret=jwt_secret,
            algorithm=jwt_algorithm,
        )
    except Exception:
        return None

    order_id = payload.get("order_id")
    if not order_id:
        return None
    return await get_order(pool, order_id)


async def list_customers(
    pool: Any,
    *,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """客户列表。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT c.id, c.email, c.phone, c.name, c.customer_group_id,
                   c.is_merchant, c.status, c.created_at, c.updated_at,
                   c.excluded_from_reports,
                   (c.wechat_openid IS NOT NULL) AS wechat_bound,
                   COUNT(co.id)::int AS order_count,
                   COALESCE(SUM(co.grand_total_cents), 0)::int AS total_spent_cents
            FROM customer c
            LEFT JOIN customer_order co ON co.customer_id = c.id
            WHERE c.deleted_at IS NULL
            GROUP BY c.id
            ORDER BY c.created_at DESC
            LIMIT $1 OFFSET $2
            """,
            limit,
            offset,
        )
        return [_row_to_dict(r) for r in rows]


async def get_customer(pool: Any, customer_id: str) -> dict | None:
    """单个客户详情（供顾客自己的账号页 / 管理端复用）。"""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT c.id, c.email, c.phone, c.name, c.customer_group_id,
                   c.is_merchant, c.status, c.created_at, c.updated_at,
                   (c.wechat_openid IS NOT NULL) AS wechat_bound,
                   COUNT(co.id)::int AS order_count,
                   COALESCE(SUM(co.grand_total_cents), 0)::int AS total_spent_cents
            FROM customer c
            LEFT JOIN customer_order co ON co.customer_id = c.id
            WHERE c.id = $1 AND c.deleted_at IS NULL
            GROUP BY c.id
            """,
            customer_id,
        )
        return _row_to_dict(row) if row else None


async def list_customer_orders(pool: Any, customer_id: str) -> list[dict]:
    """某顾客自己的订单列表（顾客账号页用；跟 list_orders 同构，按 customer_id 过滤）。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT o.id, o.cart_id, o.customer_id, o.region_code, o.currency,
                   o.status, o.subtotal_cents, o.discount_cents, o.tax_cents,
                   o.shipping_cents, o.grand_total_cents,
                   o.payment_provider_name, o.billing_address, o.shipping_address,
                   o.shipping_method_code, o.weigh_status,
                   o.pickup_arrived_at,
                   o.created_at, o.updated_at,
                   o.promised_delivery_at, o.sla_compensated_at,
                   COALESCE(items.line_items, '[]'::jsonb) AS line_items
            FROM customer_order o
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', oli.id,
                    'batch_id', oli.batch_id,
                    'variant_id', pv.id,
                    'quantity', oli.quantity,
                    'preorder_qty', oli.preorder_qty,
                    'unit_price_cents', oli.unit_price_cents,
                    'line_total_cents', oli.line_total_cents,
                    'pricing_mode', COALESCE(oli.pricing_mode, 'piece'),
                    'unit_price_cents_per_jin', oli.unit_price_cents_per_jin,
                    'estimated_weight_grams', oli.estimated_weight_grams,
                    'actual_weight_grams', oli.actual_weight_grams,
                    'estimated_amount_cents', oli.estimated_amount_cents,
                    'actual_amount_cents', oli.actual_amount_cents,
                    'weight_diff_cents', oli.weight_diff_cents,
                    'settlement_status', COALESCE(oli.settlement_status, 'not_required'),
                    'product_title', prod.title,
                    'variant_sku', pv.sku_code,
                    'option_values', pv.option_values
                )) AS line_items
                FROM order_line_item oli
                LEFT JOIN inventory_batch ib ON oli.batch_id = ib.id
                LEFT JOIN product_variant pv ON pv.id = COALESCE(oli.variant_id, ib.variant_id)
                LEFT JOIN product prod ON pv.product_id = prod.id
                WHERE oli.order_id = o.id
            ) items ON true
            WHERE o.customer_id = $1
            ORDER BY o.created_at DESC
            """,
            customer_id,
        )
        return [_row_to_dict(r) for r in rows]


async def list_customer_claims(pool: Any, customer_id: str) -> list[dict]:
    """某顾客自己提交过的 RMA 客诉记录（顾客账号页"我的售后"用）。

    只筛 user_id = customer_id 这一批——claim 表本身是共享表，同时也承载
    普通退货/换货那条链路的记录 (claim_type 不是 'refund'/user_id 为 NULL 的
    那些)，这里只关心 hemall 全自动仲裁产生的记录 (decision 列非空即代表
    走过这条链路)。
    """
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, order_id, batch_id, evidence_image_url, vlm_damage_type,
                   vlm_severity, decision, liable_party, refund_amount_cents,
                   created_at
            FROM claim
            WHERE user_id = $1 AND decision IS NOT NULL
            ORDER BY created_at DESC
            """,
            customer_id,
        )
        return [_row_to_dict(r) for r in rows]


async def get_cart(pool: Any, cart_id: str) -> dict | None:
    """购物车详情：含行项 + 关联商品信息。"""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT c.id, c.customer_id, c.region_code, c.currency, c.status,
                   c.subtotal_cents, c.discount_cents, c.tax_cents,
                   c.shipping_cents, c.grand_total_cents,
                   c.billing_address, c.shipping_address, c.shipping_method_code,
                   c.created_at, c.updated_at,
                   COALESCE(items.line_items, '[]'::jsonb) AS line_items,
                   COALESCE(discounts.discounts, '[]'::jsonb) AS discounts,
                   COALESCE(gift_cards.gift_cards, '[]'::jsonb) AS gift_cards
            FROM cart c
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', cli.id,
                    'batch_id', cli.batch_id,
                    'variant_id', pv.id,
                    'quantity', cli.quantity,
                    'unit_price_cents', cli.unit_price_cents,
                    'line_total_cents', cli.line_total_cents,
                    'pricing_mode', COALESCE(cli.pricing_mode, 'piece'),
                    'unit_price_cents_per_jin', cli.unit_price_cents_per_jin,
                    'price_basis_grams', COALESCE(cli.price_basis_grams, 500),
                    'estimated_weight_grams', cli.estimated_weight_grams,
                    'weight_step_grams', cli.weight_step_grams,
                    'weight_option_label', cli.weight_option_label,
                    'product_title', prod.title,
                    'variant_sku', pv.sku_code,
                    'option_values', pv.option_values,
                    'available_qty', CASE WHEN ib.id IS NOT NULL AND ib.status = 'active'
                        AND ib.inspection_status = 'passed'
                        THEN GREATEST(ib.stock_qty - ib.reserved_qty, 0) ELSE 0 END,
                    'preorder_qty_preview', GREATEST(cli.quantity - (CASE WHEN ib.id IS NOT NULL
                        AND ib.status = 'active' AND ib.inspection_status = 'passed'
                        THEN GREATEST(ib.stock_qty - ib.reserved_qty, 0)
                             + COALESCE(cli.reserved_qty, 0) ELSE 0 END), 0)
                )) AS line_items
                FROM cart_line_item cli
                LEFT JOIN inventory_batch ib ON cli.batch_id = ib.id
                LEFT JOIN product_variant pv ON pv.id = COALESCE(cli.variant_id, ib.variant_id)
                LEFT JOIN product prod ON pv.product_id = prod.id
                WHERE cli.cart_id = c.id AND cli.deleted_at IS NULL
            ) items ON true
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', cd.id, 'discount_id', cd.discount_id, 'code', d.code,
                    'applied_amount_cents', cd.applied_amount_cents
                )) AS discounts
                FROM cart_discount cd
                JOIN discount d ON d.id = cd.discount_id
                WHERE cd.cart_id = c.id AND cd.deleted_at IS NULL
            ) discounts ON true
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', cgc.id, 'gift_card_id', cgc.gift_card_id, 'code', gc.code,
                    'applied_amount_cents', cgc.applied_amount_cents
                )) AS gift_cards
                FROM cart_gift_card cgc
                JOIN gift_card gc ON gc.id = cgc.gift_card_id
                WHERE cgc.cart_id = c.id AND cgc.deleted_at IS NULL
            ) gift_cards ON true
            WHERE c.id = $1 AND c.deleted_at IS NULL
            """,
            cart_id,
        )
        return _row_to_dict(row) if row else None


async def get_dashboard_kpis(pool: Any) -> dict:
    """仪表盘 KPI 指标。"""
    async with pool.acquire() as conn:
        revenue = await conn.fetchrow(
            """
            SELECT COUNT(*)::int AS total_orders,
                   COALESCE(SUM(o.grand_total_cents), 0)::int AS total_revenue_cents,
                   COALESCE(SUM(CASE WHEN o.status = 'pending' THEN 1 ELSE 0 END), 0)::int
                       AS pending_orders,
                   COALESCE(SUM(CASE WHEN o.created_at >= NOW() - INTERVAL '30 days'
                      THEN o.grand_total_cents ELSE 0 END), 0)::int AS revenue_30d_cents
            FROM customer_order o
            WHERE NOT EXISTS (
                SELECT 1 FROM customer c
                WHERE c.id = o.customer_id AND c.excluded_from_reports
            )
            """
        )
        products = await conn.fetchrow(
            """
            SELECT COUNT(*)::int AS total_products,
                   COUNT(CASE WHEN status = 'published' THEN 1 END)::int AS published_products
            FROM product WHERE deleted_at IS NULL
            """
        )
        customers = await conn.fetchrow(
            "SELECT COUNT(*)::int AS total_customers FROM customer "
            "WHERE deleted_at IS NULL AND excluded_from_reports = FALSE"
        )
        return {
            "total_orders": revenue["total_orders"],
            "total_revenue_cents": revenue["total_revenue_cents"],
            "pending_orders": revenue["pending_orders"],
            "revenue_30d_cents": revenue["revenue_30d_cents"],
            "total_products": products["total_products"],
            "published_products": products["published_products"],
            "total_customers": customers["total_customers"],
        }


async def list_discounts(pool: Any) -> list[dict]:
    """折扣列表：含规则 + 限制条件。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT d.id, d.code, d.status, d.created_at, d.updated_at,
                   rule.rule,
                   COALESCE(conditions.conditions, '[]'::jsonb) AS conditions
            FROM discount d
            LEFT JOIN LATERAL (
                SELECT jsonb_build_object(
                    'id', dr.id, 'rule_type', dr.rule_type, 'amount_cents', dr.amount_cents,
                    'percent', dr.percent, 'min_subtotal_cents', dr.min_subtotal_cents,
                    'region_codes', dr.region_codes, 'valid_from', dr.valid_from,
                    'valid_until', dr.valid_until, 'max_uses', dr.max_uses,
                    'uses_count', dr.uses_count
                ) AS rule
                FROM discount_rule dr WHERE dr.discount_id = d.id
            ) rule ON true
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', dc.id, 'condition_type', dc.condition_type, 'target_id', dc.target_id
                )) AS conditions
                FROM discount_condition dc WHERE dc.discount_id = d.id
            ) conditions ON true
            WHERE d.deleted_at IS NULL
            ORDER BY d.created_at DESC
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_gift_cards(pool: Any) -> list[dict]:
    """礼品卡列表。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, code, initial_balance_cents, balance_cents, currency, status,
                   expires_at, created_at, updated_at
            FROM gift_card WHERE deleted_at IS NULL ORDER BY created_at DESC
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_return_requests(pool: Any, *, order_id: str | None = None) -> list[dict]:
    """退货申请列表；order_id 可选过滤。"""
    async with pool.acquire() as conn:
        where = "WHERE order_id = $1" if order_id else ""
        params = [order_id] if order_id else []
        rows = await conn.fetch(
            f"""
            SELECT id, order_id, status, items, refund_amount_cents, created_at, updated_at
            FROM return_request {where} ORDER BY created_at DESC
            """,
            *params,
        )
        return [_row_to_dict(r) for r in rows]


async def list_swaps(pool: Any, *, order_id: str | None = None) -> list[dict]:
    """换货单列表；order_id 可选过滤。"""
    async with pool.acquire() as conn:
        where = "WHERE order_id = $1" if order_id else ""
        params = [order_id] if order_id else []
        rows = await conn.fetch(
            f"""
            SELECT id, order_id, status, return_items, new_items, price_difference_cents,
                   payment_status, fulfillment_id, created_at, updated_at
            FROM swap {where} ORDER BY created_at DESC
            """,
            *params,
        )
        return [_row_to_dict(r) for r in rows]


async def list_claims(pool: Any, *, order_id: str | None = None) -> list[dict]:
    """客诉索赔列表；order_id 可选过滤。"""
    async with pool.acquire() as conn:
        where = "WHERE order_id = $1" if order_id else ""
        params = [order_id] if order_id else []
        rows = await conn.fetch(
            f"""
            SELECT id, order_id, status, claim_type, items, refund_amount_cents, new_items,
                   fulfillment_id, created_at, updated_at
            FROM claim {where} ORDER BY created_at DESC
            """,
            *params,
        )
        return [_row_to_dict(r) for r in rows]


async def list_price_lists(pool: Any) -> list[dict]:
    """价格表列表：含条目（变体 + 价格）。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT pl.id, pl.name, pl.currency, pl.starts_at, pl.ends_at, pl.status, pl.created_at,
                   COALESCE(items.items, '[]'::jsonb) AS items
            FROM price_list pl
            LEFT JOIN LATERAL (
                SELECT jsonb_agg(jsonb_build_object(
                    'id', pli.id, 'variant_id', pli.variant_id, 'price_cents', pli.price_cents,
                    'sku_code', pv.sku_code
                )) AS items
                FROM price_list_item pli
                LEFT JOIN product_variant pv ON pli.variant_id = pv.id
                WHERE pli.price_list_id = pl.id
            ) items ON true
            WHERE pl.deleted_at IS NULL ORDER BY pl.created_at DESC
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_stock_locations(pool: Any) -> list[dict]:
    """仓位/门店列表。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, name, region_code, lat, lng, channel_tags, status, created_at
            FROM stock_location WHERE deleted_at IS NULL ORDER BY created_at DESC
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_sales_channels(pool: Any) -> list[dict]:
    """销售渠道列表：含已发布商品数。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT sc.id, sc.name, sc.status, sc.created_at,
                   COUNT(scp.product_id)::int AS product_count
            FROM sales_channel sc
            LEFT JOIN sales_channel_product scp ON scp.channel_id = sc.id
            WHERE sc.deleted_at IS NULL
            GROUP BY sc.id
            ORDER BY sc.created_at DESC
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_regions_admin(pool: Any) -> list[dict]:
    """区域列表（管理端全字段：含 status / payment_provider_names）。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT code, name, currency, payment_provider_names, status, created_at
            FROM region WHERE deleted_at IS NULL ORDER BY name
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_tax_rates(pool: Any, *, region_code: str | None = None) -> list[dict]:
    """税率列表；region_code 可选过滤。"""
    async with pool.acquire() as conn:
        where = "region_code = $1 AND deleted_at IS NULL" if region_code else "deleted_at IS NULL"
        params = [region_code] if region_code else []
        rows = await conn.fetch(
            f"""
            SELECT id, region_code, name, rate_percent, status, created_at
            FROM tax_rate WHERE {where} ORDER BY created_at DESC
            """,
            *params,
        )
        return [_row_to_dict(r) for r in rows]


async def list_fulfillments(pool: Any, order_id: str) -> list[dict]:
    """某订单的履约单据列表。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, order_id, status, items, provider_name, tracking_number, carrier,
                   created_at, updated_at
            FROM fulfillment WHERE order_id = $1 ORDER BY created_at DESC
            """,
            order_id,
        )
        return [_row_to_dict(r) for r in rows]


async def list_product_categories(pool: Any) -> list[dict]:
    """商品分类列表：按 DFS 序 (lft) 返回，附带父分类名便于展示层级。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT c.id, c.name, c.slug, c.parent_id, p.name AS parent_name,
                   c.status, c.created_at
            FROM product_category c
            LEFT JOIN product_category p ON c.parent_id = p.id
            WHERE c.deleted_at IS NULL
            ORDER BY c.lft
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_product_collections(pool: Any) -> list[dict]:
    """商品合集列表：附带已收录商品数。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT pc.id, pc.name, pc.slug, pc.status, pc.created_at,
                   COUNT(pci.product_id)::int AS product_count
            FROM product_collection pc
            LEFT JOIN product_collection_item pci ON pci.collection_id = pc.id
            WHERE pc.deleted_at IS NULL
            GROUP BY pc.id
            ORDER BY pc.created_at DESC
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_customer_groups(pool: Any) -> list[dict]:
    """买家分组列表：附带成员数。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT cg.id, cg.name, cg.created_at,
                   COUNT(c.id)::int AS member_count
            FROM customer_group cg
            LEFT JOIN customer c ON c.customer_group_id = cg.id AND c.deleted_at IS NULL
            WHERE cg.deleted_at IS NULL
            GROUP BY cg.id
            ORDER BY cg.created_at DESC
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_customer_addresses(pool: Any, customer_id: str) -> list[dict]:
    """某买家的收货地址列表。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, customer_id, recipient_name, phone, address_line1, address_line2,
                   city, region_code, postal_code, is_default, created_at
            FROM customer_address
            WHERE customer_id = $1 AND deleted_at IS NULL
            ORDER BY is_default DESC, created_at DESC
            """,
            customer_id,
        )
        return [_row_to_dict(r) for r in rows]


async def list_app_users(pool: Any) -> list[dict]:
    """管理员 (app_user) 账号列表；不返回密码哈希 / 重置令牌。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, email, name, status, totp_enabled, created_at, updated_at
            FROM "app_user" WHERE deleted_at IS NULL ORDER BY created_at DESC
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_batch_jobs(pool: Any) -> list[dict]:
    """长时任务列表。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, job_type, status, payload, result, created_at, updated_at
            FROM batch_job ORDER BY created_at DESC LIMIT 200
            """
        )
        return [_row_to_dict(r) for r in rows]


# ── app.ext (v2.0 供应商治理 / 全自动仲裁) ──────────────────────────────────
# 表结构在 app/ext/schema.py，不是 obase.commerce_batch_schema，故意独立成
# 一段，跟上面原有商城域的读查询分开摆放。统一改造后这些查询指向的是新的
# 本地表 (supplier/claim/channel_broadcast_log/price_benchmark/
# probe_order_log/affiliate_contract/douyin_conversion_log)，不是已经退休
# 不再写入的旧平行表 (suppliers/rma_claims/channel_broadcast_logs/
# price_benchmarks/probe_order_logs/affiliate_contracts/
# douyin_conversion_logs)——之前这里一直读的是旧表，统一之后 omodul 早就
# 全部改写新表了，旧表数据不会再更新，这几个 admin 只读端点之前一直在读
# 死数据，这次一并修正。


async def list_ext_suppliers(pool: Any) -> list[dict]:
    """供应商列表：信誉分 + escrow 质押余额 + 状态，运营巡查用。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, wallet_account, spatial_polygon, trust_score,
                   escrow_balance, status
            FROM supplier ORDER BY trust_score ASC LIMIT 200
            """
        )
        return [_row_to_dict(r) for r in rows]


async def get_supplier_by_wallet(pool: Any, wallet_account: str) -> dict | None:
    """按 wallet_account 查单个供应商自己的状态（小型供应商门户"查询我的状态"用）。

    供应商目前没有真正的登录体系 (wallet_account 只是自由字符串，不是账号
    凭据)——这是唯一现有的"准身份"标识，先用它做查询入口；wallet_account
    也没有唯一约束 (claim_origin_workflow 允许重复注册)，取最近一次注册的
    那条记录。真正的供应商账号体系是后续工作，不在这轮范围内。
    """
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT id, wallet_account, polygon_name, trust_score,
                   escrow_balance, status, created_at
            FROM supplier
            WHERE wallet_account = $1
            ORDER BY created_at DESC
            LIMIT 1
            """,
            wallet_account,
        )
        return _row_to_dict(row) if row else None


async def list_ext_rma_claims(pool: Any) -> list[dict]:
    """客诉仲裁记录：VLM 判损 + 裁决结果，运营核查用。仲裁字段并入了共享
    claim 表 (见 app/ext/schema.py._ensure_shared_table_local_columns)，
    这里只筛出真正走过仲裁流程的行 (decision IS NOT NULL)。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, order_id, batch_id, user_id, evidence_image_url,
                   vlm_damage_type, vlm_severity, decision, liable_party, created_at
            FROM claim WHERE decision IS NOT NULL
            ORDER BY created_at DESC LIMIT 200
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_ext_broadcast_logs(pool: Any) -> list[dict]:
    """微信视频号播报记录：文案 + 发布状态，运营核查用。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, batch_id, broadcast_type, llm_copywriting, wechat_feed_id,
                   mini_program_path, status, error_message, created_at, published_at
            FROM channel_broadcast_log ORDER BY created_at DESC LIMIT 200
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_ext_price_benchmarks(pool: Any) -> list[dict]:
    """价格基线记录：爬虫/众包小票来源的归一化单价，运营核查定价依据用。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, variant_id, raw_item_name, source_type, competitor_name,
                   raw_price_cents, raw_unit, normalized_price_per_unit, captured_at
            FROM price_benchmark ORDER BY captured_at DESC LIMIT 200
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_ext_probe_order_logs(pool: Any) -> list[dict]:
    """试探单做市日志：试探价 + 观测销售速度 + 状态，运营核查定价引擎用。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, batch_id, probe_price_cents, traffic_exposure,
                   observed_sales_velocity, status, created_at, resolved_at
            FROM probe_order_log ORDER BY created_at DESC LIMIT 200
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_ext_affiliate_contracts(pool: Any) -> list[dict]:
    """抖音达人智能分润契约：领主税/雇佣兵悬赏的绑定关系，运营核查用。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, douyin_uid, contract_type, bound_entity_id, commission_logic,
                   status, created_at
            FROM affiliate_contract ORDER BY created_at DESC LIMIT 200
            """
        )
        return [_row_to_dict(r) for r in rows]


async def list_ext_douyin_conversion_logs(pool: Any) -> list[dict]:
    """抖音引流转化流水：每笔订单产生的分润明细 + 结算状态，运营核查用。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT id, order_id, douyin_uid, contract_id, dividend_amount_cents,
                   settlement_status, created_at
            FROM douyin_conversion_log ORDER BY created_at DESC LIMIT 200
            """
        )
        return [_row_to_dict(r) for r in rows]


async def get_batch_battle_report_summary(pool: Any, batch_id: str) -> dict | None:
    """批次真实履约战报聚合 (Phase 9 补天)：nearby-feed 战报卡的读接口数据源。

    SPEC UI 层映射的"同城履约战报卡片"全部字段都在这里算好，前端不做聚合：
    24 小时内真实战报数 / 新鲜度拟合 (平均新鲜度指数映射到 0-100) / 动态评分
    (情感极性经 oskill.compute_batch_dynamic_rating 贝叶斯平滑成 0-100) /
    核心特征关键词 (跨战报共现计数，取 Top3) / 最近带图实拍 (滚动缩略图条)。

    Args:
        pool: obase.persistence.PgPool。
        batch_id: 批次 UUID。

    Returns:
        聚合 dict；批次不存在时返回 None (调用方据此 404)。
    """
    async with pool.acquire() as conn:
        exists = await conn.fetchval('SELECT 1 FROM "inventory_batch" WHERE id = $1', batch_id)
        if exists is None:
            return None
        rows = await conn.fetch(
            "SELECT id, freshness_index, sentiment_polarity, keywords, "
            "raw_image_url, created_at "
            'FROM "batch_battle_report" WHERE batch_id = $1 '
            "AND status = 'published' ORDER BY created_at DESC",
            batch_id,
        )

    total = len(rows)
    cutoff = datetime.now(UTC) - timedelta(hours=24)
    recent_24h = [r for r in rows if r["created_at"] and r["created_at"] > cutoff]

    # 新鲜度拟合：平均新鲜度指数 (0-1) → 0-100 百分比。全空返回 None 语义 (前端显
    # 示"暂无战报"，不假装有个 0 分拟合)。
    freshness_values = [
        float(r["freshness_index"]) for r in rows if r["freshness_index"] is not None
    ]
    freshness_fit_pct = (
        round(sum(freshness_values) / len(freshness_values) * 100) if freshness_values else None
    )

    # 动态评分：按时间正序逐条贝叶斯平滑 (rows 是 DESC，反着折叠)。
    rating, count = 0.0, 0
    for r in reversed(rows):
        if r["sentiment_polarity"] is None:
            continue
        rating, count = compute_batch_dynamic_rating(rating, count, float(r["sentiment_polarity"]))
    dynamic_rating = rating if count else None

    # 核心特征：跨战报关键词共现计数，取 Top3。
    keyword_counts: Counter[str] = Counter()
    for r in rows:
        if not r["keywords"]:
            continue
        for kw in r["keywords"]:
            if isinstance(kw, str) and kw.strip():
                keyword_counts[kw.strip()] += 1
    top_keywords = [{"keyword": kw, "count": n} for kw, n in keyword_counts.most_common(3)]

    # 最近带图实拍 (滚动缩略图条)：只取有 raw_image_url 的前 3 条。
    recent_images = [r["raw_image_url"] for r in rows if r["raw_image_url"]][:3]

    recent_reports = [
        {
            "report_id": str(r["id"]),
            "freshness_index": (
                float(r["freshness_index"]) if r["freshness_index"] is not None else None
            ),
            "sentiment_polarity": (
                float(r["sentiment_polarity"]) if r["sentiment_polarity"] is not None else None
            ),
            "keywords": r["keywords"] or [],
            "image_url": r["raw_image_url"],
            "created_at": (r["created_at"].isoformat() if r["created_at"] else None),
        }
        for r in rows[:5]
    ]

    return {
        "batch_id": str(batch_id),
        "report_count_24h": len(recent_24h),
        "report_count_total": total,
        "freshness_fit_pct": freshness_fit_pct,
        "dynamic_rating": dynamic_rating,
        "top_keywords": top_keywords,
        "recent_images": recent_images,
        "recent_reports": recent_reports,
    }


def _row_to_dict(row: Any) -> dict:
    """将 asyncpg Record 转为 dict，处理 UUID 和 JSONB 序列化。"""
    if row is None:
        return {}
    d = dict(row)
    for k, v in d.items():
        if hasattr(v, "hex"):  # UUID
            d[k] = str(v)
        elif hasattr(v, "isoformat"):  # datetime
            d[k] = v.isoformat()
        elif isinstance(v, str) and k in (
            "option_values",
            "billing_address",
            "shipping_address",
            "variants",
            "line_items",
            "items",
            "return_items",
            "new_items",
            "rule",
            "conditions",
            "options",
            "payload",
            "result",
            "discounts",
            "gift_cards",
            "spatial_polygon",
            "commission_logic",
        ):
            try:
                parsed = json.loads(v)
                # 历史双编码：jsonb 列里存的是 JSON 字符串时再解一层。
                if k in ("billing_address", "shipping_address") and isinstance(parsed, str):
                    parsed = json.loads(parsed)
                d[k] = parsed
            except (json.JSONDecodeError, TypeError):
                pass
    return d


def _resolve_image_url(option_values: Any, media_assets: Any, shelf_image_url: Any) -> str | None:
    """商品图解析（预订清单/预订列表共用）。

    顺序: 变体 option_values.image_url → 批次 media_assets[0] → 批次货架图。
    option_values / media_assets 在 asyncpg 下可能是 dict/list 或 JSON 字符串。
    """
    for raw_name, raw in (("option_values", option_values), ("media_assets", media_assets)):
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if raw_name == "option_values":
                option_values = parsed
            else:
                media_assets = parsed
    if isinstance(option_values, dict):
        url = option_values.get("image_url")
        if url:
            return str(url)
    if isinstance(media_assets, list) and media_assets:
        first = media_assets[0]
        if isinstance(first, str) and first:
            return first
        if isinstance(first, dict):
            url = first.get("url") or first.get("src")
            if url:
                return str(url)
    if shelf_image_url:
        return str(shelf_image_url)
    return None


async def list_customer_preorders(pool: Any, customer_id: str) -> list[dict]:
    """顾客自己的预订行（preorder_qty > 0）——下单时未配到货、待配货的部分。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT o.id AS order_id, o.status AS order_status, o.created_at,
                   oli.id AS line_id, pv.product_id, p.title,
                   pv.id AS variant_id, oli.quantity, oli.preorder_qty,
                   pv.option_values, ib.media_assets, ib.shelf_image_url
            FROM order_line_item oli
            JOIN customer_order o ON o.id = oli.order_id
            LEFT JOIN inventory_batch ib ON ib.id = oli.batch_id
            LEFT JOIN product_variant pv ON pv.id = COALESCE(oli.variant_id, ib.variant_id)
            LEFT JOIN product p ON p.id = pv.product_id
            WHERE o.customer_id = $1 AND oli.preorder_qty > 0
            ORDER BY o.created_at DESC, oli.created_at
            """,
            customer_id,
        )
        results = []
        for r in rows:
            d = _row_to_dict(r)
            d["image_url"] = _resolve_image_url(
                d.pop("option_values", None),
                d.pop("media_assets", None),
                d.pop("shelf_image_url", None),
            )
            results.append(d)
        return results


async def list_admin_preorders(pool: Any, *, limit: int = 200) -> list[dict]:
    """后台配货队列：全部 preorder_qty > 0 的订单行，最早优先。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT oli.id AS line_id, oli.order_id, o.customer_id,
                   c.name AS customer_name, pv.product_id, p.title,
                   oli.quantity, oli.preorder_qty, oli.created_at,
                   COALESCE(avail.available_qty, 0)::int AS available_qty_now
            FROM order_line_item oli
            JOIN customer_order o ON o.id = oli.order_id
            LEFT JOIN customer c ON c.id = o.customer_id
            LEFT JOIN inventory_batch ib ON ib.id = oli.batch_id
            LEFT JOIN product_variant pv ON pv.id = COALESCE(oli.variant_id, ib.variant_id)
            LEFT JOIN product p ON p.id = pv.product_id
            LEFT JOIN LATERAL (
                SELECT COALESCE(SUM(GREATEST(ib2.stock_qty - ib2.reserved_qty, 0)), 0)
                    AS available_qty
                FROM inventory_batch ib2
                WHERE ib2.variant_id = pv.id AND ib2.deleted_at IS NULL
                  AND ib2.status = 'active' AND ib2.inspection_status = 'passed'
            ) avail ON true
            WHERE oli.preorder_qty > 0
            ORDER BY oli.created_at ASC
            LIMIT $1
            """,
            limit,
        )
        return [_row_to_dict(r) for r in rows]
