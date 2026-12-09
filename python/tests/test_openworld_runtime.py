from __future__ import annotations

import math
import struct
import wave
from pathlib import Path

import pytest

from app import openworld_runtime as ow


def _feature(fid: str, lat: float, lon: float, *, fov: float | None = None):
    props = {
        "datetime": "2026-01-02T03:04:05Z",
        "license": "CC-BY-SA-4.0",
    }
    if fov is not None:
        props["pers:interior_orientation"] = {"field_of_view": fov, "camera_model": "Insta360"}
    return {
        "id": fid,
        "geometry": {"coordinates": [lon, lat]},
        "properties": props,
        "assets": {
            "thumb": {"href": f"https://panoramax.example/{fid}-thumb.jpg"},
            "hd": {"href": f"https://panoramax.example/{fid}.jpg"},
        },
        "collection": "seq-1",
        "providers": [{"name": "Example Panoramax"}],
    }


def test_bbox_clamps_radius_and_is_ordered():
    min_lon, min_lat, max_lon, max_lat = ow._bbox(48.85, 2.35, 99999)
    assert min_lon < max_lon
    assert min_lat < max_lat
    assert 0 < max_lat - min_lat < 0.05
    # 高纬度经度跨度必须自然放大，避免搜索框在极地变窄。
    _, _, lon_span_high, _ = ow._bbox(80, 0, 500)
    _, _, lon_span_low, _ = ow._bbox(0, 0, 500)
    assert lon_span_high > lon_span_low


def test_search_street_marks_360_and_allowlists_images(monkeypatch):
    ow._STREET_IMAGE_ALLOWLIST.clear()
    payload = {
        "features": [
            _feature("a", 48.8566, 2.3522, fov=360),
            _feature("b", 48.8570, 2.3530),
        ],
    }
    monkeypatch.setattr(ow, "_http_json", lambda *a, **k: payload)
    out = ow.search_street(48.8566, 2.3522, radius_m=300, limit=5)
    assert out["count"] == 2
    assert out["features"][0]["is_360"] is True
    assert out["features"][1]["is_360"] is False
    assert out["features"][0]["distance_m"] <= out["features"][1]["distance_m"]
    assert "https://panoramax.example/a.jpg" in ow._STREET_IMAGE_ALLOWLIST


def test_http_json_rejects_non_https_url():
    with pytest.raises(ow.OpenWorldParamError):
        ow._http_json("http://example.com/data.json")


def test_fetch_street_image_rejects_unknown_url():
    ow._STREET_IMAGE_ALLOWLIST.clear()
    with pytest.raises(ow.OpenWorldParamError):
        ow.fetch_street_image("https://example.com/evil.jpg")


class _Resp:
    def __init__(self, body: bytes, ctype: str = "image/jpeg"):
        self._body = body
        self.headers = {"content-type": ctype}

    def read(self, n: int = -1):
        if n < 0:
            out, self._body = self._body, b""
            return out
        out, self._body = self._body[:n], self._body[n:]
        return out

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_street_image_reads_bytes(monkeypatch):
    url = "https://panoramax.example/a.jpg"
    ow._STREET_IMAGE_ALLOWLIST.clear()
    ow._STREET_IMAGE_ALLOWLIST[url] = None
    monkeypatch.setattr(ow.urllib.request, "urlopen", lambda *a, **k: _Resp(b"\xff\xd8\xff"))
    body, ctype = ow.fetch_street_image(url)
    assert body == b"\xff\xd8\xff"
    assert ctype == "image/jpeg"


def test_parse_script_text_supports_prefix_and_bare_lines():
    segs = ow.parse_script_text("A: 你好\nB：世界\n没有前缀")
    assert segs == [
        {"speaker": "A", "text": "你好"},
        {"speaker": "B", "text": "世界"},
        {"speaker": "A", "text": "没有前缀"},
    ]
    with pytest.raises(ow.OpenWorldParamError):
        ow.parse_script_text("   \n")


def test_concat_wavs_resamples_and_inserts_gap(tmp_path: Path):
    paths = []
    for i, rate in enumerate((22050, 24000)):
        path = tmp_path / f"{i}.wav"
        with wave.open(str(path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(rate)
            data = b"".join(
                struct.pack("<h", int(2000 * math.sin(2 * math.pi * 440 * t / rate)))
                for t in range(rate // 10)
            )
            wf.writeframes(data)
        paths.append(path)
    out = ow.concat_wavs(paths, tmp_path / "out.wav", gap_ms=200)
    assert out["duration_s"] == pytest.approx(0.4, abs=0.02)
    with wave.open(str(tmp_path / "out.wav"), "rb") as wf:
        assert wf.getframerate() == 22050
        assert wf.getnchannels() == 1
        assert wf.getnframes() == pytest.approx(8820, abs=100)


def test_depth_capabilities_reports_missing(tmp_path: Path):
    caps = ow.depth_capabilities(tmp_path)
    assert caps["installed"] is False
    assert caps["engine"].startswith("depth-anything-v3")
    assert "Apache" in caps["license"]


def test_world_models_are_real_and_licensed():
    ids = {m["id"] for m in ow.WORLD_MODELS}
    assert {"hy-world-2", "hy-worldplay", "matrix-game", "da3", "vggt"} <= ids
    for m in ow.WORLD_MODELS:
        assert m["repo"].startswith("https://github.com/")
        assert m["license"]
        assert m["note"]
    matrix = next(m for m in ow.WORLD_MODELS if m["id"] == "matrix-game")
    assert matrix["license"] == "Apache-2.0"


def test_unproject_view_uses_intrinsics_and_y_up():
    np = pytest.importorskip("numpy")
    depth = np.full((3, 3), 2.0, dtype=np.float32)
    conf = np.ones((3, 3), dtype=np.float32)
    intrinsic = np.array([[1.0, 0.0, 1.0], [0.0, 1.0, 1.0], [0.0, 0.0, 1.0]], dtype=np.float32)
    extrinsic = np.eye(4, dtype=np.float32)[:3, :]
    rgb = np.zeros((3, 3, 3), dtype=np.uint8)
    rgb[1, 1] = (10, 20, 30)
    points, colors = ow._unproject_view(depth, conf, intrinsic, extrinsic, rgb)
    assert points.shape == (9, 3)
    # Pixel (1,1) is the principal point: camera (0,0,2); Y is flipped for PLY.
    center = points[4]
    assert center[0] == pytest.approx(0.0)
    assert center[1] == pytest.approx(0.0)
    assert center[2] == pytest.approx(2.0)
    assert tuple(colors[4]) == (10, 20, 30)
    # Pixel (2,2) is +1,+1 at z=2, then Y flips to -1.
    assert points[8][0] == pytest.approx(2.0)
    assert points[8][1] == pytest.approx(-2.0)


def test_binary_ply_header_and_size(tmp_path: Path):
    np = pytest.importorskip("numpy")
    points = np.array([[0, 0, 0], [1, 2, 3]], dtype=np.float32)
    colors = np.array([[255, 0, 0], [0, 255, 0]], dtype=np.uint8)
    out = tmp_path / "cloud.ply"
    info = ow._write_binary_ply(out, points, colors, views=2, note="test")
    raw = out.read_bytes()
    header, body = raw.split(b"end_header\n", 1)
    assert b"format binary_little_endian 1.0" in header
    assert b"element vertex 2" in header
    assert len(body) == 2 * 15
    assert info["points"] == 2
    assert info["bytes"] == len(raw)


def test_scene_ply_path_rejects_traversal(tmp_path: Path):
    with pytest.raises(ow.OpenWorldParamError):
        ow.scene_ply_path(tmp_path, "../secret")
    with pytest.raises(ow.OpenWorldNotFound):
        ow.scene_ply_path(tmp_path, "missing")


def test_estimate_depth_runs_without_undefined_max_points(monkeypatch, tmp_path):
    """Regression: the single-image path must not reference a local max_points."""
    import sys
    import types

    import numpy as np
    from PIL import Image

    img = tmp_path / "room.jpg"
    Image.new("RGB", (64, 48), (120, 90, 60)).save(img)

    monkeypatch.setattr(ow, "depth_capabilities", lambda root: {"ready": True})

    class FakeSession:
        def get_inputs(self):
            return [types.SimpleNamespace(name="image")]

        def run(self, _names, _feed):
            depth = np.linspace(0.5, 2.5, 322 * 322, dtype=np.float32).reshape(1, 1, 322, 322)
            conf = np.ones((1, 1, 322, 322), dtype=np.float32)
            return [depth, conf]

    monkeypatch.setitem(sys.modules, "onnxruntime",
                        types.SimpleNamespace(InferenceSession=lambda *a, **k: FakeSession()))
    out = ow.estimate_depth(str(img), tmp_path)
    assert out["width"] == 64
    assert out["height"] == 48
    assert out["source_data_url"].startswith("data:image/jpeg;base64,")
    assert out["depth_data_url"].startswith("data:image/png;base64,")
    assert out["near"] < out["far"]
