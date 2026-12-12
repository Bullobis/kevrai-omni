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
        "command": "python -m hyworld2.worldrecon.pipeline --input_path <images> --output_path <dir>",
        "note": "文本/单图/多视图/视频 → 可漫游 3DGS 或 Mesh；官方推荐 40GB 级显存。",
    },
    {
        "id": "character",
        "name": "Hunyuan3D",
        "role": "character",
        "repo": "https://github.com/Tencent-Hunyuan/Hunyuan3D-2.1",
        "dir": "hunyuan3d",
        "min_vram_gb": 6,
        "command": "python main.py --input_image <image> --output_dir <dir>",
        "note": "人物单独生成 Mesh；不要塞进 HY-World 的场景管线。",
    },
    {
        "id": "unirig",
        "name": "UniRig",
        "role": "rig",
        "repo": "https://github.com/VAST-AI-Research/UniRig",
        "dir": "unirig",
        "min_vram_gb": 8,
        "command": "bash launch/inference/generate_skeleton.sh --input <mesh.glb> --output <skeleton.fbx> && bash launch/inference/generate_skin.sh --input <skeleton.fbx> --output <skin.fbx> && bash launch/inference/merge.sh --source <skin.fbx> --target <mesh.glb> --output <rigged.glb>",
        "note": "MIT；预测骨架与蒙皮权重，之后 merge 成带骨骼的 GLB。",
    },
    {
        "id": "hy_motion",
        "name": "HY-Motion 1.0",
        "role": "motion",
        "repo": "https://github.com/Tencent-Hunyuan/HY-Motion-1.0",
        "dir": "hy-motion",
        "min_vram_gb": 26,
        "command": "python3 local_infer.py --model_path ckpts/tencent/HY-Motion-1.0 --input_text_dir <prompts> --output_dir <dir> --num_seeds 1",
        "note": "文本 → SMPL-H 骨骼动作（可导出 FBX）。官方 ModelScope README：标准版最低 26GB 显存，Lite 版 24GB；--num_seeds=1 + 短 prompt 可省显存。",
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
        "character": ["ckpts", "model.safetensors", "checkpoints", "weights"],
        "unirig": ["checkpoints", "pretrained", "model.safetensors"],
        "hy_motion": ["ckpts", "checkpoints", "model.safetensors", "weights"],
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


# ---------------------------------------------------------------------------
# v4.19.0 增量：真实调用适配层。
# 原则（要求.txt）：按钮只调用真实存在的本地服务；未 ready 绝不执行；
# 失败必须回传 stderr 摘要，不吞错。命令与官方 README 逐条核对（2026-11）。
# ---------------------------------------------------------------------------

_TAIL = 2000


def _reject(stage_id: str, reason: str, **extra: Any) -> dict[str, Any]:
    return {
        "ok": False, "stage_id": stage_id, "reason": reason,
        "command": None, "returncode": None,
        "stdout_tail": "", "stderr_tail": "", "outputs": [],
        "output_dir": "", "elapsed_s": 0.0, **extra,
    }


def _stage_commands(stage: dict[str, Any], stage_dir: Path, input_path: str,
                    prompt: str, out_dir: Path) -> list[list[str]]:
    """Build the real argv list(s) for a stage, per official README."""
    sid = stage["id"]
    if sid == "hy_world":
        return [["python", "-m", "hyworld2.worldrecon.pipeline",
                 "--input_path", input_path, "--output_path", str(out_dir)]]
    if sid == "character":
        return [["python", "main.py", "--input_image", input_path,
                 "--output_dir", str(out_dir)]]
    if sid == "unirig":
        skel = out_dir / "skeleton.fbx"
        skin = out_dir / "skin.fbx"
        rigged = out_dir / "rigged.glb"
        return [
            ["bash", "launch/inference/generate_skeleton.sh",
             "--input", input_path, "--output", str(skel)],
            ["bash", "launch/inference/generate_skin.sh",
             "--input", str(skel), "--output", str(skin)],
            ["bash", "launch/inference/merge.sh",
             "--source", str(skin), "--target", input_path, "--output", str(rigged)],
        ]
    if sid == "hy_motion":
        prompts = out_dir / "prompts"
        prompts.mkdir(parents=True, exist_ok=True)
        # 官方 txt 任务格式：prompt[#时长帧][#id]；5 秒 @30fps = 150 帧
        (prompts / "prompt.txt").write_text(f"{prompt.strip()}#150#001\n", encoding="utf-8")
        return [["python3", "local_infer.py",
                 "--model_path", "ckpts/tencent/HY-Motion-1.0",
                 "--input_text_dir", str(prompts), "--output_dir", str(out_dir),
                 "--num_seeds", "1", "--disable_duration_est", "--disable_rewrite"]]
    return []


def run_stage(
    stage_id: str,
    data_root: Path | str,
    *,
    input_path: str = "",
    prompt: str = "",
    output_dir: str = "",
    timeout_s: int = 1800,
    runner: Any = None,
) -> dict[str, Any]:
    """Run one pipeline stage locally. Never executes unless truly ready.

    ``runner`` is injectable for tests; defaults to ``subprocess.run``.
    Returns a flat dict the UI can render directly (ok/reason/command/
    returncode/stdout_tail/stderr_tail/outputs/elapsed_s).
    """
    import shlex
    import time as _time

    stage = next((s for s in STAGES if s["id"] == stage_id), None)
    if stage is None:
        return _reject(stage_id, "unknown_stage")

    root = _data_root(data_root)
    gpu = detect_gpu()
    st = stage_status(stage, root, gpu)
    if not st["installed"]:
        return _reject(stage_id, "not_installed", install_hint=st["install_hint"])
    if not st["weights"]:
        return _reject(stage_id, "no_weights")
    if not gpu.get("available"):
        return _reject(stage_id, "no_gpu")
    if not st["gpu_ok"]:
        return _reject(stage_id, "insufficient_vram",
                       need_gb=stage["min_vram_gb"],
                       have_mb=int(gpu.get("memory_mb") or 0))

    sid = stage["id"]
    if sid in ("hy_world", "character", "unirig") and (
        not input_path or not Path(input_path).is_file()
    ):
        return _reject(sid, "invalid_input", detail="input_path must be an existing file")
    if sid == "hy_motion" and not prompt.strip():
        return _reject(sid, "invalid_input", detail="prompt must not be empty")

    stage_dir = root / stage["dir"]
    out_dir = Path(output_dir) if output_dir else (
        root / "runs" / sid / _time.strftime("%Y%m%d-%H%M%S"))
    out_dir.mkdir(parents=True, exist_ok=True)

    cmds = _stage_commands(stage, stage_dir, input_path, prompt, out_dir)
    if not cmds:
        return _reject(sid, "unknown_stage")
    run = runner if runner is not None else subprocess.run

    t0 = _time.monotonic()
    last_cmd: list[str] = cmds[0]
    stdout_acc: list[str] = []
    stderr_acc: list[str] = []
    rc: int | None = None
    for cmd in cmds:
        last_cmd = cmd
        try:
            proc = run(  # noqa: S603 — argv built from fixed constants + validated paths
                cmd, cwd=str(stage_dir), capture_output=True, text=True,
                timeout=timeout_s, check=False,
            )
        except subprocess.TimeoutExpired:
            return {**_reject(sid, "timeout"), "command": shlex.join(cmd),
                    "output_dir": str(out_dir),
                    "elapsed_s": round(_time.monotonic() - t0, 2),
                    "stderr_tail": "\n".join(stderr_acc)[-_TAIL:]}
        except OSError as exc:
            return {**_reject(sid, "spawn_error"), "command": shlex.join(cmd),
                    "output_dir": str(out_dir),
                    "elapsed_s": round(_time.monotonic() - t0, 2),
                    "stderr_tail": str(exc)[-_TAIL:]}
        rc = proc.returncode
        stdout_acc.append(proc.stdout or "")
        stderr_acc.append(proc.stderr or "")
        if rc != 0:
            return {
                "ok": False, "stage_id": sid, "reason": "exit_nonzero",
                "command": shlex.join(cmd), "returncode": rc,
                "stdout_tail": "\n".join(stdout_acc)[-_TAIL:],
                "stderr_tail": "\n".join(stderr_acc)[-_TAIL:],
                "outputs": [], "output_dir": str(out_dir),
                "elapsed_s": round(_time.monotonic() - t0, 2),
            }

    outputs = sorted(str(p) for p in out_dir.rglob("*") if p.is_file())[:50]
    return {
        "ok": True, "stage_id": sid, "reason": "",
        "command": shlex.join(last_cmd), "returncode": rc,
        "stdout_tail": "\n".join(stdout_acc)[-_TAIL:],
        "stderr_tail": "\n".join(stderr_acc)[-_TAIL:],
        "outputs": outputs, "output_dir": str(out_dir),
        "elapsed_s": round(_time.monotonic() - t0, 2),
    }
