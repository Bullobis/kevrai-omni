"""3D asset generation runtime (image-to-3D / text-to-3D).

This module closes the single largest runtime gap in Kevrai Omni: the model
catalog ships ~24 3D models (TripoSR, Hunyuan3D-2, TRELLIS, PartCrafter,
Direct3D-S2, …) but before this module there was **no ``/api/3d`` route and no
runtime at all** — those models could only be downloaded, never invoked.

Design follows the proven :mod:`app.ltx_runtime` shape so that the frontend
and the test suite see a familiar contract:

* Heavy deps (``torch`` / ``diffusers`` / ``trimesh`` / ``PIL``) are imported
  **lazily**. The module imports cleanly on a machine with no GPU stack, so
  catalog browsing, tests and the health check never need torch.
* All user parameters are validated up-front with explicit bounds; invalid
  input raises :class:`ThreeDParamError` before any heavy work starts.
* A single-flight task queue with progress callbacks, cancellation and status
  snapshots (same ``TaskState`` vocabulary as the LTX runtime).
* Output is written to ``<data_root>/outputs/3d/`` and exported as GLB by
  default (OBJ/PLY also supported).

Honest note on the adapter layer
--------------------------------
Unlike video (which goes through one ``diffusers`` pipeline family), 3D
models ship wildly different call signatures: TripoSR returns raw
vertices/faces from marching cubes, Hunyuan3D-2 returns a textured mesh,
TRELLIS emits structured latents that need an explicit decode step.
The loader below therefore tries a list of known pipeline class names *and*
a list of known call shapes, and raises a clear :class:`ThreeDEngineMissing`
when nothing matches. It never silently guesses; it reports what it tried.
"""
from __future__ import annotations

import contextlib
import logging
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ThreeDError(Exception):
    """Base error for the 3D runtime."""


class ThreeDParamError(ThreeDError):
    """Invalid generation parameters."""


class ThreeDEngineMissing(ThreeDError):
    """torch / diffusers / trimesh (or the 3D pipeline class) is not installed."""


class ThreeDBusyError(ThreeDError):
    """Another 3D generation task is already running."""


def _bootstrap_engine_paths() -> None:
    """把应用内安装的 diffusers/transformers 目录加入 sys.path。"""
    from .settings import default_data_root

    root = default_data_root()
    for name in ("pip-diffusers", "pip-transformers"):
        target = root / "engines" / name
        if target.is_dir():
            path = str(target)
            if path not in sys.path:
                sys.path.insert(0, path)
            from . import engine_env
            engine_env.activate(path)


# ---------------------------------------------------------------------------
# Hardware-tuned presets
# ---------------------------------------------------------------------------
# 3D generation is far lighter than video: a single mesh, no temporal
# dimension. The binding constraint is the *reconstruction resolution*
# (marching-cubes grid size), which scales cubically with memory.
#
# 说明（如实标注）：下面各档的显存数字是对应模型官方 README / model card 给出的
# 参考值，不是我们实测。TripoSR 官方标称单图 <5 秒、6GB；Hunyuan3D-2 官方给出
# 8–16GB；TRELLIS 约 16GB。低显存档位依赖 CPU offload，速度会明显下降。
PRESETS: dict[str, dict[str, Any]] = {
    "fast": {
        "label": "快速 (6GB)",
        "resolution": 256,
        "num_inference_steps": 20,
        "guidance_scale": 5.0,
        "max_faces": 100_000,
        "note": "TripoSR 级别，单图约 5 秒出网格，无 PBR 材质",
    },
    "balanced": {
        "label": "均衡 (8–12GB)",
        "resolution": 384,
        "num_inference_steps": 30,
        "guidance_scale": 7.0,
        "max_faces": 300_000,
        "note": "Hunyuan3D-2mini 级别，带基础纹理，质量与速度折中",
    },
    "quality": {
        "label": "高画质 (16GB+)",
        "resolution": 512,
        "num_inference_steps": 50,
        "guidance_scale": 7.5,
        "max_faces": 800_000,
        "note": "Hunyuan3D-2 / TRELLIS 级别，纹理与几何更精细，耗时较长",
    },
}

#: 输出格式。GLB 是默认——单文件内嵌纹理，Blender / three.js / 游戏引擎都能直接打开。
OUTPUT_FORMATS = ("glb", "obj", "ply")

#: 各格式是否需要 trimesh（PLY 也可由部分 pipeline 直接产出，这里保守要求）。
_FORMAT_NEEDS_TRIMESH = {"glb": True, "obj": False, "ply": False}

#: 3D 模型的许可与门槛事实。
#:
#: 这一栏必须结构化暴露，不能只写在注释里。3D 领域的许可差异极大，而且
#: Hunyuan3D 带有**地区排除**（欧盟/英国/韩国不可商用）—— 这是"下载了就能
#: 商用"这个普遍误解里后果最严重的一条。
MODEL_LICENSES: dict[str, dict[str, Any]] = {
    "triposr": {
        "license": "MIT",
        "commercial": "true",
        "vram_gb": "约 6GB",
        "note": (
            "纯 MIT，无任何用户上限或地区排除，是三者中最无限制的。"
            "单图约 0.5 秒出网格（A100 实测），但只有顶点色、无 PBR 材质，"
            "保真度已被 TRELLIS.2 与 Hunyuan3D 超越。"
        ),
    },
    "trellis": {
        "license": "MIT",
        "commercial": "true",
        "vram_gb": "16GB 起",
        "note": (
            "模型与多数代码为 MIT；少数渲染子模块带其他许可，"
            "完整商用前需做一次依赖核查。输出带 PBR 的 GLB。"
            "TRELLIS.2 本身只支持单图输入，不支持文生 3D 与多视角；"
            "需要高斯/辐射场输出请用原始的 TRELLIS。"
        ),
    },
    "hunyuan3d": {
        "license": "腾讯社区许可",
        "commercial": "conditional",
        "vram_gb": "10GB（仅几何）／约 29GB（含纹理）",
        "note": (
            "**非** Apache/MIT：有月活用户数上限，且**排除欧盟、英国、韩国**"
            "的商用。质量最高、输入选项最多（GLB/OBJ、多视角变体、"
            "纹理-only 模式），但没有文生 3D 权重——其文生 3D 是在前面"
            "串一个文生图模型实现的。"
        ),
    },
    "stable-fast-3d": {
        "license": "MIT",
        "commercial": "true",
        "vram_gb": "低",
        "note": "轻量单图重建，速度快，保真度低于上述三者。",
    },
    "shap-e": {
        "license": "MIT",
        "commercial": "true",
        "vram_gb": "6GB 起",
        "note": "OpenAI 经典隐式 3D 基线；速度较快、质量中等，适合作为文生 3D 的轻量对照。",
    },
    "instant-mesh": {
        "license": "Apache-2.0",
        "commercial": "true",
        "vram_gb": "8GB 起",
        "note": "腾讯 ARC 单图前馈重建，需按官方仓库安装 InstantMesh 代码与权重。",
    },
    "midi-3d": {
        "license": "Apache-2.0",
        "commercial": "true",
        "vram_gb": "8GB 起",
        "note": "多视图条件 3D 扩散；单图输入不是官方主路径，建议准备多张参考图。",
    },
}


def license_for_model(model_id: str) -> dict[str, Any]:
    """返回某个 3D 模型的许可事实。

    未登记的返回 unknown —— 绝不默认成"可商用"。
    """
    key = (model_id or "").strip().lower()
    for known, info in MODEL_LICENSES.items():
        if known in key:
            return dict(info)
    return {
        "license": "unknown",
        "commercial": "unknown",
        "vram_gb": "unknown",
        "note": "该模型未在许可清单中登记，商用前请自行核对官方许可。",
    }


#: 支持的模式。i2wv = 图片→世界视频；v24d = 视频→4D 多视角。
MODES = ("i23d", "t23d", "i2wv", "v24d")

#: 已知不支持文生 3D 的模型（纯重建类）——写在这里是为了给出**明确**报错，
#: 而不是让用户等到 pipeline 加载失败才发现问题。
_T23D_UNSUPPORTED = ("triposr", "stable-fast-3d", "sf3d", "instant-mesh", "midi-3d")


def _as_strict_int(value: Any, name: str) -> int:
    """Accept int or a float with no fractional part; reject bool/str.

    ``bool`` is a subclass of ``int`` in Python, so ``True`` would silently
    pass as ``1``. Reject it explicitly.
    """
    if isinstance(value, bool):
        raise ThreeDParamError(f"{name} must be an integer, got bool")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise ThreeDParamError(f"{name} must be an integer, got {type(value).__name__}")


def _validate_resolution(value: Any) -> int:
    v = _as_strict_int(value, "resolution")
    if not (128 <= v <= 1024):
        raise ThreeDParamError("resolution must be 128..1024")
    return v


# ---------------------------------------------------------------------------
# Parameters
# ---------------------------------------------------------------------------


@dataclass
class ThreeDParams:
    """Validated 3D generation parameters."""

    mode: str = "i23d"
    prompt: str = ""
    negative_prompt: str = ""
    model_id: str = "stabilityai/TripoSR"
    preset: str = "fast"
    image_path: str = ""
    video_path: str = ""
    mask_path: str = ""
    num_frames: int = 125
    resolution: int = 256
    num_inference_steps: int = 20
    guidance_scale: float = 5.0
    seed: int = -1
    output_format: str = "glb"
    max_faces: int = 100_000
    bake_texture: bool = True
    remove_background: bool = True
    enable_model_cpu_offload: bool = False

    def validate(self) -> None:
        if self.mode not in MODES:
            raise ThreeDParamError(f"mode must be one of {MODES}, got {self.mode!r}")
        if self.preset not in PRESETS:
            raise ThreeDParamError(f"unknown preset: {self.preset!r}")
        if self.output_format not in OUTPUT_FORMATS:
            raise ThreeDParamError(
                f"output_format must be one of {OUTPUT_FORMATS}, got {self.output_format!r}"
            )
        # 图生 3D 的提示词是可选的（SAM/Mirror/HY-World 等纯重建模型不需要）；
        # 文生 3D 才必须有提示词。
        if self.mode == "t23d" and not self.prompt.strip():
            raise ThreeDParamError("prompt must not be empty")
        if len(self.prompt) > 2000:
            raise ThreeDParamError("prompt too long (max 2000 chars)")
        if len(self.negative_prompt) > 2000:
            raise ThreeDParamError("negative_prompt too long (max 2000 chars)")

        self.resolution = _validate_resolution(self.resolution)
        self.num_inference_steps = _as_strict_int(self.num_inference_steps, "num_inference_steps")
        if not (1 <= self.num_inference_steps <= 200):
            raise ThreeDParamError("num_inference_steps must be 1..200")
        if not (0.1 <= float(self.guidance_scale) <= 30.0):
            raise ThreeDParamError("guidance_scale must be 0.1..30")
        self.seed = _as_strict_int(self.seed, "seed")
        if not (-1 <= self.seed <= 2**31 - 1):
            raise ThreeDParamError("seed out of range")
        self.max_faces = _as_strict_int(self.max_faces, "max_faces")
        if not (1000 <= self.max_faces <= 5_000_000):
            raise ThreeDParamError("max_faces must be 1000..5000000")
        self.num_frames = _as_strict_int(self.num_frames, "num_frames")
        if not (1 <= self.num_frames <= 2000):
            raise ThreeDParamError("num_frames must be 1..2000")

        # 输入要求按模式确定；真正的模型能力由官方 CLI 再校验。
        if self.mode in ("i23d", "i2wv"):
            if not self.image_path:
                raise ThreeDParamError(f"image_path is required for {self.mode} mode")
            if not Path(self.image_path).expanduser().is_file():
                raise ThreeDParamError(f"image not found: {self.image_path}")
        elif self.mode == "v24d":
            if not self.video_path:
                raise ThreeDParamError("video_path is required for v24d mode")
            if not Path(self.video_path).expanduser().is_file():
                raise ThreeDParamError(f"video not found: {self.video_path}")
        elif self.mode == "t23d":
            low = self.model_id.lower()
            if any(k in low for k in _T23D_UNSUPPORTED):
                raise ThreeDParamError(
                    f"模型 {self.model_id} 不支持文生 3D（它是单图重建模型），请改用 i23d 并上传图片"
                )


# ---------------------------------------------------------------------------
# Task lifecycle
# ---------------------------------------------------------------------------


class TaskState(str, Enum):
    QUEUED = "queued"
    LOADING = "loading"
    RUNNING = "running"
    SAVING = "saving"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class _Cancelled(Exception):
    """Internal signal raised from the progress callback on cancellation."""


@dataclass
class ThreeDTask:
    id: str
    params: ThreeDParams
    state: TaskState = TaskState.QUEUED
    progress: float = 0.0
    step: int = 0
    total_steps: int = 0
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    output_path: str = ""
    error: str = ""
    elapsed_s: float = 0.0
    seed_used: int = -1
    mesh_faces: int = 0
    mesh_vertices: int = 0
    _cancel: threading.Event = field(default_factory=threading.Event, repr=False)

    def snapshot(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "state": self.state.value,
            "progress": round(self.progress, 4),
            "step": self.step,
            "total_steps": self.total_steps,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_s": round(self.elapsed_s, 2),
            "output_path": self.output_path,
            "error": self.error,
            "seed_used": self.seed_used,
            "mesh_faces": self.mesh_faces,
            "mesh_vertices": self.mesh_vertices,
            "mode": self.params.mode,
            "prompt": self.params.prompt,
            "preset": self.params.preset,
            "model_id": self.params.model_id,
            "resolution": self.params.resolution,
            "output_format": self.params.output_format,
            "output_kind": Path(self.output_path).suffix.lower().lstrip(".") if self.output_path else "",
        }

    def request_cancel(self) -> None:
        self._cancel.set()

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise _Cancelled


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------


class ThreeDManager:
    """Single-flight 3D generation manager."""

    # Same bound as the LTX manager: a desktop app may run for days.
    _MAX_TASKS = 100

    def __init__(self, output_root: Path) -> None:
        self.output_root = Path(output_root)
        self.output_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._tasks: dict[str, ThreeDTask] = {}
        self._active: str | None = None
        self._thread: threading.Thread | None = None

    # --- queries ---

    def get(self, task_id: str) -> ThreeDTask | None:
        return self._tasks.get(task_id)

    def list_tasks(self) -> list[dict[str, Any]]:
        return [t.snapshot() for t in sorted(
            self._tasks.values(), key=lambda x: x.created_at, reverse=True
        )]

    def active(self) -> dict[str, Any] | None:
        t = self._tasks.get(self._active) if self._active else None
        return t.snapshot() if t else None

    # --- mutations ---

    def start(self, params: ThreeDParams) -> ThreeDTask:
        params.validate()
        with self._lock:
            cur = self._tasks.get(self._active) if self._active else None
            if cur and cur.state in (
                TaskState.QUEUED, TaskState.LOADING, TaskState.RUNNING, TaskState.SAVING
            ):
                raise ThreeDBusyError("another 3D generation is already running")
            tid = uuid.uuid4().hex[:12]
            task = ThreeDTask(
                id=tid, params=params, total_steps=params.num_inference_steps
            )
            self._tasks[tid] = task
            self._active = tid
            self._prune_tasks()
            self._thread = threading.Thread(
                target=self._run_safe, args=(task,), daemon=True, name=f"3d-{tid}"
            )
            self._thread.start()
            return task

    def _prune_tasks(self) -> None:
        """Drop the oldest *terminal* tasks once history exceeds the cap."""
        if len(self._tasks) <= self._MAX_TASKS:
            return
        running = (TaskState.QUEUED, TaskState.LOADING, TaskState.RUNNING, TaskState.SAVING)
        terminal = sorted(
            (t for t in self._tasks.values() if t.state not in running),
            key=lambda t: t.created_at,
        )
        excess = len(self._tasks) - self._MAX_TASKS
        for t in terminal[:excess]:
            self._tasks.pop(t.id, None)

    def cancel(self, task_id: str) -> bool:
        t = self._tasks.get(task_id)
        if not t:
            return False
        if t.state in (TaskState.DONE, TaskState.FAILED, TaskState.CANCELLED):
            return False
        t.request_cancel()
        return True

    # --- worker ---

    def _finish(self, task: ThreeDTask, state: TaskState, error: str = "") -> None:
        task.state = state
        task.error = error
        task.finished_at = time.time()
        task.elapsed_s = max(0.0, task.finished_at - task.started_at)

    def _run_safe(self, task: ThreeDTask) -> None:
        try:
            self._run(task)
        except _Cancelled:
            # Cancellation is a *user* action, not a failure: it must surface
            # as CANCELLED with an empty error field.
            self._finish(task, TaskState.CANCELLED, "")
        except Exception as e:  # noqa: BLE001
            # 取消优先于失败：用户点了取消之后，即便底层加载/推理因为中断
            # 而抛异常，那也是取消的后果，不该报成 FAILED 吓用户一跳。
            if task._cancel.is_set():
                self._finish(task, TaskState.CANCELLED, "")
            else:
                self._finish(task, TaskState.FAILED, f"{type(e).__name__}: {e}")
        finally:
            with self._lock:
                if self._active == task.id:
                    self._active = None

    def _run(self, task: ThreeDTask) -> None:
        p = task.params
        task.started_at = time.time()
        task.state = TaskState.LOADING

        import random
        task.seed_used = (
            random.randint(0, 2**31 - 1) if p.seed < 0 else int(p.seed)  # noqa: S311
        )

        # Offline preview: deterministic GLB/OBJ/PLY without downloading a model.
        if p.model_id == "kevrai/preview-3d":
            from . import preview_engine
            task.state = TaskState.RUNNING
            task.progress = 0.3
            task._check_cancel()
            out = self.output_root / (
                f"3d_{task.id}_{int(task.started_at)}.{p.output_format}")
            written = preview_engine.write_mesh(
                p.prompt or "kevrai preview object", out,
                fmt=p.output_format, seed=task.seed_used)
            task.output_path = str(written)
            # 预览网格也要回填面数/顶点数，否则前端会显示 0 面。
            try:
                import trimesh  # noqa: PLC0415
                mesh = trimesh.load(written)
                if hasattr(mesh, "geometry"):
                    task.mesh_faces = sum(len(g.faces) for g in mesh.geometry.values())  # type: ignore[attr-defined]
                    task.mesh_vertices = sum(len(g.vertices) for g in mesh.geometry.values())  # type: ignore[attr-defined]
                else:
                    task.mesh_faces = len(mesh.faces)  # type: ignore[attr-defined]
                    task.mesh_vertices = len(mesh.vertices)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001, S110 - 统计失败不影响产物
                pass
            task.progress = 1.0
            task.state = TaskState.DONE
            task.finished_at = time.time()
            task.elapsed_s = max(0.0, task.finished_at - task.started_at)
            return

        data_root = Path(os.environ.get("KEVRAI_DATA_ROOT", "")
                         or self.output_root.parent.parent)

        # --- official world-model adapters ---------------------------------
        if _is_hunyuanworld_1(p.model_id):
            if p.mode not in ("i23d", "t23d"):
                raise ThreeDParamError("HunyuanWorld-1 只支持图生/文生 3D 世界")
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out = _hunyuanworld1_generate(p, task, data_root, self.output_root)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return
        if _is_voyager(p.model_id):
            if p.mode != "i2wv":
                raise ThreeDParamError("HunyuanWorld-Voyager 需要 i2wv（图片→世界视频）模式")
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out = _voyager_generate(p, task, data_root, self.output_root)
            task.output_path = str(out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return
        if _is_mirror(p.model_id):
            if p.mode != "i23d":
                raise ThreeDParamError("HunyuanWorld-Mirror 只支持图生 3D 重建")
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out = _mirror_generate(p, task, data_root, self.output_root)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return
        if _is_hy_world2(p.model_id):
            if p.mode != "i23d":
                raise ThreeDParamError("HY-World 2.0 只支持图生 3D 重建")
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out = _hy_world2_generate(p, task, data_root, self.output_root)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return
        if _is_worldplay(p.model_id):
            if p.mode != "i2wv":
                raise ThreeDParamError("HY-WorldPlay 需要 i2wv（图片→世界视频）模式")
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out = _worldplay_generate(p, task, data_root, self.output_root)
            task.output_path = str(out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return
        if _is_sam_body(p.model_id):
            if p.mode != "i23d":
                raise ThreeDParamError("SAM 3D Body 只支持图生人体 3D 网格")
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out = _sam_body_generate(p, task, data_root, self.output_root)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return
        if _is_sam_objects(p.model_id):
            if p.mode != "i23d":
                raise ThreeDParamError("SAM 3D Objects 只支持图生物体 3D")
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out = _sam_objects_generate(p, task, data_root, self.output_root)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return
        if _is_four_d_anyone(p.model_id):
            if p.mode != "v24d":
                raise ThreeDParamError("4DAnyone 需要 v24d（视频→4D 多视角）模式")
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out = _four_d_anyone_generate(p, task, data_root, self.output_root)
            task.output_path = str(out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_triposr(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            mesh = _triposr_generate(p, task, data_root)
            task._check_cancel()
            task.state = TaskState.SAVING
            out = self._write_output(task, mesh)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_hunyuan3d(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            mesh = _hunyuan3d_generate(p, task)
            task._check_cancel()
            task.state = TaskState.SAVING
            out = self._write_output(task, mesh)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_trellis2(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            mesh = _trellis2_generate(p, task)
            task._check_cancel()
            task.state = TaskState.SAVING
            out = self._write_output(task, mesh)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_trellis_text(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            mesh = _trellis_text_generate(p, task)
            task._check_cancel()
            task.state = TaskState.SAVING
            out = self._write_output(task, mesh)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_trellis(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            mesh = _trellis_generate(p, task)
            task._check_cancel()
            task.state = TaskState.SAVING
            out = self._write_output(task, mesh)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_direct3d(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            mesh = _direct3d_generate(p, task)
            task._check_cancel()
            task.state = TaskState.SAVING
            out = self._write_output(task, mesh)
            task.output_path = str(out)
            _fill_mesh_metrics(task, out)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_partcrafter(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out_file = _vendor_cli_generate(
                "PartCrafter", p, task, data_root,
                "scripts/inference_partcrafter.py",
                ["--image_path", p.image_path, "--num_parts", "3",
                 "--tag", f"kevrai_{task.id}", "--rmbg"],
            )
            task._check_cancel()
            task.output_path = str(out_file)
            _fill_mesh_metrics(task, out_file)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_triposg(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            tmp = Path(self.output_root) / f"triposg_{task.id}.glb"
            out_file = _vendor_cli_generate(
                "TripoSG", p, task, data_root,
                "scripts.inference_triposg",
                ["--image-input", p.image_path, "--output-path", str(tmp)],
                module=True, expected=tmp,
            )
            task._check_cancel()
            task.output_path = str(out_file)
            _fill_mesh_metrics(task, out_file)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_pixal3d(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            tmp = Path(self.output_root) / f"pixal3d_{task.id}.glb"
            out_file = _vendor_cli_generate(
                "Pixal3D", p, task, data_root, "inference.py",
                ["--image", p.image_path, "--output", str(tmp), "--low_vram"],
                expected=tmp,
            )
            task._check_cancel()
            task.output_path = str(out_file)
            _fill_mesh_metrics(task, out_file)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        if _is_stable_fast_3d(p.model_id):
            task.state = TaskState.RUNNING
            task.progress = 0.05
            out_file = _vendor_cli_generate(
                "stable-fast-3d", p, task, data_root,
                "run.py", [p.image_path, "--output-dir", str(self.output_root)],
                expected_pattern=str(self.output_root / "*.glb"),
            )
            task._check_cancel()
            task.output_path = str(out_file)
            _fill_mesh_metrics(task, out_file)
            task.progress = 1.0
            self._finish(task, TaskState.DONE)
            return

        pipe = _load_pipeline(p.model_id, p.mode)
        task._check_cancel()

        task.state = TaskState.RUNNING
        mesh = _generate(pipe, p, task)
        task._check_cancel()

        task.state = TaskState.SAVING
        out = self._write_output(task, mesh)
        task.output_path = str(out)
        _fill_mesh_metrics(task, out)
        task.progress = 1.0
        self._finish(task, TaskState.DONE)

    def _write_output(self, task: ThreeDTask, mesh: Any) -> Path:
        p = task.params
        stem = f"3d_{task.id}_{int(task.started_at)}"
        out = self.output_root / f"{stem}.{p.output_format}"
        return _export_mesh(mesh, out, fmt=p.output_format, max_faces=p.max_faces)


# ---------------------------------------------------------------------------
# Output naming — kept pure & testable without torch
# ---------------------------------------------------------------------------


def output_stem(task_id: str, started_at: float) -> str:
    """Deterministic output file stem (no extension)."""
    return f"3d_{task_id}_{int(started_at)}"


def requires_trimesh(output_format: str) -> bool:
    """Whether exporting ``output_format`` needs ``trimesh`` installed.

    GLB is a container format (binary glTF); writing one from raw
    vertices/faces is non-trivial, so we depend on trimesh for it. OBJ and
    PLY are plain text/binary dumps that we can emit with the stdlib.
    """
    return _FORMAT_NEEDS_TRIMESH.get(output_format, True)


# ---------------------------------------------------------------------------
# Heavy-lifting helpers (lazy imports)
# ---------------------------------------------------------------------------


def _fill_mesh_metrics(task: ThreeDTask, path: Path) -> None:
    """Populate face/vertex counts after export (preview and real models alike)."""
    try:
        import trimesh  # noqa: PLC0415
        mesh = trimesh.load(path)
        if hasattr(mesh, "geometry"):
            task.mesh_faces = sum(len(g.faces) for g in mesh.geometry.values())  # type: ignore[attr-defined]
            task.mesh_vertices = sum(len(g.vertices) for g in mesh.geometry.values())  # type: ignore[attr-defined]
        else:
            task.mesh_faces = len(mesh.faces)  # type: ignore[attr-defined]
            task.mesh_vertices = len(mesh.vertices)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001, S110 - metrics are informational, never fail a task
        pass


def _is_triposr(model_id: str) -> bool:
    """TripoSR is not a diffusers pipeline; it ships its own ``tsr`` code."""
    return "triposr" in (model_id or "").lower()


def _is_partcrafter(model_id: str) -> bool:
    return "partcrafter" in (model_id or "").lower()


def _is_triposg(model_id: str) -> bool:
    return "triposg" in (model_id or "").lower()


def _is_pixal3d(model_id: str) -> bool:
    return "pixal3d" in (model_id or "").lower()


def _is_stable_fast_3d(model_id: str) -> bool:
    text = (model_id or "").lower()
    return "stable-fast-3d" in text or "stable_fast_3d" in text


def _vendor_cli_generate(
    source_dir: str,
    p: ThreeDParams,
    task: ThreeDTask,
    data_root: Path,
    entry: str,
    args: list[str],
    *,
    module: bool = False,
    expected: Path | None = None,
    expected_pattern: str | None = None,
) -> Path:
    """Run an official 3D repo's inference script in a subprocess.

    These repos (PartCrafter / TripoSG / stable-fast-3d) do not expose a
    Diffusers pipeline and their CLIs write multi-file output directories.
    We require the official source tree under ``third_party/<source_dir>``;
    no guessed entrypoint or fake fallback.
    """
    import subprocess

    if p.mode != "i23d":
        raise ThreeDParamError(f"{source_dir} 当前只支持图生 3D")
    repo = Path(data_root) / "third_party" / source_dir
    if not repo.is_dir():
        raise ThreeDEngineMissing(
            f"{source_dir} 官方源码缺失：{repo}\n"
            f"请按官方 README 克隆仓库并安装依赖后重试。"
        )
    if expected is not None:
        expected.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable]
    if module:
        cmd.extend(["-m", entry, *args])
    else:
        cmd.extend([str(repo / entry), *args])
    proc = subprocess.run(  # noqa: S603 — argv list is internal
        cmd, cwd=str(repo), capture_output=True, text=True, timeout=1800,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-800:]
        raise ThreeDEngineMissing(
            f"{source_dir} 推理失败（退出码 {proc.returncode}）：\n{tail}"
        )
    if expected is not None and expected.is_file():
        return expected
    pattern = expected_pattern or "*.glb"
    search_root = Path(pattern).parent if Path(pattern).is_absolute() else repo
    glob_pat = Path(pattern).name if Path(pattern).is_absolute() else pattern
    matches = sorted(search_root.rglob(glob_pat), key=lambda x: x.stat().st_mtime)
    if not matches and glob_pat == "*.glb":
        matches = sorted(search_root.rglob("*.ply"), key=lambda x: x.stat().st_mtime)
    if not matches:
        raise ThreeDEngineMissing(f"{source_dir} 没有产出 {pattern} 或 .ply 文件")
    return matches[-1]



# ---------------------------------------------------------------------------
# Official vendor adapters for the eight world-model entries
# ---------------------------------------------------------------------------
# These repositories expose a CLI or a documented Python entrypoint, but no
# Diffusers pipeline. Each adapter runs the official command from the
# downloaded source tree and copies its real output into the app's output dir.

_VENDOR_SCRIPTS = {
    "hunyuanworld-1": "HunyuanWorld-1.0",
    "hunyuanworld-voyager": "HunyuanWorld-Voyager",
    "hunyuanworld-mirror": "HunyuanWorld-Mirror",
    "hy-world-2": "HY-World-2.0",
    "hy-worldplay": "HY-WorldPlay",
    "sam-3d": "sam-3d-objects",
    "sam-3d-body": "sam-3d-body",
    "4danyone": "4DAnyone",
}


def _vendor_repo(data_root: Path, key: str) -> Path:
    """Resolve ``<data_root>/third_party/<official repo>`` for a vendor model."""
    repo = Path(data_root) / "third_party" / _VENDOR_SCRIPTS[key]
    if not repo.is_dir():
        raise ThreeDEngineMissing(
            f"{_VENDOR_SCRIPTS[key]} 官方源码缺失：{repo}\n"
            f"请克隆官方仓库到该目录，并按官方 README 安装依赖/下载权重。"
        )
    return repo


def _run_vendor_command(
    repo: Path, args: list[str], *, timeout: int = 3600,
    env_extra: dict[str, str] | None = None,
) -> None:
    """Run a command inside an official repo, with explicit failure output."""
    import subprocess

    env = {**os.environ, "PYTHONUNBUFFERED": "1",
           "PYTHONPATH": str(repo) + (os.pathsep + os.environ["PYTHONPATH"]
                                      if os.environ.get("PYTHONPATH") else "")}
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(  # noqa: S603 — argv list is internal
        [sys.executable, *args], cwd=str(repo), capture_output=True, text=True,
        timeout=timeout, env=env,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "")[-1200:]
        raise ThreeDEngineMissing(
            f"{repo.name} 官方推理失败（退出码 {proc.returncode}）：\n{tail}"
        )


def _vendor_output_path(task: ThreeDTask, out_root: Path) -> Path:
    """A temporary per-task output path used by vendor commands."""
    out = Path(out_root) / f"vendor_{task.id}_{int(task.started_at)}"
    out.mkdir(parents=True, exist_ok=True)
    return out


def _copy_vendor_result(
    task: ThreeDTask, src: Path, out_root: Path, *, ext: str | None = None,
) -> Path:
    """Copy a vendor output into the app's output directory with a stable name."""
    import shutil

    if not src.is_file():
        raise ThreeDEngineMissing(f"官方推理没有产出预期的文件：{src}")
    suffix = ext or src.suffix or ".bin"
    out = Path(out_root) / f"3d_{task.id}_{int(task.started_at)}{suffix}"
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, out)
    # Vendor workspaces can hold several GB of intermediate frames/meshes.
    # Once the canonical output is copied, remove the per-task scratch dir.
    scratch = src.parent
    if scratch.name.startswith("vendor_") and scratch != Path(out_root):
        shutil.rmtree(scratch, ignore_errors=True)
    return out


def _newest(root: Path, pattern: str) -> Path:
    matches = [p for p in root.rglob(pattern) if p.is_file()]
    if not matches:
        raise ThreeDEngineMissing(f"{root} 下没有找到 {pattern}")
    return max(matches, key=lambda p: p.stat().st_mtime)


def _hunyuanworld1_generate(
    p: ThreeDParams, task: ThreeDTask, data_root: Path, out_root: Path,
) -> Path:
    repo = _vendor_repo(data_root, "hunyuanworld-1")
    tmp = _vendor_output_path(task, out_root)
    panogen_args = [str(repo / "demo_panogen.py"), "--output_path", str(tmp),
                    "--seed", str(task.seed_used)]
    if p.image_path:
        panogen_args += ["--image_path", p.image_path, "--prompt", p.prompt or ""]
    else:
        panogen_args += ["--prompt", p.prompt]
    if p.negative_prompt:
        panogen_args += ["--negative_prompt", p.negative_prompt]
    _run_vendor_command(repo, panogen_args)
    panorama = tmp / "panorama.png"
    if not panorama.is_file():
        raise ThreeDEngineMissing(f"HunyuanWorld-1 全景阶段没有产出 {panorama}")
    _run_vendor_command(repo, [str(repo / "demo_scenegen.py"),
                               "--image_path", str(panorama), "--classes", "outdoor",
                               "--output_path", str(tmp), "--seed", str(task.seed_used)])
    mesh = tmp / "mesh_layer0.ply"
    if not mesh.is_file():
        mesh = _newest(tmp, "mesh_layer*.ply")
    return _copy_vendor_result(task, mesh, out_root, ext=".ply")


def _voyager_generate(
    p: ThreeDParams, task: ThreeDTask, data_root: Path, out_root: Path,
) -> Path:
    repo = _vendor_repo(data_root, "hunyuanworld-voyager")
    tmp = _vendor_output_path(task, out_root)
    _run_vendor_command(repo, [str(repo / "data_engine" / "create_input.py"),
                               "--image_path", p.image_path,
                               "--render_output_dir", str(tmp), "--type", "forward"])
    out = tmp / "video"
    out.mkdir(parents=True, exist_ok=True)
    _run_vendor_command(repo, [str(repo / "sample_image2video.py"),
                               "--model", "HYVideo-T/2", "--input-path", str(tmp),
                               "--prompt", p.prompt or "A detailed 3D world.",
                               "--i2v-stability", "--infer-steps", str(p.num_inference_steps),
                               "--flow-reverse", "--flow-shift", "7.0",
                               "--seed", str(task.seed_used),
                               "--embedded-cfg-scale", str(p.guidance_scale),
                               "--use-cpu-offload", "--save-path", str(out)])
    video = _newest(out, "*.mp4")
    return _copy_vendor_result(task, video, out_root, ext=".mp4")


def _mirror_generate(
    p: ThreeDParams, task: ThreeDTask, data_root: Path, out_root: Path,
) -> Path:
    repo = _vendor_repo(data_root, "hunyuanworld-mirror")
    tmp = _vendor_output_path(task, out_root)
    _run_vendor_command(repo, [str(repo / "infer.py"), "--input_path", p.image_path,
                               "--output_path", str(tmp), "--save_gs", "--save_colmap"])
    ply = _newest(tmp, "pts_from_pointmap.ply")
    return _copy_vendor_result(task, ply, out_root, ext=".ply")


def _hy_world2_generate(
    p: ThreeDParams, task: ThreeDTask, data_root: Path, out_root: Path,
) -> Path:
    repo = _vendor_repo(data_root, "hy-world-2")
    tmp = _vendor_output_path(task, out_root)
    _run_vendor_command(repo, ["-m", "hyworld2.worldrecon.pipeline",
                               "--input_path", p.image_path, "--output_path", str(tmp),
                               "--strict_output_path", str(tmp / "result")])
    ply = _newest(tmp, "*.ply")
    return _copy_vendor_result(task, ply, out_root, ext=".ply")


def _worldplay_generate(
    p: ThreeDParams, task: ThreeDTask, data_root: Path, out_root: Path,
) -> Path:
    repo = _vendor_repo(data_root, "hy-worldplay")
    model_path = os.environ.get("HYWORLDPLAY_MODEL_PATH", "").strip()
    action_ckpt = os.environ.get("HYWORLDPLAY_AR_DISTILL_ACTION_MODEL_PATH", "").strip()
    if not model_path or not action_ckpt:
        raise ThreeDEngineMissing(
            "HY-WorldPlay 需要官方权重路径：请设置 HYWORLDPLAY_MODEL_PATH（HunyuanVideo-1.5 480P I2V）"
            " 和 HYWORLDPLAY_AR_DISTILL_ACTION_MODEL_PATH（HY-World 1.5 AR distilled action ckpt）。"
        )
    tmp = _vendor_output_path(task, out_root)
    _run_vendor_command(repo, [str(repo / "hyvideo" / "generate.py"),
                               "--prompt", p.prompt or "A detailed navigable 3D world.",
                               "--image_path", p.image_path, "--resolution", "480p",
                               "--aspect_ratio", "16:9", "--video_length", str(p.num_frames),
                               "--seed", str(task.seed_used), "--rewrite", "false",
                               "--pose", "w-31", "--output_path", str(tmp),
                               "--model_path", model_path, "--action_ckpt", action_ckpt,
                               "--few_step", "true", "--num_inference_steps", "4",
                               "--model_type", "ar", "--use_vae_parallel", "false",
                               "--use_sageattn", "false", "--use_fp8_gemm", "false",
                               "--transformer_resident_ar_rollout", "true"])
    video = _newest(tmp, "gen.mp4")
    return _copy_vendor_result(task, video, out_root, ext=".mp4")


def _sam_objects_generate(
    p: ThreeDParams, task: ThreeDTask, data_root: Path, out_root: Path,
) -> Path:
    repo = _vendor_repo(data_root, "sam-3d")
    config = Path(os.environ.get("SAM3D_OBJECTS_CONFIG", "") or
                  repo / "checkpoints" / "hf" / "pipeline.yaml")
    if not config.is_file():
        raise ThreeDEngineMissing(
            f"SAM 3D Objects 权重配置缺失：{config}（按官方 README 下载 checkpoints/hf）"
        )
    tmp = _vendor_output_path(task, out_root)
    out = tmp / "object.ply"
    code = """
import sys, numpy as np
from PIL import Image
sys.path.insert(0, "notebook")
from inference import Inference
img = Image.open(sys.argv[1]).convert("RGBA")
alpha = np.asarray(img)[..., 3]
mask = (alpha > 0) if alpha.max() > 0 else np.ones((img.height, img.width), dtype=bool)
inference = Inference(sys.argv[2], compile=False)
result = inference(np.asarray(img.convert("RGB")), mask, seed=int(sys.argv[4]))
result["gs"].save_ply(sys.argv[3])
"""
    _run_vendor_command(repo, ["-c", code, p.image_path, str(config), str(out), str(task.seed_used)])
    return _copy_vendor_result(task, out, out_root, ext=".ply")


def _sam_body_generate(
    p: ThreeDParams, task: ThreeDTask, data_root: Path, out_root: Path,
) -> Path:
    repo = _vendor_repo(data_root, "sam-3d-body")
    tmp = _vendor_output_path(task, out_root)
    out = tmp / "body.obj"
    code = """
import sys, trimesh, torch
from notebook.utils import setup_sam_3d_body
device = "cuda" if torch.cuda.is_available() else "cpu"
estimator = setup_sam_3d_body(hf_repo_id=sys.argv[2], device=device)
outputs = estimator.process_one_image(sys.argv[1], use_mask=True)
if not outputs:
    raise SystemExit("SAM 3D Body 没有检测到人体")
person = outputs[0]
mesh = trimesh.Trimesh(vertices=person["pred_vertices"], faces=estimator.faces, process=False)
mesh.export(sys.argv[3])
"""
    _run_vendor_command(repo, ["-c", code, p.image_path,
                               os.environ.get("SAM3D_BODY_REPO", "facebook/sam-3d-body-dinov3"),
                               str(out)])
    return _copy_vendor_result(task, out, out_root, ext=".obj")


def _four_d_anyone_generate(
    p: ThreeDParams, task: ThreeDTask, data_root: Path, out_root: Path,
) -> Path:
    repo = _vendor_repo(data_root, "4danyone")
    tmp = _vendor_output_path(task, out_root)
    _run_vendor_command(repo, [str(repo / "inference.py"), "--video_path", p.video_path,
                               "--output_dir", str(tmp), "--views_per_layer", "6"])
    video = _newest(tmp, "*.mp4")
    return _copy_vendor_result(task, video, out_root, ext=".mp4")



def _is_hunyuanworld_1(model_id: str) -> bool:
    low = (model_id or "").lower()
    return "hunyuanworld-1" in low and "voyager" not in low


def _is_voyager(model_id: str) -> bool:
    return "voyager" in (model_id or "").lower()


def _is_mirror(model_id: str) -> bool:
    low = (model_id or "").lower()
    return "hunyuanworld-mirror" in low or "worldmirror" in low


def _is_hy_world2(model_id: str) -> bool:
    low = (model_id or "").lower()
    return "hy-world-2" in low or "hyworld2" in low


def _is_worldplay(model_id: str) -> bool:
    return "worldplay" in (model_id or "").lower()


def _is_sam_body(model_id: str) -> bool:
    return "sam-3d-body" in (model_id or "").lower()


def _is_sam_objects(model_id: str) -> bool:
    low = (model_id or "").lower()
    return "sam-3d-objects" in low or low.rstrip("/").endswith("/sam-3d") or low == "sam-3d"


def _is_four_d_anyone(model_id: str) -> bool:
    return "4danyone" in (model_id or "").lower()


def _is_hunyuan3d(model_id: str) -> bool:
    return "hunyuan3d" in (model_id or "").lower() and "hunyuanworld" not in (model_id or "").lower()


def _is_trellis2(model_id: str) -> bool:
    text = (model_id or "").lower()
    return "trellis.2" in text or "trellis2" in text or "trellis-2" in text


def _is_trellis_text(model_id: str) -> bool:
    return "trellis-text" in (model_id or "").lower()


def _trellis2_generate(p: ThreeDParams, task: ThreeDTask):
    if p.mode != "i23d":
        raise ThreeDParamError("TRELLIS.2 当前只支持图生 3D")
    try:
        from trellis2.pipelines import Trellis2ImageTo3DPipeline  # type: ignore
    except Exception as e:
        raise ThreeDEngineMissing(
            "TRELLIS.2 官方包 `trellis2` 未安装；请按 "
            "https://github.com/microsoft/TRELLIS.2 的 README 安装。"
        ) from e
    from PIL import Image
    img = Image.open(p.image_path).convert("RGB")
    pipe = Trellis2ImageTo3DPipeline.from_pretrained(p.model_id)
    pipe.cuda()
    task.progress = 0.2
    result = pipe.run(img)
    return result[0]


def _trellis_text_generate(p: ThreeDParams, task: ThreeDTask):
    if p.mode != "t23d":
        raise ThreeDParamError("TRELLIS-text 只支持文生 3D")
    try:
        from trellis.pipelines import TrellisTextTo3DPipeline  # type: ignore
    except Exception as e:
        raise ThreeDEngineMissing(
            "TRELLIS-text 官方包 `trellis` 未安装；请按 "
            "https://github.com/JeffreyXiang/TRELLIS 的 README 安装。"
        ) from e
    pipe = TrellisTextTo3DPipeline.from_pretrained(p.model_id)
    pipe.cuda()
    task.progress = 0.2
    result = pipe.run(p.prompt)
    return result[0]


def _is_trellis(model_id: str) -> bool:
    return "trellis" in (model_id or "").lower()


def _is_direct3d(model_id: str) -> bool:
    return "direct3d" in (model_id or "").lower()


def _hunyuan3d_generate(p: ThreeDParams, task: ThreeDTask) -> Any:
    """Official Hunyuan3D-2 shape-generation pipeline.

    README: ``from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline``
    and ``pipe(image=...)[0]``. The model repo has no ``model_index.json``;
    the generic Diffusers loader cannot load it.
    """
    if p.mode != "i23d":
        raise ThreeDParamError("Hunyuan3D-2 当前只支持图生 3D")
    try:
        from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline  # type: ignore
    except ImportError as e:
        raise ThreeDEngineMissing(
            "Hunyuan3D-2 需要官方 hy3dgen 代码："
            "git clone https://github.com/Tencent-Hunyuan/Hunyuan3D-2 && "
            "cd Hunyuan3D-2 && pip install -e ."
        ) from e
    try:
        pipe = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(p.model_id)
        out = pipe(image=p.image_path)
        mesh = out[0] if isinstance(out, (list, tuple)) else out
    except Exception as e:  # noqa: BLE001
        raise ThreeDEngineMissing(f"Hunyuan3D-2 推理失败：{e}") from e
    task.progress = 0.9
    return mesh


def _trellis_generate(p: ThreeDParams, task: ThreeDTask) -> Any:
    """Official TRELLIS image/text pipeline from ``trellis.pipelines``.

    Model repo is a folder of checkpoints, not a Diffusers ``model_index``.
    Official README requires ``pip install -e .`` from microsoft/TRELLIS.
    """
    try:
        from trellis.pipelines import TrellisImageTo3DPipeline  # type: ignore
    except ImportError as e:
        raise ThreeDEngineMissing(
            "TRELLIS 需要官方代码：git clone https://github.com/microsoft/TRELLIS "
            "&& cd TRELLIS && . ./setup.sh --new-env && pip install -e ."
        ) from e
    try:
        pipe = TrellisImageTo3DPipeline.from_pretrained(p.model_id)
        with contextlib.suppress(Exception):  # CPU fallback is allowed but slow
            pipe.cuda()
        if p.mode == "i23d":
            from PIL import Image  # noqa: PLC0415
            image = Image.open(p.image_path).convert("RGB")
            out = pipe.run(image, seed=p.seed if p.seed >= 0 else 0)
        else:
            out = pipe.run(p.prompt, seed=p.seed if p.seed >= 0 else 0)
        mesh_list = out.get("mesh") if isinstance(out, dict) else None
        if not mesh_list:
            raise ThreeDEngineMissing("TRELLIS 没有返回 mesh")
        mesh = mesh_list[0]
    except ThreeDError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ThreeDEngineMissing(f"TRELLIS 推理失败：{e}") from e
    task.progress = 0.9
    return mesh


def _direct3d_generate(p: ThreeDParams, task: ThreeDTask) -> Any:
    """Official Direct3D-S2 pipeline from ``direct3d_s2.pipeline``."""
    if p.mode != "i23d":
        raise ThreeDParamError("Direct3D-S2 当前只支持图生 3D")
    try:
        from direct3d_s2.pipeline import Direct3DS2Pipeline  # type: ignore
    except ImportError as e:
        raise ThreeDEngineMissing(
            "Direct3D-S2 需要官方代码：git clone "
            "https://github.com/DreamTechAI/Direct3D-S2 && pip install -e ."
        ) from e
    try:
        pipe = Direct3DS2Pipeline.from_pretrained(
            p.model_id, subfolder="direct3d-s2-v-1-1")
        out = pipe(p.image_path, sdf_resolution=512, remesh=False)
        mesh = out.get("mesh") if isinstance(out, dict) else out
    except Exception as e:  # noqa: BLE001
        raise ThreeDEngineMissing(f"Direct3D-S2 推理失败：{e}") from e
    task.progress = 0.9
    return mesh


def _triposr_generate(p: ThreeDParams, task: ThreeDTask,
                      data_root: Path) -> Any:
    """Run the official TripoSR network on CPU.

    TripoSR loads a 1.6 GB checkpoint. On a 4 GB no-swap box the difference
    between "works" and "OOM" is whether the state dict is copied: we use
    ``mmap=True`` + ``assign=True`` so model parameters share the checkpoint
    pages, and drop the checkpoint handle before the forward pass.
    """
    try:
        import torch  # noqa: PLC0415
    except ImportError as e:
        raise ThreeDEngineMissing("TripoSR 需要 PyTorch：pip install torch") from e
    try:
        import mcubes  # noqa: PLC0415
    except ImportError as e:
        raise ThreeDEngineMissing(
            "TripoSR 需要 PyMCubes 做 marching cubes：pip install PyMCubes"
        ) from e

    # TripoSR's code imports ``torchmcubes`` at module import time. The
    # official CUDA extension refuses to build against a CUDA-enabled torch
    # without a CUDA toolkit, so shim it with the pure-C PyMCubes backend.
    if "torchmcubes" not in sys.modules:
        import types

        def _mc(vol: Any, thresh: float):
            verts, faces = mcubes.marching_cubes(
                vol.detach().cpu().float().numpy(), float(thresh))
            return (torch.from_numpy(verts.copy()).float(),
                    torch.from_numpy(faces.copy()).long())

        shim = types.ModuleType("torchmcubes")
        shim.marching_cubes = _mc  # type: ignore[attr-defined]
        sys.modules["torchmcubes"] = shim

    src = Path(data_root).parent / "third_party" / "TripoSR"
    model_dir = Path(data_root) / "models" / "triposr"
    if not (src / "tsr" / "system.py").is_file():
        raise ThreeDEngineMissing(
            f"TripoSR 源码缺失：{src}（需要官方 VAST-AI-Research/TripoSR 仓库）")
    if not (model_dir / "model.ckpt").is_file():
        raise ThreeDEngineMissing(
            f"TripoSR 权重缺失：{model_dir / 'model.ckpt'}"
            "（可从 stabilityai/TripoSR 下载 model.ckpt 与 config.yaml）")
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))

    from omegaconf import OmegaConf  # noqa: PLC0415
    from PIL import Image  # noqa: PLC0415
    from tsr.system import TSR  # noqa: PLC0415
    from tsr.utils import resize_foreground  # noqa: PLC0415

    img = Image.open(p.image_path).convert("RGBA")
    if p.remove_background:
        try:
            from tsr.utils import remove_background  # noqa: PLC0415
            img = remove_background(img)
        except Exception as e:  # noqa: BLE001
            raise ThreeDEngineMissing(
                "TripoSR 抠图失败（需要 rembg 与 u2net 权重）："
                f"{type(e).__name__}: {e}") from e
    try:
        img = resize_foreground(img, 0.85)
    except Exception as e:  # noqa: BLE001
        raise ThreeDEngineMissing(f"TripoSR 输入图没有有效前景：{e}") from e

    import numpy as np  # noqa: PLC0415
    arr = np.asarray(img).astype(np.float32) / 255.0
    rgb = arr[..., :3] * arr[..., 3:4] + (1.0 - arr[..., 3:4]) * 0.5
    img = Image.fromarray((rgb * 255.0).astype(np.uint8))

    task.progress = 0.2
    task._check_cancel()
    cfg = OmegaConf.load(model_dir / "config.yaml")
    OmegaConf.resolve(cfg)
    model = TSR(cfg).float()
    ckpt = torch.load(
        model_dir / "model.ckpt", map_location="cpu", mmap=True,
        weights_only=True)
    model.load_state_dict(ckpt, assign=True, strict=False)
    del ckpt
    model.eval()
    model.renderer.set_chunk_size(1024)
    task.progress = 0.35
    task._check_cancel()

    try:
        with torch.no_grad():
            scene = model([img], device="cpu")
            task.progress = 0.8
            task._check_cancel()
            # 96 keeps the 96^3 marching-cubes grid + decoder under 4 GB;
            # higher values OOM on this class of machine.
            mesh = model.extract_mesh(
                scene.float(), True, resolution=96)[0]
    finally:
        del model
        import gc  # noqa: PLC0415
        gc.collect()
    return mesh


def _load_pipeline(model_id: str, mode: str) -> Any:
    """Load a 3D generation pipeline, trying known class names.

    Raises :class:`ThreeDEngineMissing` with an actionable message (including
    the exact pip line) when the GPU stack is absent, and with the list of
    class names it tried when diffusers is present but has no matching class.
    """
    _bootstrap_engine_paths()
    try:
        import torch
        if torch is None:  # pragma: no cover — defensive
            raise ImportError("torch resolved to None")
    except ImportError as e:
        raise ThreeDEngineMissing(
            "3D 生成需要先安装推理引擎："
            "pip install torch diffusers transformers accelerate trimesh pillow"
        ) from e

    try:
        from diffusers import DiffusionPipeline
    except ImportError as e:
        raise ThreeDEngineMissing(
            "缺少 diffusers：pip install diffusers transformers accelerate"
        ) from e

    # 3D pipelines are scattered across diffusers releases and across
    # vendor repos (tencent/Hunyuan3D-2 ships its own pipeline module).
    # Try the generic loader first, then known class names.
    candidates = [
        "TripoSRPipeline",
        "Hunyuan3DPipeline",
        "Hunyuan3DDiTPipeline",
        "StableFast3DPipeline",
        "TRELLISImageTo3DPipeline",
        # Diffusers-native 3D families: Shap-E, InstantMesh and MIDI-3D have
        # model_index.json + pipeline classes, unlike the vendor repos above.
        "ShapEPipeline",
        "InstantMeshPipeline",
        "MIDIPipeline",
    ]
    try:
        return DiffusionPipeline.from_pretrained(model_id, trust_remote_code=True)
    except Exception as e:  # noqa: BLE001 — fall through to explicit class lookup
        logging.getLogger("kevrai.three_d").debug(
            "DiffusionPipeline.from_pretrained 未命中，改按类名加载: %s", e)

    import diffusers

    tried: list[str] = []
    for name in candidates:
        cls = getattr(diffusers, name, None)
        if cls is None:
            tried.append(name)
            continue
        try:
            return cls.from_pretrained(model_id, trust_remote_code=True)
        except Exception as e:  # noqa: BLE001
            tried.append(f"{name}({type(e).__name__})")
            continue

    raise ThreeDEngineMissing(
        f"未找到可用于 {model_id} 的 3D pipeline。"
        f"当前 diffusers={getattr(diffusers, '__version__', '?')} 已尝试：{', '.join(tried)}。"
        f"某些模型（如 Hunyuan3D-2、TRELLIS）需要从官方仓库安装配套代码。"
    )


def _generate(pipe: Any, p: ThreeDParams, task: ThreeDTask) -> Any:
    """Run the pipeline and return a mesh-like object.

    Call shapes differ per model family, so we try the common ones in order
    and record progress via the task's step callback.
    """
    total = max(1, p.num_inference_steps)

    def _cb(*_a: Any, **_kw: Any) -> None:
        # diffusers calls back with (pipe, step_index, timestep, callback_kwargs)
        task.step = min(total, task.step + 1)
        task.progress = min(0.95, task.step / total)
        task._check_cancel()

    kwargs: dict[str, Any] = {
        "num_inference_steps": p.num_inference_steps,
        "guidance_scale": p.guidance_scale,
        "callback_on_step_end": _cb,
    }
    if p.mode == "i23d":
        from PIL import Image  # noqa: PLC0415 — lazy, matches the runtime policy

        img = Image.open(p.image_path).convert("RGBA" if p.remove_background else "RGB")
        kwargs["image"] = img
    else:
        kwargs["prompt"] = p.prompt

    # Different families expose different entrypoints / return shapes.
    try:
        out = pipe(**kwargs)
    except TypeError:
        # Some pipelines take the image positionally or use `input_image`.
        alt = dict(kwargs)
        if "image" in alt:
            alt["input_image"] = alt.pop("image")
        out = pipe(**alt)

    # Normalise the return value to "the mesh".
    mesh = getattr(out, "meshes", None)
    if mesh:
        return mesh[0]
    for key in ("mesh", "glb", "obj"):
        val = getattr(out, key, None)
        if val is not None:
            return val
    if isinstance(out, (tuple, list)) and out:
        return out[0]
    return out


def _export_mesh(mesh: Any, out: Path, fmt: str, max_faces: int) -> Path:
    """Write ``mesh`` to ``out`` in the requested format.

    ``trimesh`` handles GLB/OBJ/PLY uniformly when available. Without it we
    fall back to :func:`_write_ply_guess` for PLY-only export, and raise a
    clear error for GLB (a container we will not hand-roll).
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        import trimesh  # noqa: PLC0415
    except ImportError:
        if fmt == "ply":
            return _write_ply_guess(mesh, out, max_faces)
        raise ThreeDEngineMissing(
            f"导出 {fmt.upper()} 需要 trimesh：pip install trimesh（或改用 ply 格式）"
        ) from None

    if not isinstance(mesh, trimesh.Trimesh):
        # Some pipelines hand back (vertices, faces) tuples.
        mesh = _coerce_mesh(trimesh, mesh)

    if max_faces and getattr(mesh, "faces", None) is not None and len(mesh.faces) > max_faces:
        mesh = _decimate(trimesh, mesh, max_faces)

    data = mesh.export(file_type=fmt)
    if isinstance(data, str):
        data = data.encode("utf-8")
    out.write_bytes(data)
    return out


def _coerce_mesh(trimesh: Any, mesh: Any) -> Any:
    """Turn (vertices, faces[, vertex_colors]) tuples into a Trimesh."""
    if isinstance(mesh, (tuple, list)) and len(mesh) >= 2:
        verts, faces = mesh[0], mesh[1]
        colors = mesh[2] if len(mesh) > 2 else None
        return trimesh.Trimesh(
            vertices=verts, faces=faces,
            vertex_colors=colors, process=False,
        )
    # duck-typed mesh（带 .vertices / .faces，与无 trimesh 时的
    # _write_ply_guess 形状支持对齐），避免装不装 trimesh 结果相反。
    if hasattr(mesh, "vertices") and hasattr(mesh, "faces"):
        colors = getattr(mesh, "visual", None) and getattr(
            getattr(mesh, "visual", None), "vertex_colors", None)
        return trimesh.Trimesh(
            vertices=mesh.vertices, faces=mesh.faces,
            vertex_colors=colors, process=False,
        )
    raise ThreeDEngineMissing(
        f"无法把 {type(mesh).__name__} 识别为网格（期望 Trimesh 或 (顶点, 面) 元组）"
    )


def _decimate(trimesh: Any, mesh: Any, max_faces: int) -> Any:
    """Best-effort face reduction; falls back to the original mesh.

    ``trimesh`` only supports simplification via optional backends
    (``quadric``/``open3d``/``pymeshlab``). When none is installed we keep
    the original mesh rather than failing the whole generation — an
    over-detailed mesh is still a usable asset, a failed export is not.
    """
    with contextlib.suppress(Exception):
        simplified = mesh.simplify_quadric_decimation(face_count=max_faces)
        if simplified is not None and len(simplified.faces) <= max_faces:
            return simplified
    return mesh


def _write_ply_guess(mesh: Any, out: Path, max_faces: int) -> Path:
    """Minimal ASCII-PLY writer for the no-trimesh PLY path.

    Handles both Trimesh-like objects and (vertices, faces) tuples. Faces are
    written as triangles; non-triangular faces are dropped rather than
    silently mangled (a wrong index list produces unreadable geometry).
    """
    if hasattr(mesh, "vertices") and hasattr(mesh, "faces"):
        verts = [[float(c) for c in v] for v in mesh.vertices]
        faces = [[int(i) for i in f] for f in mesh.faces]
    elif isinstance(mesh, (tuple, list)) and len(mesh) >= 2:
        verts = [[float(c) for c in v] for v in mesh[0]]
        faces = [[int(i) for i in f] for f in mesh[1]]
    else:
        raise ThreeDEngineMissing(
            f"无法在无 trimesh 的情况下导出 {type(mesh).__name__}"
        )

    tri = [f for f in faces if len(f) == 3]
    if max_faces and len(tri) > max_faces:
        tri = tri[:max_faces]

    lines = [
        "ply",
        "format ascii 1.0",
        f"element vertex {len(verts)}",
        "property float x", "property float y", "property float z",
        f"element face {len(tri)}",
        "property list uchar int vertex_indices",
        "end_header",
    ]
    with out.open("w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
        for v in verts:
            fh.write(f"{v[0]:.6f} {v[1]:.6f} {v[2]:.6f}\n")
        for f in tri:
            fh.write(f"3 {f[0]} {f[1]} {f[2]}\n")
    return out


# ---------------------------------------------------------------------------
# Capabilities
# ---------------------------------------------------------------------------


def _has(module: str) -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def capabilities() -> dict[str, Any]:
    """Report what the 3D runtime can do on this machine.

    Never raises: a missing GPU stack is a legitimate, reportable state.
    """
    _bootstrap_engine_paths()
    torch_ok = _has("torch")
    diffusers_ok = _has("diffusers")
    trimesh_ok = _has("trimesh")
    pil_ok = _has("PIL")
    vendor_ok = {
        "hunyuan3d": _has("hy3dgen"),
        "trellis": _has("trellis"),
        "direct3d_s2": _has("direct3d_s2"),
    }

    gpu_ok = False
    with contextlib.suppress(Exception):
        import torch

        gpu_ok = bool(torch.cuda.is_available())

    # 3D 不只有 Diffusers 一条路：Hunyuan3D / TRELLIS / Direct3D-S2
    # 都有自己的官方包，不能因为没装 diffusers 就把整个 3D 页判死。
    ready = torch_ok and pil_ok and (diffusers_ok or any(vendor_ok.values()))
    missing: list[str] = []
    if not torch_ok:
        missing.append("torch")
    if not pil_ok:
        missing.append("pillow")
    if not diffusers_ok and not any(vendor_ok.values()):
        missing.append("diffusers 或 hy3dgen/trellis/direct3d_s2")
    if not trimesh_ok:
        missing.append("trimesh (仅 GLB 导出需要)")

    return {
        "available": ready,
        "torch": torch_ok,
        "diffusers": diffusers_ok,
        "vendor_backends": vendor_ok,
        "trimesh": trimesh_ok,
        "pil": pil_ok,
        "cuda": gpu_ok,
        "missing": missing,
        "install_hint": (
            "" if ready else
            "pip install torch diffusers transformers accelerate trimesh pillow；"
            "或安装官方 3D 包（hy3dgen / trellis / direct3d_s2）"
        ),
        "presets": {k: {"label": v["label"], "note": v["note"]} for k, v in PRESETS.items()},
        "modes": list(MODES),
        "output_formats": list(OUTPUT_FORMATS),
        "t23d_unsupported_models": list(_T23D_UNSUPPORTED),
        "licenses": MODEL_LICENSES,
        "note": (
            "3D 运行时已接线。TripoSR 门槛最低（6GB，单图约 5 秒，MIT 许可）；"
            "Hunyuan3D-2 / TRELLIS 质量更高但需要 8–16GB 显存，且部分需从官方仓库安装配套代码。"
        ),
    }
