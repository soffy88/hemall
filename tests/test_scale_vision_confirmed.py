"""add_confirmed_frame 回灌测试：确认帧必须真正进入向量索引。

回归背景：旧实现把 data:{sha16} 伪 URL 传给 _add_image_to_index，
_fetch_image 取不到图便静默跳过，接口返回 200 但索引条目从不增加，
“越用越准”闭环实际失效。修复后直接以帧字节嵌入。
"""

import hashlib
import io

import numpy as np
import pytest

pytest.importorskip("faiss")
from PIL import Image  # noqa: E402

from app.scale_vision import ONNXRecognizer, VectorIndex  # noqa: E402

DIM = 384


def _jpeg(color: tuple[int, int, int]) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color).save(buf, format="JPEG")
    return buf.getvalue()


class _StubModel:
    """固定输出非零特征向量，避免真实 ONNX 模型依赖。"""

    def infer(self, input_tensor: np.ndarray) -> np.ndarray:
        return np.full((1, DIM), 0.5, dtype=np.float32)


def _make_recognizer(tmp_path, monkeypatch) -> ONNXRecognizer:
    import app.scale_vision as sv

    monkeypatch.setattr(sv, "INDEX_FILE", tmp_path / "index.faiss")
    monkeypatch.setattr(sv, "META_FILE", tmp_path / "meta.json")
    monkeypatch.setattr(sv, "EMBEDDINGS_FILE", tmp_path / "embeddings.npy")
    rec = ONNXRecognizer()
    rec._initialized = True
    rec.model = _StubModel()  # type: ignore[assignment]
    rec.index = VectorIndex(DIM)
    return rec


@pytest.mark.asyncio
async def test_confirmed_frame_enters_index(tmp_path, monkeypatch):
    rec = _make_recognizer(tmp_path, monkeypatch)
    img = _jpeg((200, 30, 30))
    await rec.add_confirmed_frame(img, "variant-1", "confirmed")
    assert rec.index.index.ntotal == 1
    entry = rec.index.entries[0]
    assert entry.variant_id == "variant-1"
    assert entry.image_sha256 == hashlib.sha256(img).hexdigest()


@pytest.mark.asyncio
async def test_confirmed_frame_dedupes_by_sha(tmp_path, monkeypatch):
    rec = _make_recognizer(tmp_path, monkeypatch)
    img = _jpeg((30, 200, 30))
    await rec.add_confirmed_frame(img, "variant-1", "confirmed")
    await rec.add_confirmed_frame(img, "variant-1", "confirmed")
    assert rec.index.index.ntotal == 1
    assert rec.index.entries[0].confirmed_count == 1


@pytest.mark.asyncio
async def test_confirmed_frames_accumulate(tmp_path, monkeypatch):
    rec = _make_recognizer(tmp_path, monkeypatch)
    await rec.add_confirmed_frame(_jpeg((10, 10, 200)), "variant-1", "confirmed")
    await rec.add_confirmed_frame(_jpeg((200, 200, 10)), "variant-2", "confirmed")
    assert rec.index.index.ntotal == 2
    assert {e.variant_id for e in rec.index.entries} == {"variant-1", "variant-2"}
