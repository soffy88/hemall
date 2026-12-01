import pytest

from app.scale_barcode import (
    LabelBarcodeError,
    gs1_check_digit,
    parse_label_barcode,
    price_matches,
    recompute_total_cents,
)

# 2026-12-01 实物标签：土豆 330011，0.97 元，162 g
REAL_LABEL = "233001100097001629"


def test_gs1_check_digit_real_sample():
    assert gs1_check_digit(REAL_LABEL[:17]) == 9


def test_parse_real_sample():
    parsed = parse_label_barcode(REAL_LABEL)
    assert parsed == {"item_code": "330011", "total_cents": 97, "weight_g": 162}


def test_parse_rejects_tampered_check_digit():
    with pytest.raises(LabelBarcodeError):
        parse_label_barcode(REAL_LABEL[:17] + "0")


def test_parse_rejects_tampered_payload():
    bad = REAL_LABEL[:5] + "9" + REAL_LABEL[6:]
    with pytest.raises(LabelBarcodeError):
        parse_label_barcode(bad)


def test_parse_rejects_wrong_prefix():
    code = "1" + REAL_LABEL[1:17]
    code += str(gs1_check_digit(code))
    with pytest.raises(LabelBarcodeError):
        parse_label_barcode(code)


def test_parse_rejects_garbage():
    for bad in ["", "123", "23300110009700162a", "2" * 19, None]:
        with pytest.raises(LabelBarcodeError):
            parse_label_barcode(bad)  # type: ignore[arg-type]


def test_recompute_matches_real_label():
    # 土豆系统价 300 分/斤；162 g -> 97 分，与标签总价一致
    assert recompute_total_cents(162, 300) == 97
    assert price_matches(97, recompute_total_cents(162, 300))


def test_recompute_rounding():
    assert recompute_total_cents(333, 410) == 273
    assert recompute_total_cents(250, 700) == 350
