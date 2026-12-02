"""预包装工作台汇总 — 纯函数测试。"""

from __future__ import annotations

from datetime import date

from app.scale_pending import prepack_day_bounds, summarize_prepack


def _line(**over):
    line = {
        "sku_code": "330011",
        "name": "土豆",
        "pricing_mode": "weight",
        "weight_grams": 500,
        "quantity": None,
        "amount_cents": 300,
        "status": "pending",
    }
    line.update(over)
    return line


def test_day_bounds_shanghai():
    start, end = prepack_day_bounds(date(2026, 12, 2))
    assert start.isoformat() == "2026-12-02T00:00:00+08:00"
    assert end.isoformat() == "2026-12-03T00:00:00+08:00"


def test_summarize_groups_and_totals():
    lines = [
        _line(weight_grams=500, amount_cents=300),  # 土豆 pending
        _line(weight_grams=600, amount_cents=360),  # 土豆 pending
        _line(weight_grams=400, amount_cents=240, status="settled"),
        _line(weight_grams=450, amount_cents=270, status="void"),
        _line(
            sku_code="330101",
            name="鸡蛋(30枚)",
            pricing_mode="piece",
            weight_grams=None,
            quantity=1,
            amount_cents=1500,
            status="settled",
        ),
    ]
    board = summarize_prepack(lines)

    assert board["totals"] == {
        "packs": 5,
        "pending": 2,
        "settled": 2,
        "void": 1,
        "pending_amount_cents": 660,
        "settled_amount_cents": 1740,
    }
    groups = {g["name"]: g for g in board["groups"]}
    potato = groups["土豆"]
    assert potato["packs"] == 4
    assert potato["pending"] == 2 and potato["settled"] == 1 and potato["void"] == 1
    assert potato["weight_grams"] == 1950
    assert potato["pending_amount_cents"] == 660
    assert potato["sell_through"] == round(1 / 3, 4)
    eggs = groups["鸡蛋(30枚)"]
    assert eggs["quantity"] == 1
    assert eggs["sell_through"] == 1.0
    # 待售多的排前面
    assert board["groups"][0]["name"] == "土豆"


def test_summarize_empty_and_all_void():
    assert summarize_prepack([])["totals"]["packs"] == 0
    board = summarize_prepack([_line(status="void")])
    assert board["groups"][0]["sell_through"] is None
