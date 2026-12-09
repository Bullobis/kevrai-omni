"""Real-world detection for the optional 3D world / character pipeline.

This module never downloads weights, never starts a model, and never claims a
stage is ready because a directory merely exists.  It answers one question:
"what can this machine actually run right now?"

Stages
------
* ``hy_world``    — HY-World 2.0 world generation / reconstruction
* ``character``   — Hunyuan3D image/text to a character mesh
* ``unirig``      — UniRig skeleton + skinning (MIT, ~8 GB VRAM)
* ``hy_motion``   — HY-Motion 1.0 text-to-motion (~7 GB VRAM + text encoder)

Each stage reports ``installed`` (repo directory with files), ``weights``
(a known weight file/dir exists when we can identify one), ``gpu`` (an NVIDIA
GPU was detected) and a ``command`` template the caller may show to the user.
The UI must treat ``ready`` as the only green light; everything else is
"not installed / not verifiable", not "pretend it worked".
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

# Data root is intentionally the same one used by openworld_runtime.
_WORLD = Path("openworld") / "world"

STAGES: list[dict[str, Any]] = [
    {
        "id": "hy_world",
        "name": "HY-World 2.0",
        "role": "world",
        "repo": "https://github.com/Tencent-Hunyuan/HY-World-2.0",
        "dir": "hy-world-2",
        "min_vram_gb": 40,
        "command": "python -m hyworld2.worldrecon.pipeline --input_path <images>",
        "note": "文本/单图/多视图/视频 → 可漫游 3DGS 或 Mesh；官方推荐 40GB 级显存。",
    },
    {
        "id": "character",
        "name": "Hunyuan3D",
        "role": "character",
        "repo": "https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1",
        "dir": "hunyuan3d",
        "min_vram_gb": 6,
        "command": "python -m hy3dgen.shapegen --input <image> --output <mesh.glb>",
        "note": "人物单独生成 Mesh；不要塞进 HY-World 的场景管线。",
    },
    {
        "id": "unirig",
        "name": "UniRig",
        "role": "rig",
        "repo": "https://github.com/VAST-AI-Research/UniRig",
        "dir": "unirig",
        "min_vram_gb": 8,
        "command": "bash launch/inference/generate_skeleton.sh --input <mesh.glb> --output <skeleton.fbx>",
        "note": "MIT；预测骨架与蒙皮权重，之后 merge 成带骨骼的 GLB。",
    },
    {
        "id": "hy_motion",
        "name": "HY-Motion 1.0",
        "role": "motion",
        "repo": "https://github.com/Tencent-Hunyuan/HY-Motion-1.0",
        "dir": "hy-motion",
        "min_vram_gb": 7,
        "command": "python -m hymotion.generate --prompt '<walk>' --output <motion.fbx>",
        "note": "文本 → 人体骨骼动作；标准模型约 7GB 显存加文本编码器。",
    },
]


def _data_root(data_root: Path | str) -> Path:
    return Path(data_root) / _WORLD


def detect_gpu() -> dict[str, Any]:
    """Return the first NVIDIA GPU, or available=False. Never raises."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {"available": False, "name": "", "memory_mb": 0}
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, executable from shutil.which
            [exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return {"available": False, "name": "", "memory_mb": 0}
    line = (proc.stdout or "").strip().splitlines()
    if proc.returncode != 0 or not line:
        return {"available": False, "name": "", "memory_mb": 0}
    parts = [p.strip() for p in line[0].split(",")]
    try:
        memory = int(float(parts[1]))
    except (IndexError, ValueError):
        memory = 0
    return {"available": True, "name": parts[0] if parts else "", "memory_mb": memory}


def _dir_has_files(path: Path) -> bool:
    try:
        return path.is_dir() and any(path.iterdir())
    except OSError:
        return False


def _weights_present(stage_id: str, path: Path) -> bool:
    """Only report weights when a concrete, known artefact exists.

    We deliberately do not scan the whole tree for '*.safetensors': that would
    mark a half-cloned repo as ready.  Unknown layouts stay False.
    """
    candidates = {
        "hy_world": ["model.safetensors", "hyworld2", "checkpoints"],
        "character": ["model.safetensors", "checkpoints", "weights"],
        "unirig": ["checkpoints", "pretrained", "model.safetensors"],
        "hy_motion": ["checkpoints", "model.safetensors", "weights"],
    }.get(stage_id, [])
    return any((path / c).exists() for c in candidates)


def stage_status(stage: dict[str, Any], root: Path, gpu: dict[str, Any]) -> dict[str, Any]:
    path = root / stage["dir"]
    installed = _dir_has_files(path)
    weights = _weights_present(stage["id"], path) if installed else False
    gpu_ok = bool(gpu.get("available")) and int(gpu.get("memory_mb") or 0) >= stage["min_vram_gb"] * 1024
    # ready 需要三件事同时成立：代码、权重、足够显存。缺一不可。
    ready = bool(installed and weights and gpu_ok)
    return {
        **stage,
        "installed": installed,
        "weights": bool(weights),
        "gpu": gpu,
        "gpu_ok": gpu_ok,
        "ready": ready,
        "local_path": str(path),
        "install_hint": f"git clone {stage['repo']} {path}",
    }


def pipeline_status(data_root: Path | str) -> dict[str, Any]:
    root = _data_root(data_root)
    gpu = detect_gpu()
    stages = [stage_status(s, root, gpu) for s in STAGES]
    return {
        "gpu": gpu,
        "root": str(root),
        "stages": stages,
        "ready": all(s["ready"] for s in stages),
        "ready_count": sum(1 for s in stages if s["ready"]),
        "total": len(stages),
    }
