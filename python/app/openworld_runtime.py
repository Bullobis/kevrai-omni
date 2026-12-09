"""Open-world lab runtime: street imagery, monocular depth and audio assembly.

The feature group is deliberately built from pieces that can run on an ordinary
laptop:

* **Street Atlas** — federated Panoramax imagery (open licence, no API key).
* **Single/multi-image world** — Depth Anything 3 Small (8-bit ONNX).  One view
  becomes a 2.5D point cloud; 2–6 views are fused with DA3's own camera poses
  into a downloadable binary PLY.  This is still a reconstruction, not a claim
  of a full interactive world model.
* **Audio workshop** — script assembly plus local Piper/Kokoro WAV concatenation.

Heavy optional dependencies (onnxruntime, PIL, numpy) are imported lazily so
catalog browsing and the rest of the sidecar stay usable without them.  No
network call happens at import time.
"""
from __future__ import annotations

import base64
import io
import math
import re
import time
import urllib.parse
import urllib.request
import uuid
import wave
from array import array
from collections import OrderedDict
from pathlib import Path
from typing import Any

from . import USER_AGENT

PANORAMAX_SEARCH = "https://api.panoramax.xyz/api/search"
PANORAMAX_LICENSE = "CC-BY-SA-4.0"
PANORAMAX_ATTRIBUTION = "Panoramax contributors · CC-BY-SA-4.0"

DEPTH_REPO = "en970/depth-anything-v3-small-onnx"
DEPTH_URL = (
    "https://huggingface.co/en970/depth-anything-v3-small-onnx/"
    "resolve/main/onnx/model_quantized.onnx"
)
DEPTH_MIRROR = (
    "https://hf-mirror.com/en970/depth-anything-v3-small-onnx/"
    "resolve/main/onnx/model_quantized.onnx"
)
DEPTH_MIN_BYTES = 20 * 1024 * 1024
DEPTH_INPUT_SIZE = 322
MAX_IMAGE_BYTES = 12 * 1024 * 1024


class OpenWorldError(RuntimeError):
    """Base error for the open-world lab."""


class OpenWorldParamError(OpenWorldError):
    """Invalid user input."""


class OpenWorldUnavailable(OpenWorldError):
    """An optional engine or model is not installed."""


class OpenWorldNotFound(OpenWorldError):
    """A requested scene/artifact does not exist."""


class OpenWorldNetworkError(OpenWorldError):
    """An upstream open-data service could not be reached."""


# Exact image URLs produced by a recent search.  A proxy that accepts arbitrary
# URLs is an SSRF primitive; keeping an allow-list means the renderer can only
# fetch images the search actually returned.
_STREET_IMAGE_ALLOWLIST: OrderedDict[str, None] = OrderedDict()
_STREET_ALLOWLIST_MAX = 4000


def _remember_image(url: str) -> None:
    if not url:
        return
    _STREET_IMAGE_ALLOWLIST[url] = None
    _STREET_IMAGE_ALLOWLIST.move_to_end(url)
    while len(_STREET_IMAGE_ALLOWLIST) > _STREET_ALLOWLIST_MAX:
        _STREET_IMAGE_ALLOWLIST.popitem(last=False)


def _http_json(url: str, timeout: float = 20.0) -> Any:
    if urllib.parse.urlparse(url).scheme != "https":
        raise OpenWorldParamError("上游 JSON 只允许 https")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310 - scheme checked above
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https only
            raw = resp.read()
    except Exception as exc:  # noqa: BLE001
        raise OpenWorldNetworkError(f"上游服务不可达：{exc}") from exc
    try:
        import json

        return json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise OpenWorldNetworkError("上游返回了无法解析的数据") from exc


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(max(0.0, min(1.0, a))))


def _bbox(lat: float, lon: float, radius_m: float) -> tuple[float, float, float, float]:
    """Return (min_lon, min_lat, max_lon, max_lat) for a small search box."""
    lat = max(-85.0, min(85.0, float(lat)))
    lon = max(-180.0, min(180.0, float(lon)))
    radius_m = max(50.0, min(2000.0, float(radius_m)))
    dlat = radius_m / 110_540.0
    dlon = radius_m / (111_320.0 * max(0.05, math.cos(math.radians(lat))))
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat)


def _asset(feature: dict[str, Any], *names: str) -> str:
    assets = feature.get("assets") or {}
    for name in names:
        item = assets.get(name)
        if isinstance(item, dict) and isinstance(item.get("href"), str):
            return item["href"]
    return ""


def search_street(
    lat: float,
    lon: float,
    *,
    radius_m: float = 350.0,
    limit: int = 12,
) -> dict[str, Any]:
    """Search nearby open street-level imagery through the Panoramax federation."""
    if not (-90 <= float(lat) <= 90) or not (-180 <= float(lon) <= 180):
        raise OpenWorldParamError("经纬度超出范围")
    limit = max(1, min(24, int(limit)))
    radius_m = max(50.0, min(2000.0, float(radius_m)))
    min_lon, min_lat, max_lon, max_lat = _bbox(lat, lon, radius_m)
    query = urllib.parse.urlencode({
        "bbox": f"{min_lon:.7f},{min_lat:.7f},{max_lon:.7f},{max_lat:.7f}",
        "limit": str(limit),
    })
    data = _http_json(f"{PANORAMAX_SEARCH}?{query}")
    features = data.get("features") if isinstance(data, dict) else None
    if not isinstance(features, list):
        features = []
    out: list[dict[str, Any]] = []
    for f in features:
        if not isinstance(f, dict):
            continue
        geom = f.get("geometry") or {}
        coords = geom.get("coordinates") if isinstance(geom, dict) else None
        if not (isinstance(coords, list) and len(coords) >= 2):
            continue
        try:
            flon, flat = float(coords[0]), float(coords[1])
        except (TypeError, ValueError):
            continue
        props = f.get("properties") or {}
        interior = props.get("pers:interior_orientation") or {}
        fov = interior.get("field_of_view") if isinstance(interior, dict) else None
        try:
            is_360 = fov is not None and float(fov) >= 350.0
        except (TypeError, ValueError):
            is_360 = False
        image = _asset(f, "hd", "sd", "thumb")
        thumb = _asset(f, "thumb", "sd", "hd")
        if not image:
            continue
        _remember_image(image)
        if thumb:
            _remember_image(thumb)
        provider = ""
        providers = f.get("providers") or []
        if isinstance(providers, list) and providers:
            provider = str((providers[0] or {}).get("name") or "")
        out.append({
            "id": str(f.get("id") or ""),
            "lat": flat,
            "lon": flon,
            "distance_m": round(_haversine_m(float(lat), float(lon), flat, flon), 1),
            "image_url": image,
            "thumb_url": thumb or image,
            "is_360": is_360,
            "azimuth": props.get("view:azimuth"),
            "datetime": props.get("datetime") or props.get("datetimetz") or "",
            "license": props.get("license") or PANORAMAX_LICENSE,
            "producer": provider or str(props.get("geovisio:producer") or ""),
            "sequence_id": str(f.get("collection") or ""),
            "camera": str(interior.get("camera_model") or "") if isinstance(interior, dict) else "",
        })
    out.sort(key=lambda x: x["distance_m"])
    return {
        "features": out,
        "count": len(out),
        "center": {"lat": float(lat), "lon": float(lon)},
        "radius_m": radius_m,
        "license": PANORAMAX_LICENSE,
        "attribution": PANORAMAX_ATTRIBUTION,
        "source": PANORAMAX_SEARCH,
    }


def fetch_street_image(url: str) -> tuple[bytes, str]:
    """Fetch one previously returned Panoramax image through the sidecar."""
    url = str(url or "").strip()
    if url not in _STREET_IMAGE_ALLOWLIST:
        raise OpenWorldParamError("图片地址不在本次街景搜索结果中")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise OpenWorldParamError("只允许 https 图片")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310 - https checked above
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - https only
            ctype = str(resp.headers.get("content-type") or "image/jpeg").split(";")[0]
            if not ctype.startswith("image/"):
                raise OpenWorldParamError("上游返回的不是图片")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    raise OpenWorldParamError("图片超过 12MB 上限")
                chunks.append(chunk)
    except OpenWorldError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise OpenWorldNetworkError(f"图片下载失败：{exc}") from exc
    return b"".join(chunks), ctype


# ---------------------------------------------------------------------------
# Depth Anything V2 (ONNX)
# ---------------------------------------------------------------------------


def depth_model_path(data_root: Path | str) -> Path:
    return Path(data_root) / "openworld" / "depth" / "model.onnx"


def depth_capabilities(data_root: Path | str) -> dict[str, Any]:
    path = depth_model_path(data_root)
    installed = path.is_file() and path.stat().st_size >= DEPTH_MIN_BYTES
    try:
        import onnxruntime  # noqa: F401
        ort_ok = True
    except Exception:  # noqa: BLE001
        ort_ok = False
    return {
        "engine": "depth-anything-v3-small-q8",
        "installed": installed,
        "onnxruntime": ort_ok,
        "ready": bool(installed and ort_ok),
        "path": str(path),
        "size_bytes": path.stat().st_size if path.is_file() else 0,
        "download_mb": 29,
        "license": "Apache-2.0（DA3 8-bit 社区导出）",
        "source": f"https://huggingface.co/{DEPTH_REPO}",
        "upstream": "https://github.com/ByteDance-Seed/Depth-Anything-3",
        "note": "Depth Anything 3 单目深度 → 2.5D 点云；不是可自由行走的完整世界模型。",
    }


def ensure_depth_model(data_root: Path | str) -> dict[str, Any]:
    """Download the 29MB DA3 8-bit ONNX weight from HF or the CN mirror."""
    target = depth_model_path(data_root)
    if target.is_file() and target.stat().st_size >= DEPTH_MIN_BYTES:
        return depth_capabilities(data_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    last: Exception | None = None
    for url in (DEPTH_URL, DEPTH_MIRROR):
        tmp = target.with_suffix(".onnx.part")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310 - https checked above
            with urllib.request.urlopen(req, timeout=180) as resp, open(tmp, "wb") as fh:  # noqa: S310
                total = 0
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > 300 * 1024 * 1024:
                        raise OpenWorldError("模型文件异常超过 300MB")
                    fh.write(chunk)
            if tmp.stat().st_size < DEPTH_MIN_BYTES:
                raise OpenWorldError("下载的模型文件不完整")
            tmp.replace(target)
            return depth_capabilities(data_root)
        except Exception as exc:  # noqa: BLE001
            last = exc
            tmp.unlink(missing_ok=True)
    raise OpenWorldNetworkError(f"深度模型下载失败（主站与镜像均不可达）：{last}")


def estimate_depth(
    image_path: str,
    data_root: Path | str,
    *,
    max_side: int = 1024,
) -> dict[str, Any]:
    """Run Depth Anything 3 small (8-bit ONNX) and return a source/depth pair."""
    path = Path(image_path).expanduser()
    if not path.is_file():
        raise OpenWorldParamError(f"图片不存在：{image_path}")
    if path.stat().st_size > MAX_IMAGE_BYTES:
        raise OpenWorldParamError("图片超过 12MB 上限")
    caps = depth_capabilities(data_root)
    if not caps["ready"]:
        raise OpenWorldUnavailable("深度模型未安装，请先下载 29MB 的 Depth Anything 3 Small 模型")

    try:
        import numpy as np
        from PIL import Image, ImageOps
    except Exception as exc:  # noqa: BLE001
        raise OpenWorldUnavailable("缺少 numpy/Pillow，无法运行深度模型") from exc

    try:
        with Image.open(path) as src:
            im = ImageOps.exif_transpose(src).convert("RGB")
            # Keep a display copy bounded by max_side, then the model's fixed 322.
            im.thumbnail((max(256, min(2048, int(max_side))),
                          max(256, min(2048, int(max_side)))), Image.Resampling.LANCZOS)
            preview = im.copy()
            model_im = im.resize((DEPTH_INPUT_SIZE, DEPTH_INPUT_SIZE), Image.Resampling.BILINEAR)
    except Exception as exc:  # noqa: BLE001
        raise OpenWorldParamError(f"图片无法解码：{exc}") from exc

    arr = np.asarray(model_im, dtype=np.float32) / 255.0
    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    arr = (arr - mean) / std
    # DA3 expects [batch, views, 3, H, W].
    arr = arr.transpose(2, 0, 1)[None, None].astype(np.float32)

    started = time.monotonic()
    try:
        import onnxruntime as ort

        session = ort.InferenceSession(str(depth_model_path(data_root)),
                                       providers=["CPUExecutionProvider"])
        input_name = session.get_inputs()[0].name
        outputs = session.run(None, {input_name: arr})
        depth = outputs[0]
        confidence = outputs[1] if len(outputs) > 1 else None
    except Exception as exc:  # noqa: BLE001
        raise OpenWorldUnavailable(f"深度推理失败：{exc}") from exc
    elapsed_ms = int((time.monotonic() - started) * 1000)

    depth = np.asarray(depth, dtype=np.float32).squeeze()
    if depth.ndim != 2:
        raise OpenWorldUnavailable("深度模型输出形状异常")
    conf_mean = None
    if confidence is not None:
        confidence = np.asarray(confidence, dtype=np.float32).squeeze()
        if confidence.size:
            conf_mean = round(float(confidence.mean()), 4)
    lo = float(np.percentile(depth, 2))
    hi = float(np.percentile(depth, 98))
    if not math.isfinite(lo) or not math.isfinite(hi) or hi - lo < 1e-6:
        lo, hi = float(depth.min()), float(depth.max())
    span = max(1e-6, hi - lo)
    norm = np.clip((depth - lo) / span, 0.0, 1.0)
    depth_u8 = (norm * 255.0).astype(np.uint8)

    out_dir = Path(data_root) / "openworld" / "depth" / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    token = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    src_path = out_dir / f"{token}-source.jpg"
    depth_path = out_dir / f"{token}-depth.png"
    preview.save(src_path, "JPEG", quality=88, optimize=True)
    Image.fromarray(depth_u8, mode="L").save(depth_path, "PNG")

    src_buf = io.BytesIO()
    preview.save(src_buf, "JPEG", quality=85, optimize=True)
    depth_buf = io.BytesIO()
    Image.fromarray(depth_u8, mode="L").save(depth_buf, "PNG", optimize=True)
    return {
        "id": token,
        "source_path": str(src_path),
        "depth_path": str(depth_path),
        "source_data_url": "data:image/jpeg;base64," + base64.b64encode(src_buf.getvalue()).decode("ascii"),
        "depth_data_url": "data:image/png;base64," + base64.b64encode(depth_buf.getvalue()).decode("ascii"),
        "width": preview.width,
        "height": preview.height,
        "elapsed_ms": elapsed_ms,
        "model": DEPTH_REPO,
        "near": round(lo, 4),
        "far": round(hi, 4),
        "confidence_mean": conf_mean,
        "note": "DA3 深度图用于 2.5D 点云视差；边缘遮挡与背面没有补全。",
    }


# ---------------------------------------------------------------------------
# Multi-view reconstruction → binary PLY
# ---------------------------------------------------------------------------

SCENE_MAX_VIEWS = 6
SCENE_MAX_POINTS = 300_000
SCENE_DEFAULT_POINTS = 180_000


def _unproject_view(
    depth: Any,
    confidence: Any,
    intrinsic: Any,
    extrinsic: Any,
    rgb: Any,
    *,
    confidence_percentile: float = 15.0,
    pixel_stride: int = 1,
) -> tuple[Any, Any]:
    """Unproject one DA3 view into a Y-up world-space point cloud.

    DA3 returns camera-to-world extrinsics (3×4) and pixel-space intrinsics at
    the 322×322 model resolution.  The camera convention is x-right / y-down /
    z-forward, so the world cloud is flipped on Y before it reaches the viewer
    or the PLY file.
    """
    import numpy as np

    depth = np.asarray(depth, dtype=np.float32)
    confidence = np.asarray(confidence, dtype=np.float32)
    intrinsic = np.asarray(intrinsic, dtype=np.float32)
    extrinsic = np.asarray(extrinsic, dtype=np.float32)
    rgb = np.asarray(rgb, dtype=np.uint8)
    if depth.ndim != 2 or depth.shape[0] < 2 or depth.shape[1] < 2:
        raise OpenWorldUnavailable("深度输出尺寸异常")
    h, w = depth.shape
    if rgb.shape[:2] != (h, w):
        raise OpenWorldParamError("颜色图与深度图尺寸不一致")

    fx, fy = float(intrinsic[0, 0]), float(intrinsic[1, 1])
    cx, cy = float(intrinsic[0, 2]), float(intrinsic[1, 2])
    if not (math.isfinite(fx) and math.isfinite(fy)) or fx <= 1e-6 or fy <= 1e-6:
        raise OpenWorldUnavailable("相机内参无效，无法反投影")

    valid = np.isfinite(depth) & (depth > 1e-6) & np.isfinite(confidence)
    if not bool(valid.any()):
        raise OpenWorldUnavailable("深度图没有有效像素")
    # Drop the least confident tail; DA3 confidence is higher-is-better.
    cutoff = float(np.percentile(confidence[valid], max(0.0, min(80.0, confidence_percentile))))
    valid &= confidence >= cutoff

    # Clip absurd far points (sky / sky-like holes) without deleting the view.
    span_lo = float(np.percentile(depth[valid], 1.0))
    span_hi = float(np.percentile(depth[valid], 99.5))
    if math.isfinite(span_lo) and math.isfinite(span_hi) and span_hi > span_lo:
        valid &= (depth >= span_lo) & (depth <= span_hi)

    step = max(1, int(pixel_stride))
    if step > 1:
        grid = np.zeros_like(valid)
        grid[::step, ::step] = True
        valid &= grid
    ys, xs = np.nonzero(valid)
    if xs.size == 0:
        raise OpenWorldUnavailable("深度图没有可用的三维点")

    z = depth[ys, xs].astype(np.float32)
    x_cam = (xs.astype(np.float32) - cx) / fx * z
    y_cam = (ys.astype(np.float32) - cy) / fy * z
    cam = np.stack([x_cam, y_cam, z], axis=1)

    rot = extrinsic[:3, :3].astype(np.float32)
    trans = extrinsic[:3, 3].astype(np.float32)
    world = cam @ rot.T + trans
    # DA3 camera Y points down; PLY/WebGL viewers expect Y up.
    world[:, 1] *= -1.0
    colors = rgb[ys, xs]
    return world.astype(np.float32), colors.astype(np.uint8)


def _write_binary_ply(
    path: Path,
    points: Any,
    colors: Any,
    *,
    views: int,
    note: str = "",
) -> dict[str, Any]:
    """Write an interoperable little-endian binary PLY (XYZ + RGB)."""
    import numpy as np

    points = np.asarray(points, dtype=np.float32)
    colors = np.asarray(colors, dtype=np.uint8)
    if points.ndim != 2 or points.shape[1] != 3 or points.shape[0] == 0:
        raise OpenWorldParamError("点云为空")
    if colors.shape != points.shape:
        raise OpenWorldParamError("点云颜色数量不一致")
    n = int(points.shape[0])
    header = (
        "ply\n"
        "format binary_little_endian 1.0\n"
        "comment Kevrai Omni Open World Lab\n"
        f"comment views {int(views)}\n"
        "comment scale arbitrary-depth-units\n"
        f"comment note {note.replace(chr(10), ' ')[:180]}\n"
        f"element vertex {n}\n"
        "property float x\nproperty float y\nproperty float z\n"
        "property uchar red\nproperty uchar green\nproperty uchar blue\n"
        "end_header\n"
    ).encode("ascii")
    row = np.empty(n, dtype=[
        ("x", "<f4"), ("y", "<f4"), ("z", "<f4"),
        ("red", "u1"), ("green", "u1"), ("blue", "u1"),
    ])
    row["x"], row["y"], row["z"] = points[:, 0], points[:, 1], points[:, 2]
    row["red"], row["green"], row["blue"] = colors[:, 0], colors[:, 1], colors[:, 2]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(header)
        fh.write(row.tobytes())
    return {"path": str(path), "bytes": path.stat().st_size, "points": n}


def reconstruct_scene(
    image_paths: list[str],
    data_root: Path | str,
    *,
    max_points: int = SCENE_DEFAULT_POINTS,
    max_side: int = 640,
) -> dict[str, Any]:
    """Fuse 1–6 photos with DA3 poses into a downloadable binary PLY."""
    paths: list[Path] = []
    seen: set[str] = set()
    for raw in image_paths or []:
        path = Path(str(raw)).expanduser()
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        paths.append(path)
    if not paths:
        raise OpenWorldParamError("请至少选择一张照片")
    if len(paths) > SCENE_MAX_VIEWS:
        raise OpenWorldParamError(f"一次最多融合 {SCENE_MAX_VIEWS} 张照片")
    for path in paths:
        if not path.is_file():
            raise OpenWorldParamError(f"图片不存在：{path}")
        if path.stat().st_size > MAX_IMAGE_BYTES:
            raise OpenWorldParamError(f"图片超过 12MB 上限：{path.name}")

    caps = depth_capabilities(data_root)
    if not caps["ready"]:
        raise OpenWorldUnavailable("深度模型未安装，请先下载 29MB 的 Depth Anything 3 Small 模型")

    try:
        import numpy as np
        from PIL import Image, ImageOps
    except Exception as exc:  # noqa: BLE001
        raise OpenWorldUnavailable("缺少 numpy/Pillow，无法运行深度模型") from exc

    previews: list[Any] = []
    models: list[Any] = []
    for path in paths:
        try:
            with Image.open(path) as src:
                im = ImageOps.exif_transpose(src).convert("RGB")
                im.thumbnail((max(256, min(2048, int(max_side))),
                              max(256, min(2048, int(max_side)))), Image.Resampling.LANCZOS)
                previews.append(im.copy())
                models.append(im.resize((DEPTH_INPUT_SIZE, DEPTH_INPUT_SIZE),
                                        Image.Resampling.BILINEAR))
        except Exception as exc:  # noqa: BLE001
            raise OpenWorldParamError(f"图片无法解码：{path.name}") from exc

    mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
    std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
    batch = []
    for im in models:
        arr = np.asarray(im, dtype=np.float32) / 255.0
        arr = (arr - mean) / std
        batch.append(arr.transpose(2, 0, 1))
    # DA3 expects [batch, views, 3, H, W] and shares one coordinate frame.
    tensor = np.stack(batch, axis=0)[None].astype(np.float32)

    started = time.monotonic()
    try:
        import onnxruntime as ort

        session = ort.InferenceSession(str(depth_model_path(data_root)),
                                       providers=["CPUExecutionProvider"])
        outputs = session.run(None, {session.get_inputs()[0].name: tensor})
    except Exception as exc:  # noqa: BLE001
        raise OpenWorldUnavailable(f"多视图深度推理失败：{exc}") from exc
    elapsed_ms = int((time.monotonic() - started) * 1000)
    if len(outputs) < 3:
        raise OpenWorldUnavailable("DA3 输出缺少深度或相机位姿")

    depth_all = np.asarray(outputs[0], dtype=np.float32)[0]
    conf_all = np.asarray(outputs[1], dtype=np.float32)[0] if len(outputs) > 1 else None
    ext_all = np.asarray(outputs[2], dtype=np.float32)[0]
    int_all = np.asarray(outputs[3], dtype=np.float32)[0] if len(outputs) > 3 else None
    if depth_all.shape[0] != len(paths):
        raise OpenWorldUnavailable("DA3 返回的视图数量不一致")
    if ext_all.shape != (len(paths), 3, 4):
        raise OpenWorldUnavailable("DA3 返回的相机位姿形状异常")
    if int_all is None or int_all.shape != (len(paths), 3, 3):
        raise OpenWorldUnavailable("DA3 返回的相机内参形状异常")

    # Allocate the point budget across views, then trim any remainder.
    per_view_budget = max(1000, int(max_points) // len(paths))
    chunks: list[Any] = []
    chunk_colors: list[Any] = []
    view_rows: list[dict[str, Any]] = []
    pose_spread = 0.0
    centers: list[list[float]] = []
    for i, path in enumerate(paths):
        depth = depth_all[i]
        conf = conf_all[i] if conf_all is not None else np.ones_like(depth)
        step = max(1, int(round(math.sqrt(float(depth.size) / per_view_budget))))
        world, colors = _unproject_view(
            depth, conf, int_all[i], ext_all[i], np.asarray(models[i], dtype=np.uint8),
            pixel_stride=step,
        )
        # If the stride was too conservative, evenly trim; if too aggressive,
        # keep what we have rather than duplicating points.
        if world.shape[0] > per_view_budget:
            take = np.linspace(0, world.shape[0] - 1, per_view_budget).astype(np.int64)
            world, colors = world[take], colors[take]
        chunks.append(world)
        chunk_colors.append(colors)
        center = ext_all[i][:3, 3].astype(np.float32).copy()
        center[1] *= -1.0
        centers.append([round(float(v), 5) for v in center])
        view_rows.append({
            "index": i,
            "name": path.name,
            "width": int(previews[i].width),
            "height": int(previews[i].height),
            "confidence_mean": round(float(np.mean(conf)), 4),
            "camera_center": centers[-1],
        })

    points = np.concatenate(chunks, axis=0)
    colors = np.concatenate(chunk_colors, axis=0)
    if points.shape[0] > int(max_points):
        take = np.linspace(0, points.shape[0] - 1, int(max_points)).astype(np.int64)
        points, colors = points[take], colors[take]
    if points.shape[0] < 100:
        raise OpenWorldUnavailable("有效三维点太少，请换一张纹理更丰富的照片")

    if len(centers) > 1:
        c = np.asarray(centers, dtype=np.float32)
        pose_spread = float(np.max(np.linalg.norm(c[:, None, :] - c[None, :, :], axis=2)))
    lo = points.min(axis=0)
    hi = points.max(axis=0)
    span = hi - lo
    token = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
    out_path = Path(data_root) / "openworld" / "scenes" / f"{token}.ply"
    written = _write_binary_ply(
        out_path, points, colors, views=len(paths),
        note="DA3 multi-view; arbitrary scale; no hidden-surface completion",
    )

    src_buf = io.BytesIO()
    previews[0].save(src_buf, "JPEG", quality=85, optimize=True)
    warning = ""
    if len(paths) > 1 and pose_spread < 1e-4:
        warning = "相机位姿几乎没有差异，融合结果可能重叠；请换用有平移的连续照片。"
    return {
        "id": token,
        "views": view_rows,
        "view_count": len(paths),
        "points": int(points.shape[0]),
        "elapsed_ms": elapsed_ms,
        "path": written["path"],
        "size_bytes": written["bytes"],
        "ply_url": f"/api/openworld/scene/{token}.ply",
        "bbox": {
            "min": [round(float(v), 4) for v in lo],
            "max": [round(float(v), 4) for v in hi],
            "span": [round(float(v), 4) for v in span],
        },
        "pose_spread": round(pose_spread, 5),
        "warning": warning,
        "source_data_url": "data:image/jpeg;base64," + base64.b64encode(src_buf.getvalue()).decode("ascii"),
        "model": DEPTH_REPO,
        "note": "多视图由 DA3 估计相机位姿后融合；尺度为任意深度单位，未补全遮挡与背面。",
    }


def scene_ply_path(data_root: Path | str, scene_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", scene_id or ""):
        raise OpenWorldParamError("场景 ID 非法")
    root = (Path(data_root) / "openworld" / "scenes").resolve()
    target = (root / f"{scene_id}.ply").resolve()
    if not str(target).startswith(str(root)) or not target.is_file():
        raise OpenWorldNotFound("场景文件不存在")
    return target


# ---------------------------------------------------------------------------
# World-model radar
# ---------------------------------------------------------------------------

WORLD_MODELS: list[dict[str, Any]] = [
    {
        "id": "hy-world-2",
        "name": "HY-World 2.0",
        "vendor": "Tencent Hunyuan",
        "repo": "https://github.com/Tencent-Hunyuan/HY-World-2.0",
        "license": "Tencent HY-World 2.0 Community License",
        "commercial": "conditional",
        "vram": "24–40GB+",
        "input": "文字 / 单图 / 多视图 / 视频",
        "output": "3DGS / 网格 / 点云 / 法线 / 相机",
        "note": "输出可编辑、可持久的 3D 资产，不是 60 秒视频；权重与显存门槛高。",
    },
    {
        "id": "hy-worldplay",
        "name": "HY-WorldPlay 1.5",
        "vendor": "Tencent Hunyuan",
        "repo": "https://github.com/Tencent-Hunyuan/HY-WorldPlay",
        "license": "Tencent HY-WorldPlay Community License",
        "commercial": "conditional",
        "vram": "28GB（sp=8）起，最高 72GB",
        "input": "单图 / 文字 + 键鼠相机动作",
        "output": "实时交互视频（720p / 24fps）",
        "note": "长时几何一致性与上下文记忆；商用前读许可，5B 轻量版画质有折损。",
    },
    {
        "id": "matrix-game",
        "name": "Matrix-Game 4.0",
        "vendor": "Skywork AI",
        "repo": "https://github.com/SkyworkAI/Matrix-Game",
        "license": "Apache-2.0",
        "commercial": "true",
        "vram": "RTX 5070 Ti / 5080 / 5090 级",
        "input": "低模游戏画面 + 键鼠输入 + 文字",
        "output": "864×480 流式神经渲染（58–67fps）",
        "note": "引擎负责物理与玩法，模型只做渲染；比纯视频世界模型更适合可玩游戏。",
    },
    {
        "id": "da3",
        "name": "Depth Anything 3 Small",
        "vendor": "ByteDance Seed",
        "repo": "https://github.com/ByteDance-Seed/Depth-Anything-3",
        "license": "Apache-2.0（Small / Base）",
        "commercial": "true",
        "vram": "CPU 可跑；本机 29MB 8-bit ONNX",
        "input": "单图 / 多视图 / 视频帧",
        "output": "深度 / 置信度 / 相机内外参 / 点云",
        "note": "本页“单图世界”的内置引擎；Giant/Nested 权重是 CC BY-NC，不要混用。",
    },
    {
        "id": "vggt",
        "name": "VGGT",
        "vendor": "Meta AI / Oxford VGG",
        "repo": "https://github.com/facebookresearch/vggt",
        "license": "代码可商用；原权重 CC BY-NC，商用需 VGGT-1B-Commercial",
        "commercial": "conditional",
        "vram": "8GB 级",
        "input": "1–数百张照片 / 视频帧",
        "output": "相机位姿 / 深度 / 点云 / 3D tracks",
        "note": "街景序列重建的重要基线；权重许可要单独核对。",
    },
]


def world_model_status(data_root: Path | str) -> list[dict[str, Any]]:
    root = Path(data_root) / "openworld" / "world"
    out: list[dict[str, Any]] = []
    for item in WORLD_MODELS:
        local = root / item["id"]
        installed = local.is_dir() and any(local.iterdir()) if local.is_dir() else False
        row = dict(item)
        row.update({
            "installed": bool(installed),
            "local_path": str(local),
            "install_hint": f"git clone {item['repo']} {local}",
        })
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# WAV assembly
# ---------------------------------------------------------------------------


def _read_wav(path: Path) -> tuple[int, int, int, bytes]:
    with wave.open(str(path), "rb") as wf:
        return wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.readframes(wf.getnframes())


def _resample_pcm16(data: bytes, channels: int, src_rate: int, dst_rate: int) -> bytes:
    if src_rate == dst_rate:
        return data
    samples = array("h")
    samples.frombytes(data)
    if not samples:
        return b""
    frames = len(samples) // channels
    target_frames = max(1, int(round(frames * dst_rate / float(src_rate))))
    out = array("h")
    for ch in range(channels):
        channel = samples[ch::channels]
        for i in range(target_frames):
            pos = i * (frames - 1) / max(1, target_frames - 1)
            left = int(pos)
            right = min(frames - 1, left + 1)
            frac = pos - left
            value = int(channel[left] * (1.0 - frac) + channel[right] * frac)
            out.append(max(-32768, min(32767, value)))
    # Re-interleave channels.
    if channels == 1:
        return out.tobytes()
    interleaved = array("h")
    per = len(out) // channels
    for i in range(per):
        for ch in range(channels):
            interleaved.append(out[ch * per + i])
    return interleaved.tobytes()


def concat_wavs(paths: list[Path], out_path: Path, *, gap_ms: int = 300) -> dict[str, Any]:
    """Concatenate mono/stereo 16-bit WAVs, inserting a short pause."""
    if not paths:
        raise OpenWorldParamError("没有可拼接的音频")
    gap_ms = max(0, min(3000, int(gap_ms)))
    first = _read_wav(paths[0])
    channels, sampwidth, rate = first[0], first[1], first[2]
    if sampwidth != 2:
        raise OpenWorldParamError("只支持 16-bit PCM WAV")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    gap_frames = int(rate * gap_ms / 1000.0)
    silence = b"\x00" * (gap_frames * channels * sampwidth)
    total_frames = 0
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(rate)
        for i, path in enumerate(paths):
            ch, sw, sr, data = _read_wav(path)
            if sw != sampwidth:
                raise OpenWorldParamError("音频位深不一致")
            if ch != channels:
                raise OpenWorldParamError("音频声道数不一致")
            if sr != rate:
                data = _resample_pcm16(data, channels, sr, rate)
            wf.writeframes(data)
            total_frames += len(data) // (channels * sampwidth)
            if i < len(paths) - 1 and silence:
                wf.writeframes(silence)
                total_frames += gap_frames
    return {
        "path": str(out_path),
        "duration_s": round(total_frames / float(rate), 3),
        "sample_rate": rate,
        "channels": channels,
        "size_bytes": out_path.stat().st_size,
    }


_SCRIPT_LINE = re.compile(r"^\s*([^:：]{1,20})\s*[:：]\s*(.+?)\s*$")


def parse_script_text(text: str, *, max_segments: int = 60) -> list[dict[str, str]]:
    """Parse ``A: ...`` / ``旁白：...`` lines; bare lines alternate A/B."""
    segments: list[dict[str, str]] = []
    fallback = 0
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _SCRIPT_LINE.match(line)
        if m:
            speaker, body = m.group(1).strip(), m.group(2).strip()
        else:
            speaker = "A" if fallback % 2 == 0 else "B"
            body = line
            fallback += 1
        if not body:
            continue
        segments.append({"speaker": speaker[:20], "text": body[:4000]})
        if len(segments) >= max_segments:
            break
    if not segments:
        raise OpenWorldParamError("脚本为空：请用「A: 内容」或「旁白：内容」格式")
    return segments


def parse_podcast_script(text: str) -> list[dict[str, str]]:
    """Public alias used by the API layer and tests."""
    return parse_script_text(text)
