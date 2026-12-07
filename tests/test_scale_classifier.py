"""分类头（影子模式）纯函数与加载逻辑单测。

只测 app/scale_vision.py 里的 numpy 数学：softmax / top-k / 门控 /
ClassifierHead 加载与预测。不触 DB、不触 ONNX 模型。
"""

from __future__ import annotations

import json

import numpy as np
import pytest

from app.scale_vision import (
    ClassifierHead,
    apply_classifier_primary,
    classifier_topk,
    softmax_rows,
)

CLASSES = [
    {"sku": "VEG-011", "name_cn": "土豆", "variant_id": "v-potato"},
    {"sku": "VEG-027", "name_cn": "大蒜", "variant_id": "v-garlic"},
    {"sku": "__EMPTY__", "name_cn": "无货", "variant_id": None},
]


def test_softmax_rows_known_values():
    logits = np.array([[0.0, 0.0], [1.0, 0.0]], dtype=np.float32)
    probs = softmax_rows(logits)
    assert probs[0] == pytest.approx([0.5, 0.5])
    e = np.exp(1.0)
    assert probs[1] == pytest.approx([e / (e + 1), 1 / (e + 1)])
    assert probs.sum(axis=1) == pytest.approx([1.0, 1.0])


def test_softmax_rows_numerically_stable():
    # 大 logits 不溢出，结果仍是合法概率
    probs = softmax_rows(np.array([[1000.0, 999.0, -1000.0]], dtype=np.float32))
    assert np.isfinite(probs).all()
    assert probs.sum() == pytest.approx(1.0)
    assert probs[0, 0] > probs[0, 1] > probs[0, 2]


def test_classifier_topk_ordering_and_gate_pass():
    probs = np.array([0.2, 0.7, 0.1], dtype=np.float32)
    out = classifier_topk(probs, CLASSES, gate=0.5)
    assert out["top1"]["sku"] == "VEG-027"
    assert out["top1"]["prob"] == pytest.approx(0.7)
    assert [t["sku"] for t in out["top3"]] == ["VEG-027", "VEG-011", "__EMPTY__"]
    assert out["gate_pass"] is True
    assert out["is_empty"] is False


def test_classifier_topk_gate_blocks_low_confidence():
    probs = np.array([0.4, 0.35, 0.25], dtype=np.float32)
    out = classifier_topk(probs, CLASSES, gate=0.5)
    assert out["top1"]["sku"] == "VEG-011"
    assert out["gate_pass"] is False


def test_classifier_topk_gate_boundary_is_inclusive():
    probs = np.array([0.5, 0.3, 0.2], dtype=np.float32)
    out = classifier_topk(probs, CLASSES, gate=0.5)
    assert out["gate_pass"] is True


def test_classifier_topk_empty_class():
    probs = np.array([0.1, 0.2, 0.7], dtype=np.float32)
    out = classifier_topk(probs, CLASSES, gate=0.5)
    assert out["top1"]["sku"] == "__EMPTY__"
    assert out["top1"]["variant_id"] is None
    assert out["is_empty"] is True
    assert out["gate_pass"] is True


def _write_head(tmp_path, W, b, classes=CLASSES, gate=0.5):
    np.savez_compressed(
        tmp_path / "weights.npz",
        W=np.asarray(W, dtype=np.float32),
        b=np.asarray(b, dtype=np.float32),
        classes=np.array([c["sku"] for c in classes]),
    )
    (tmp_path / "classes.json").write_text(
        json.dumps(
            {
                "gate": gate,
                "empty_sku": "__EMPTY__",
                "feature_dim": len(W[0]),
                "classes": classes,
            }
        ),
        encoding="utf-8",
    )


def test_head_load_and_predict_matches_manual_softmax(tmp_path):
    # dim=2 小 fixture：手算 logits 应为 [2, 0, 1] -> top1 土豆
    W = [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]]
    b = [0.0, 0.0, -1.0]
    _write_head(tmp_path, W, b)
    head = ClassifierHead.load(tmp_path)
    assert head is not None
    emb = np.array([2.0, 0.0], dtype=np.float32)
    out = head.predict(emb)
    manual = softmax_rows(np.array([[2.0, 0.0, 1.0]], dtype=np.float32))[0]
    assert out["top1"]["sku"] == "VEG-011"
    assert out["top1"]["prob"] == pytest.approx(float(manual[0]), abs=1e-6)
    assert [t["prob"] for t in out["top3"]] == pytest.approx(
        [float(manual[0]), float(manual[2]), float(manual[1])], abs=1e-6
    )


def test_head_load_missing_dir_returns_none(tmp_path):
    assert ClassifierHead.load(tmp_path / "does-not-exist") is None
    assert ClassifierHead.load(tmp_path) is None  # 空目录同样关闭影子


def test_head_load_bad_shapes_returns_none(tmp_path):
    # W 行数与 classes 数不一致 -> 拒绝加载（影子关闭，主链不受影响）
    _write_head(tmp_path, [[1.0, 0.0], [0.0, 1.0]], [0.0, 0.0])
    assert ClassifierHead.load(tmp_path) is None


# ── 当家决策纯函数 apply_classifier_primary ─────────────────────────────

NN_CANDS = [
    {"variant_id": "v-garlic", "score": 0.97},
    {"variant_id": "v-potato", "score": 0.95},
    {"variant_id": "v-onion", "score": 0.93},
]


def _pred(top1_sku="OLD-0232", top1_variant="v-qjj", prob=0.8,
          gate_pass=True, is_empty=False):
    return {
        "top1": {"sku": top1_sku, "name": "青尖椒",
                 "variant_id": top1_variant, "prob": prob},
        "top3": [],
        "gate_pass": gate_pass,
        "is_empty": is_empty,
    }


def test_primary_gate_pass_decides_single_candidate():
    final, decision = apply_classifier_primary(NN_CANDS, _pred(), True)
    assert decision == "classifier"
    assert final == [{"variant_id": "v-qjj", "score": pytest.approx(0.8)}]


def test_primary_gate_fail_falls_back_to_nn():
    final, decision = apply_classifier_primary(
        NN_CANDS, _pred(prob=0.3, gate_pass=False), True)
    assert decision == "nn_fallback"
    assert final == NN_CANDS


def test_primary_empty_suppresses_candidates():
    final, decision = apply_classifier_primary(
        NN_CANDS,
        _pred(top1_sku="__EMPTY__", top1_variant=None, prob=0.9, is_empty=True),
        True)
    assert decision == "classifier_empty"
    assert final == []


def test_primary_off_returns_nn_unchanged():
    final, decision = apply_classifier_primary(NN_CANDS, _pred(), False)
    assert decision == "nn"
    assert final == NN_CANDS


def test_primary_missing_head_falls_back():
    final, decision = apply_classifier_primary(NN_CANDS, None, True)
    assert decision == "nn_fallback"
    assert final == NN_CANDS


def test_primary_top1_without_variant_falls_back():
    final, decision = apply_classifier_primary(
        NN_CANDS, _pred(top1_variant=None), True)
    assert decision == "nn_fallback"
    assert final == NN_CANDS
