"""LTX-2.5 video generation runtime.

A self-contained task manager for Lightricks LTX-2.5 text-to-video /
image-to-video generation on top of ``diffusers``. It is deliberately
defensive:

* Heavy deps (``torch`` / ``diffusers`` / ``transformers`` / ``imageio``)
  are imported lazily, so the module imports cleanly on a machine without a
  GPU stack (the test suite and the catalog UI do not need torch).
* All user-supplied parameters are validated up-front with explicit bounds;
  invalid input raises :class:`LtxParamError` before any heavy work starts.
* A single-flight task queue (one generation at a time, like the model
  converter) with progress callbacks, cancellation, and status snapshots.
* Output is written to ``<data_root>/outputs/ltx/`` as an MP4 (or a GIF
  fallback when no MP4 writer is available).

The actual pipeline class name varies across diffusers releases, so the
loader tries a list of known class names and reports a clear
:class:`LtxEngineMissing` if none is present.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class LtxError(Exception):
    """Base error for the LTX runtime."""

class LtxParamError(LtxError):
    """Invalid generation parameters."""

class LtxEngineMissing(LtxError):
    """torch / diffusers (or the LTX pipeline class) is not installed."""

class LtxBusyError(LtxError):
    """Another generation task is already running."""

# ---------------------------------------------------------------------------
# Parameter validation
# ---------------------------------------------------------------------------

# Hardware-tuned presets. Each preset clamps resolution / frames / steps to
# something the target VRAM class can actually handle.
# v2.4.1 注：LTX-2.5 官方最低显存要求为 16GB（22B 完整权重）。16GB 以下的
# 档位只能依赖蒸馏/低比特量化权重，属于实验性配置，可能显存不足——note 字段
# 会在 UI 中原样展示，不得夸大为官方支持。
PRESETS: dict[str, dict[str, Any]] = {
    "ultra": {
        "label": "极致质量 (24GB+)",
        "width": 1280, "height": 720, "num_frames": 161,
        "num_inference_steps": 40, "guidance_scale": 3.5, "vram_gb": 24,
        "note": "推荐 24GB 及以上显存",
    },
    "quality": {
        "label": "高质量 (16GB)",
        "width": 1024, "height": 576, "num_frames": 121,
        "num_inference_steps": 30, "guidance_scale": 3.0, "vram_gb": 16,
        "note": "16GB 为官方最低显存要求",
    },
    "balanced": {
        "label": "平衡 (12GB·实验)",
        "width": 768, "height": 432, "num_frames": 97,
        "num_inference_steps": 25, "guidance_scale": 3.0, "vram_gb": 12,
        "quantization": "fp8", "enable_model_cpu_offload": True,
        "enable_vae_tiling": True,
        "note": "低于官方最低 16GB：需蒸馏量化权重，可能显存不足",
    },
    "speed": {
        "label": "速度优先 (8GB·实验)",
        "width": 512, "height": 320, "num_frames": 65,
        "num_inference_steps": 20, "guidance_scale": 2.5, "vram_gb": 8,
        "quantization": "fp8", "enable_model_cpu_offload": True,
        "enable_vae_tiling": True,
        "note": "低于官方最低 16GB：需蒸馏量化权重，可能显存不足",
    },
    "draft": {
        "label": "草稿 (4GB·实验)",
        "width": 384, "height": 256, "num_frames": 33,
        "num_inference_steps": 12, "guidance_scale": 2.0, "vram_gb": 4,
        "quantization": "fp8", "enable_model_cpu_offload": True,
        "enable_vae_tiling": True,
        "note": "低于官方最低 16GB：需蒸馏量化权重，可能显存不足",
    },
}

# LTX requires (frames - 1) divisible by 8 (temporal VAE compression).
# 1025 frames covers LTX-2.5's 20s ceiling at 50fps while keeping the
# existing 8k+1 rule.  Per-model duration guidance is advisory, not a hard
# rejection, so users may deliberately run longer/out-of-spec clips.
MAX_FRAMES = 1025

def _normalize_frames(n: Any) -> int:
    n = _as_strict_int(n, "num_frames")
    if n < 9:
        raise LtxParamError("num_frames must be >= 9")
    if n > MAX_FRAMES:
        raise LtxParamError(f"num_frames must be <= {MAX_FRAMES}")
    # Round to 8k+1
    return ((n - 1) // 8) * 8 + 1


def _validate_dim(name: str, v: Any, *, lo: int, hi: int, mod: int = 32) -> int:
    v = _as_strict_int(v, name)
    if v < lo or v > hi:
        raise LtxParamError(f"{name} must be between {lo} and {hi}, got {v}")
    if v % mod != 0:
        # auto-round to nearest multiple of mod rather than rejecting
        v = max(lo, min(hi, round(v / mod) * mod))
    return int(v)


def _as_strict_int(v: Any, name: str) -> int:
    """Reject bools and non-integral floats; accept ints and integer-valued floats."""
    if isinstance(v, bool):
        raise LtxParamError(f"{name} must be an integer, got bool")
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if not v.is_integer():
            raise LtxParamError(f"{name} must be an integer, got {v}")
        return int(v)
    try:
        return int(v)
    except (TypeError, ValueError):
        raise LtxParamError(f"{name} must be an integer, got {v!r}") from None


PROMPT_OPTIONAL_MODELS = {
    "Wan-AI/Wan2.2-S2V-14B",
    "Wan-AI/Wan2.2-Animate-14B-Diffusers",
    "Wan-AI/Wan2.2-Animate-2-14B",
}

PROMPT_NONE_MODELS = {
    "stabilityai/stable-video-diffusion-img2vid-xt",
    "Jingya/tiny-stable-video-diffusion-img2vid",
}


@dataclass
class LtxParams:
    mode: str = "t2v"                  # t2v | i2v
    prompt: str = ""
    negative_prompt: str = ""  # 默认无负面提示词（用户偏好：不内置）
    model_id: str = "Lightricks/LTX-2.5"
    preset: str = "balanced"
    width: int = 768
    height: int = 432
    num_frames: int = 97
    num_inference_steps: int = 25
    guidance_scale: float = 3.0
    seed: int = -1                     # -1 = random
    image_path: str = ""               # required for i2v
    audio_path: str = ""               # required by audio-driven models
    video_path: str = ""               # required by video-driven models
    strength: float = 0.85             # i2v only
    fps: int = 24
    output_format: str = "mp4"         # mp4 | gif
    enable_vae_slicing: bool = True
    enable_vae_tiling: bool = False
    enable_model_cpu_offload: bool = False
    quantization: str = "none"         # none | fp8 | fp8-cast
    use_distilled: bool = False        # 蒸馏权重：步数/CFG 由调用方显式给出

    def validate(self) -> None:
        if self.mode not in ("t2v", "i2v"):
            raise LtxParamError(f"mode must be t2v or i2v, got {self.mode!r}")
        prompt_optional = (
            self.model_id in PROMPT_OPTIONAL_MODELS
            or self.model_id in PROMPT_NONE_MODELS
            or bool(self.audio_path)
        )
        if not prompt_optional and (not self.prompt or not self.prompt.strip()):
            raise LtxParamError("prompt must not be empty")
        if len(self.prompt) > 2000:
            raise LtxParamError("prompt too long (max 2000 chars)")
        if len(self.negative_prompt) > 2000:
            raise LtxParamError("negative_prompt too long (max 2000 chars)")
        if self.preset not in PRESETS:
            raise LtxParamError(f"unknown preset: {self.preset!r}")
        self.width = _validate_dim("width", self.width, lo=256, hi=1920)
        self.height = _validate_dim("height", self.height, lo=256, hi=1080)
        self.num_frames = _normalize_frames(self.num_frames)
        self.num_inference_steps = _as_strict_int(self.num_inference_steps, "num_inference_steps")
        if not (1 <= self.num_inference_steps <= 100):
            raise LtxParamError("num_inference_steps must be 1..100")
        if not (0.1 <= float(self.guidance_scale) <= 20.0):
            raise LtxParamError("guidance_scale must be 0.1..20")
        self.seed = _as_strict_int(self.seed, "seed")
        if not (-1 <= self.seed <= 2**31 - 1):
            raise LtxParamError("seed out of range")
        self.fps = _as_strict_int(self.fps, "fps")
        if not (1 <= self.fps <= 60):
            raise LtxParamError("fps must be 1..60")
        if self.output_format not in ("mp4", "gif"):
            raise LtxParamError("output_format must be mp4 or gif")
        if self.quantization not in ("none", "fp8", "fp8-cast"):
            raise LtxParamError(
                "quantization must be none, fp8 or fp8-cast")
        if not (0.1 <= float(self.strength) <= 1.0):
            raise LtxParamError("strength must be 0.1..1.0")
        if self.mode == "i2v":
            if not self.image_path:
                raise LtxParamError("image_path is required for i2v mode")
            if not Path(self.image_path).expanduser().is_file():
                raise LtxParamError(f"image not found: {self.image_path}")
        if self.audio_path and not Path(self.audio_path).expanduser().is_file():
            raise LtxParamError(f"audio not found: {self.audio_path}")
        if self.video_path and not Path(self.video_path).expanduser().is_file():
            raise LtxParamError(f"video not found: {self.video_path}")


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


@dataclass
class LtxTask:
    id: str
    params: LtxParams
    state: TaskState = TaskState.QUEUED
    progress: float = 0.0          # 0..1
    step: int = 0
    total_steps: int = 0
    created_at: float = field(default_factory=time.time)
    started_at: float = 0.0
    finished_at: float = 0.0
    output_path: str = ""
    error: str = ""
    elapsed_s: float = 0.0
    seed_used: int = -1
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
            "mode": self.params.mode,
            "prompt": self.params.prompt,
            "preset": self.params.preset,
            "width": self.params.width,
            "height": self.params.height,
            "num_frames": self.params.num_frames,
            "fps": self.params.fps,
        }

    def request_cancel(self) -> None:
        self._cancel.set()


# ---------------------------------------------------------------------------
# Manager
# ---------------------------------------------------------------------------

class LtxManager:
    """Single-flight LTX-2.5 generation manager."""

    # In-memory task history is bounded: a desktop app may run generations for
    # days, and every task object (params + snapshot data) must not leak.
    _MAX_TASKS = 100

    def __init__(self, output_root: Path) -> None:
        self.output_root = Path(output_root)
        self.output_root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._tasks: dict[str, LtxTask] = {}
        self._active: str | None = None
        self._thread: threading.Thread | None = None

    # --- queries ---

    def get(self, task_id: str) -> LtxTask | None:
        return self._tasks.get(task_id)

    def list_tasks(self) -> list[dict[str, Any]]:
        return [t.snapshot() for t in sorted(
            self._tasks.values(), key=lambda x: x.created_at, reverse=True
        )]

    def active(self) -> dict[str, Any] | None:
        t = self._tasks.get(self._active) if self._active else None
        return t.snapshot() if t else None

    # --- mutations ---

    def start(self, params: LtxParams) -> LtxTask:
        params.validate()
        with self._lock:
            if self._active and self._tasks.get(self._active) and \
                    self._tasks[self._active].state in (TaskState.QUEUED, TaskState.LOADING, TaskState.RUNNING):
                raise LtxBusyError("another LTX generation is already running")
            tid = uuid.uuid4().hex[:12]
            task = LtxTask(id=tid, params=params, total_steps=params.num_inference_steps)
            self._tasks[tid] = task
            self._active = tid
            self._prune_tasks()
            self._thread = threading.Thread(
                target=self._run_safe, args=(task,), daemon=True, name=f"ltx-{tid}"
            )
            self._thread.start()
            return task

    def _prune_tasks(self) -> None:
        """Drop the oldest *terminal* tasks once history exceeds the cap.

        Called under ``self._lock``. Never removes the active task or any task
        still in a non-terminal state.
        """
        if len(self._tasks) <= self._MAX_TASKS:
            return
        terminal = sorted(
            (t for t in self._tasks.values()
             if t.state not in (TaskState.QUEUED, TaskState.LOADING, TaskState.RUNNING)),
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

    def _run_safe(self, task: LtxTask) -> None:
        try:
            self._run(task)
        except _Cancelled:
            # Raised inside diffusers' step-end callback when the user cancels
            # mid-generation. It must surface as CANCELLED, not FAILED.
            task.state = TaskState.CANCELLED
            task.error = ""
            task.finished_at = time.time()
            task.elapsed_s = max(0.0, task.finished_at - task.started_at)
        except Exception as e:  # noqa: BLE001
            # v4.11.0: 取消优先于失败。用户点了取消之后，底层加载/推理很可能
            # 因为中断而抛异常——那是取消的后果，不该报成 FAILED。
            if task._cancel.is_set():
                task.state = TaskState.CANCELLED
                task.error = ""
            else:
                task.state = TaskState.FAILED
                task.error = f"{type(e).__name__}: {e}"
            task.finished_at = time.time()
            task.elapsed_s = max(0.0, task.finished_at - task.started_at)
        finally:
            with self._lock:
                if self._active == task.id:
                    self._active = None

    def _run(self, task: LtxTask) -> None:
        p = task.params
        task.started_at = time.time()
        task.state = TaskState.LOADING

        # Seed resolution
        import random
        if p.seed < 0:
            task.seed_used = random.randint(0, 2**31 - 1)  # noqa: S311 — non-crypto seed
        else:
            task.seed_used = int(p.seed)

        # Offline preview engine: produces a real MP4/GIF without any model.
        if p.model_id == "kevrai/preview-video":
            from . import preview_engine
            task.state = TaskState.RUNNING
            task.progress = 0.2
            stem = f"ltx25_{task.id}_{int(task.started_at)}"
            out = self.output_root / f"{stem}.{'mp4' if p.output_format == 'mp4' else 'gif'}"
            written = preview_engine.write_video(
                p.prompt, out, width=p.width, height=p.height,
                num_frames=p.num_frames, fps=p.fps, seed=task.seed_used,
                image_path=p.image_path if p.mode == "i2v" else "",
            )
            task.output_path = str(written)
            task.progress = 1.0
            task.state = TaskState.DONE
            task.finished_at = time.time()
            task.elapsed_s = max(0.0, task.finished_at - task.started_at)
            return

        pipe = _load_pipeline(p.model_id, p.mode, task)
        if task._cancel.is_set():
            task.state = TaskState.CANCELLED
            task.finished_at = time.time()
            task.elapsed_s = max(0.0, task.finished_at - task.started_at)
            return

        task.state = TaskState.RUNNING
        frames = _generate(pipe, p, task)
        if task._cancel.is_set():
            task.state = TaskState.CANCELLED
            task.finished_at = time.time()
            task.elapsed_s = max(0.0, task.finished_at - task.started_at)
            return

        task.state = TaskState.SAVING
        out = self._write_output(task, frames)
        task.output_path = str(out)
        task.progress = 1.0
        task.state = TaskState.DONE
        task.finished_at = time.time()
        task.elapsed_s = max(0.0, task.finished_at - task.started_at)

    def _write_output(self, task: LtxTask, frames: Any) -> Path:
        p = task.params
        stem = f"ltx25_{task.id}_{int(task.started_at)}"
        ext = "mp4" if p.output_format == "mp4" else "gif"
        out = self.output_root / f"{stem}.{ext}"
        written = _write_video(frames, out, fps=p.fps, fmt=p.output_format)
        # Reproducibility snapshot: a rendered clip is only useful for a
        # content pipeline if the seed, preset, model and memory switches can
        # be replayed.  The JSON sits next to the clip with the same stem.
        try:
            snapshot = {
                "output": written.name,
                "seed_used": getattr(task, "seed_used", p.seed),
                "params": asdict(p),
            }
            (self.output_root / f"{stem}.json").write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except (OSError, TypeError):
            # The clip is the deliverable; a failed sidecar must not turn a
            # finished render into an error.
            pass
        return written


# ---------------------------------------------------------------------------
# Heavy-lifting helpers (lazy imports)
# ---------------------------------------------------------------------------

def _load_pipeline(model_id: str, mode: str, task: LtxTask) -> Any:
    """Load the LTX-2.5 diffusers pipeline. Tries known class names."""
    try:
        import diffusers  # noqa: F401  — presence check only
        import torch  # noqa: F401  — imported for its side effect (native libs)
    except ImportError as e:
        raise LtxEngineMissing(
            "LTX-2.5 需要先安装推理引擎：pip install torch diffusers transformers accelerate imageio imageio-ffmpeg"
        ) from e

    # Fail fast when the weights are not on disk. `from_pretrained(repo_id)`
    # otherwise performs a network HEAD/GET that can hang for minutes, leaving
    # the task stuck in LOADING and making a missing download look like a
    # broken engine. The market's "download" button is the intended path.
    local = Path(model_id).expanduser()
    if not local.is_dir() and os.environ.get("KEVRAI_ALLOW_REMOTE_MODELS") != "1":
        cached = None
        try:
            from huggingface_hub import try_to_load_from_cache
            cached = try_to_load_from_cache(
                repo_id=model_id, filename="model_index.json"
            )
        except Exception:  # noqa: BLE001
            cached = None
        if not isinstance(cached, str):
            raise LtxEngineMissing(
                f"LTX 模型 {model_id} 未下载到本地：请先在模型市场下载，"
                "或把 model_id 指向本地目录"
            )
    source: str = str(local) if local.is_dir() else model_id

    # LTX-2.5 ships under different class names across diffusers versions.
    t2v_classes = [
        "LTX2VideoPipeline", "LTXVideoPipeline", "LTXPipeline",
        # 其他 diffusers 视频模型：Wan / HunyuanVideo / CogVideoX / Mochi / Open-Sora
        "WanPipeline", "HunyuanVideoPipeline", "CogVideoXPipeline",
        "MochiPipeline", "OpenSoraPipeline",
    ]
    i2v_classes = [
        "LTX2ImageToVideoPipeline", "LTXImageToVideoPipeline",
        "StableVideoDiffusionPipeline", "WanImageToVideoPipeline",
        "CogVideoXImageToVideoPipeline", "HunyuanVideoImageToVideoPipeline",
    ]
    names = i2v_classes if mode == "i2v" else t2v_classes

    last_err: Exception | None = None
    pipe = None
    for cls_name in names:
        try:
            cls = getattr(diffusers, cls_name, None)
            if cls is None:
                continue
            pipe = cls.from_pretrained(source, torch_dtype=_autocast_dtype())
            break
        except Exception as e:  # noqa: BLE001
            last_err = e
            continue
    if pipe is None:
        # Fall back to DiffusionPipeline auto-detection.
        try:
            from diffusers import DiffusionPipeline
            pipe = DiffusionPipeline.from_pretrained(source, torch_dtype=_autocast_dtype())
        except Exception as e:  # noqa: BLE001
            raise LtxEngineMissing(
                f"无法加载 LTX-2.5 管线（尝试了 {names}）：{last_err or e}"
            ) from e

    _optimize_pipe(pipe, task.params)
    return pipe


def _autocast_dtype() -> Any:
    import torch
    if torch.cuda.is_available():
        return torch.float16
    return torch.float32


def _enable_fp8(pipe: Any, quantization: str) -> bool:
    """Best-effort FP8 layerwise casting across diffusers versions."""
    if quantization not in ("fp8", "fp8-cast"):
        return False
    try:
        import torch
    except Exception:  # noqa: BLE001
        return False
    targets = [pipe, getattr(pipe, "transformer", None)]
    for target in targets:
        if target is None:
            continue
        fn = getattr(target, "enable_layerwise_casting", None)
        if not callable(fn):
            continue
        try:
            fn(storage_dtype=torch.float8_e4m3fn,
               compute_dtype=torch.bfloat16)
            return True
        except TypeError:
            try:
                fn(storage_dtype=torch.float8_e4m3fn)
                return True
            except Exception:  # noqa: BLE001, S112 - older diffusers
                continue
        except Exception:  # noqa: BLE001, S112 - unsupported pipeline
            continue
    return False


def _optimize_pipe(pipe: Any, p: LtxParams) -> None:
    """Apply memory optimizations based on settings."""
    if p.quantization != "none":
        applied = _enable_fp8(pipe, p.quantization)
        if not applied:
            # Do not pretend: the caller keeps the unquantized weights, and the
            # preset note already warns that sub-16GB is experimental.
            import logging

            logging.getLogger("kevrai.ltx").warning(
                "FP8 layerwise casting is not supported by this pipeline; "
                "continuing with the original dtype"
            )
    with contextlib.suppress(Exception):  # BLE001 — pipeline memory tweaks are best-effort
        if p.enable_model_cpu_offload:
            pipe.enable_model_cpu_offload()
        if p.enable_vae_slicing and hasattr(pipe, "enable_vae_slicing"):
            pipe.enable_vae_slicing()
        if p.enable_vae_tiling and hasattr(pipe, "enable_vae_tiling"):
            pipe.enable_vae_tiling()
        if hasattr(pipe, "enable_attention_slicing"):
            pipe.enable_attention_slicing()


def _generate(pipe: Any, p: LtxParams, task: LtxTask) -> Any:
    """Run the pipeline, updating progress on each step."""
    import torch

    def _callback(pipe_obj, step: int, _ts, kwargs):
        task.step = int(step) + 1
        task.progress = min(0.99, (step + 1) / max(1, p.num_inference_steps))
        if task._cancel.is_set():
            raise _Cancelled()
        return kwargs

    generator = torch.Generator(device="cuda" if torch.cuda.is_available() else "cpu")
    generator = generator.manual_seed(task.seed_used)

    call_kwargs: dict[str, Any] = dict(
        prompt=p.prompt,
        negative_prompt=p.negative_prompt or None,
        width=p.width,
        height=p.height,
        num_frames=p.num_frames,
        num_inference_steps=p.num_inference_steps,
        # Distilled LTX checkpoints are trained without classifier-free
        # guidance; keeping the user's CFG would double the denoising cost and
        # usually oversaturate the result.
        guidance_scale=(1.0 if p.use_distilled else p.guidance_scale),
        generator=generator,
        callback_on_step_end=_callback,
    )

    if p.mode == "i2v":
        from diffusers.utils import load_image
        image = load_image(p.image_path).resize((p.width, p.height))
        call_kwargs["image"] = image
        call_kwargs["strength"] = p.strength
    if p.audio_path:
        call_kwargs["audio"] = p.audio_path
        call_kwargs["audio_path"] = p.audio_path
    if p.video_path:
        call_kwargs["video"] = p.video_path
        call_kwargs["video_path"] = p.video_path

    # 不同视频管线参数名不一致（SVD 没有 prompt/guidance，AnimateDiff 用
    # video_length，部分管线不支持 callback）。按 __call__ 签名过滤，避免
    # 一个模型能加载、一调用就 TypeError。
    import inspect
    try:
        accepted = set(inspect.signature(pipe.__call__).parameters)
    except (TypeError, ValueError):
        accepted = set()
    if accepted:
        if "num_frames" not in accepted and "video_length" in accepted:
            call_kwargs["video_length"] = call_kwargs.pop("num_frames")
        call_kwargs = {k: v for k, v in call_kwargs.items()
                       if k in accepted or k in ("generator",)}

    result = pipe(**call_kwargs)
    frames = getattr(result, "frames", None)
    if frames is None:
        # Some pipelines return a tuple/list
        frames = result[0] if isinstance(result, (list, tuple)) else result
    # Normalize to a list of numpy frames
    if hasattr(frames, "cpu"):
        frames = frames.cpu().numpy()
    if isinstance(frames, list) and frames and hasattr(frames[0], "cpu"):
        frames = [f.cpu().numpy() for f in frames]
    return frames


class _Cancelled(Exception):
    """Raised inside the step callback to abort generation."""

def _write_video(frames: Any, out: Path, *, fps: int, fmt: str) -> Path:
    """Write frames to MP4 (imageio-ffmpeg) or GIF. Returns the path that
    was actually written (may differ from ``out`` when the MP4 writer is
    unavailable and a GIF fallback file is produced)."""
    try:
        import imageio
    except ImportError as e:
        raise LtxEngineMissing("写出视频需要 imageio/imageio-ffmpeg") from e

    # Normalize frames to a list of HxWx3 uint8 arrays
    arr = list(frames)
    if arr and hasattr(arr[0], "astype"):
        arr = [f for f in arr]
    if arr and getattr(arr[0], "dtype", None) is not None and arr[0].dtype != "uint8":
        # numpy is only needed to rescale non-uint8 frames; keep it lazy so
        # plain GIF writing works without numpy installed.
        try:
            import numpy as np
        except ImportError as e:
            raise LtxEngineMissing("归一化非 uint8 帧需要 numpy") from e
        arr = [(np.clip(f, 0, 1) * 255).astype("uint8") if float(f.max()) <= 1.0
               else f.astype("uint8") for f in arr]

    out.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "gif":
        imageio.mimsave(str(out), arr, fps=fps, loop=0)
        return out
    try:
        writer = imageio.get_writer(str(out), fps=fps, codec="libx264",
                                    quality=8, macro_block_size=1)
        for f in arr:
            writer.append_data(f)
        writer.close()
        return out
    except Exception:  # noqa: BLE001
        # ffmpeg unavailable — fall back to mp4v via imageio-ffmpeg or gif
        try:
            writer = imageio.get_writer(str(out), fps=fps)
            for f in arr:
                writer.append_data(f)
            writer.close()
            return out
        except Exception:
            # The partial/untouched .mp4 would otherwise be recorded as the
            # task output; remove it and write a .gif next to it.
            with contextlib.suppress(FileNotFoundError):
                out.unlink()
            gif_out = out.with_suffix(".gif")
            imageio.mimsave(str(gif_out), arr, fps=fps, loop=0)
            return gif_out


# ---------------------------------------------------------------------------
# Per-model duration guidance.  Soft limits only: the UI shows a warning and
# asks for confirmation, but never prevents a deliberate longer generation.
# ---------------------------------------------------------------------------
DURATION_HINTS: dict[str, dict[str, Any]] = {
    "Lightricks/LTX-2.5": {"recommended_max": 20, "source": "LTX 官方文档：单次生成最长 20 秒"},
    "Lightricks/LTX-Video": {"recommended_max": 6, "source": "LTX-Video 官方示例：161 帧 @24fps"},
    "Wan-AI/Wan2.2-T2V-A14B-Diffusers": {"recommended_max": 5, "source": "Wan 2.2 官方 API：固定 5 秒"},
    "Wan-AI/Wan2.2-I2V-A14B-Diffusers": {"recommended_max": 5, "source": "Wan 2.2 官方 API：固定 5 秒"},
    "tencent/HunyuanVideo": {"recommended_max": 5, "source": "HunyuanVideo 官方模型卡：5s"},
    "zai-org/CogVideoX-5b": {"recommended_max": 6, "source": "CogVideoX 官方模型卡：6 秒"},
    "genmo/mochi-1-preview": {"recommended_max": 3, "source": "Mochi 1 官方示例：84 帧 @30fps"},
    "stabilityai/stable-video-diffusion-img2vid-xt": {"recommended_max": 4, "source": "SVD 官方模型卡：生成视频不超过 4 秒"},
    "Jingya/tiny-stable-video-diffusion-img2vid": {"recommended_max": 4, "source": "SVD 官方模型卡：生成视频不超过 4 秒"},
}

# ---------------------------------------------------------------------------
# Capabilities descriptor (served to the UI)
# ---------------------------------------------------------------------------

def capabilities(installed_ids: list[str] | None = None) -> dict[str, Any]:
    """Return a JSON-serializable descriptor of video-generation capabilities.

    ``installed_ids`` is the set of locally downloaded video model repos. When
    provided, models that are not on disk are removed from the selector; the
    built-in lightweight preview stays available because it ships with the app.
    Passing ``None`` keeps the full catalog for tests/diagnostics.
    """
    engine_ready = False
    engine_error = ""
    cuda = False
    try:
        import diffusers  # noqa: F401  — presence check only
        import torch
        engine_ready = True
        cuda = bool(torch.cuda.is_available())
    except ImportError as e:
        engine_error = str(e)
    models: list[dict[str, Any]] = [
            {"id": "Lightricks/LTX-2.5", "label": "LTX-2.5（官方，质量最高）", "modes": ["t2v", "i2v"],
             "capability": {"prompt": "required", "negative": True, "image": {"required": False, "role": "first_frame"}}},
            {"id": "Lightricks/LTX-Video", "label": "LTX-Video 0.9（更省显存）", "modes": ["t2v", "i2v"],
             "capability": {"prompt": "required", "negative": True, "image": {"required": False, "role": "first_frame"}}},
            {"id": "Wan-AI/Wan2.2-T2V-A14B-Diffusers", "label": "Wan 2.2 T2V（阿里）", "modes": ["t2v"],
             "capability": {"prompt": "required", "negative": True, "image": None}},
            {"id": "Wan-AI/Wan2.2-I2V-A14B-Diffusers", "label": "Wan 2.2 I2V（阿里）", "modes": ["i2v"],
             "capability": {"prompt": "optional", "negative": True, "image": {"required": True, "role": "first_frame"}}},
            {"id": "tencent/HunyuanVideo", "label": "HunyuanVideo（腾讯）", "modes": ["t2v"],
             "capability": {"prompt": "required", "negative": True, "image": None}},
            {"id": "zai-org/CogVideoX-5b", "label": "CogVideoX 5B（智谱）", "modes": ["t2v"],
             "capability": {"prompt": "required", "negative": True, "image": None}},
            {"id": "genmo/mochi-1-preview", "label": "Mochi 1（Genmo）", "modes": ["t2v"],
             "capability": {"prompt": "required", "negative": True, "image": None}},
            {"id": "stabilityai/stable-video-diffusion-img2vid-xt", "label": "SVD XT（Stability）", "modes": ["i2v"],
             "capability": {"prompt": "none", "negative": False, "image": {"required": True, "role": "first_frame"}}},
            {"id": "Jingya/tiny-stable-video-diffusion-img2vid", "label": "Tiny SVD（CPU 验证用小模型）", "modes": ["i2v"],
             "capability": {"prompt": "none", "negative": False, "image": {"required": True, "role": "first_frame"}}},
            {"id": "kevrai/preview-video", "label": "轻量预览（离线，非 AI）", "modes": ["t2v", "i2v"],
             "capability": {"prompt": "required", "negative": False, "image": {"required": False, "role": "first_frame"}}},
        ]
    if installed_ids is not None:
        allowed = {str(x) for x in installed_ids if x}
        allowed.add("kevrai/preview-video")
        models = [m for m in models if m["id"] in allowed]
    default_model = models[0]["id"] if models else "kevrai/preview-video"
    for item in models:
        hint = DURATION_HINTS.get(item["id"])
        if hint:
            item["capability"]["duration"] = {
                "unit": "seconds",
                "recommended_max": hint["recommended_max"],
                "source": hint["source"],
                "confidence": "official",
                "enforced": False,
            }
    return {
        "model": default_model,
        "models": models,
        "engine_ready": engine_ready,
        "engine_error": engine_error,
        "cuda_available": cuda,
        "modes": [
            {"id": "t2v", "label": "文生视频 (Text-to-Video)"},
            {"id": "i2v", "label": "图生视频 (Image-to-Video)"},
        ],
        "presets": [
            {"id": k, **{kk: vv for kk, vv in v.items()}} for k, v in PRESETS.items()
        ],
        "limits": {
            "width": [256, 1920], "height": [256, 1080],
            "num_frames": [9, 1025], "num_inference_steps": [1, 100],
            "guidance_scale": [0.1, 20.0], "fps": [1, 60],
            "strength": [0.1, 1.0],
        },
        "outputs_dir": "",  # filled by the API layer
        "install_hint": "pip install torch diffusers transformers accelerate imageio imageio-ffmpeg",
    }
