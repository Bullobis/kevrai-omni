"""Tests for the LTX-2.5 runtime (app.ltx_runtime).

These tests cover parameter validation, preset resolution, task lifecycle,
cancellation, and the capabilities descriptor — all without requiring
torch/diffusers or a GPU. The actual heavy pipeline is exercised only when
the engine is installed (skipped otherwise).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.ltx_runtime import (  # noqa: E402
    PRESETS,
    LtxBusyError,
    LtxManager,
    LtxParamError,
    LtxParams,
    TaskState,
    capabilities,
)

# ---------- parameter validation ----------

def _make_params(**kw):
    base = dict(prompt="a cat playing piano on the moon, cinematic")
    base.update(kw)
    return LtxParams(**base)


def test_default_params_valid():
    p = _make_params()
    p.validate()  # should not raise
    assert p.preset == "balanced"
    # frames normalized to 8k+1
    assert (p.num_frames - 1) % 8 == 0


def test_empty_prompt_rejected():
    with pytest.raises(LtxParamError):
        _make_params(prompt="   ").validate()


def test_prompt_too_long():
    with pytest.raises(LtxParamError):
        _make_params(prompt="x" * 2001).validate()


def test_invalid_mode():
    with pytest.raises(LtxParamError):
        _make_params(mode="x2v").validate()


def test_invalid_preset():
    with pytest.raises(LtxParamError):
        _make_params(preset="mega").validate()


def test_dimensions_rounded_to_multiple_of_32():
    p = _make_params(width=770, height=430)
    p.validate()
    assert p.width % 32 == 0
    assert p.height % 32 == 0


def test_dimensions_bounds():
    with pytest.raises(LtxParamError):
        _make_params(width=10).validate()
    with pytest.raises(LtxParamError):
        _make_params(width=99999).validate()


def test_frames_bounds():
    with pytest.raises(LtxParamError):
        _make_params(num_frames=1).validate()
    with pytest.raises(LtxParamError):
        _make_params(num_frames=2000).validate()
    # 1025 frames is the 20s ceiling at 50fps; it must be accepted.
    p = _make_params(num_frames=1025)
    p.validate()
    assert p.num_frames == 1025


def test_frames_normalized_to_8k_plus_1():
    p = _make_params(num_frames=100)
    p.validate()
    assert p.num_frames == 97  # (100-1)//8*8+1


def test_steps_bounds():
    with pytest.raises(LtxParamError):
        _make_params(num_inference_steps=0).validate()
    with pytest.raises(LtxParamError):
        _make_params(num_inference_steps=200).validate()


def test_guidance_bounds():
    with pytest.raises(LtxParamError):
        _make_params(guidance_scale=0).validate()
    with pytest.raises(LtxParamError):
        _make_params(guidance_scale=99).validate()


def test_i2v_requires_image():
    with pytest.raises(LtxParamError):
        _make_params(mode="i2v").validate()


def test_i2v_missing_image_file(tmp_path):
    missing = tmp_path / "nope.png"
    with pytest.raises(LtxParamError):
        _make_params(mode="i2v", image_path=str(missing)).validate()


def test_i2v_with_image_ok(tmp_path):
    img = tmp_path / "ref.png"
    img.write_bytes(b"\x89PNG\r\n")
    p = _make_params(mode="i2v", image_path=str(img))
    p.validate()
    assert p.mode == "i2v"


def test_seed_bounds():
    with pytest.raises(LtxParamError):
        _make_params(seed=-(2**32)).validate()


def test_strength_bounds():
    with pytest.raises(LtxParamError):
        _make_params(strength=0).validate()
    with pytest.raises(LtxParamError):
        _make_params(strength=2).validate()


def test_output_format():
    with pytest.raises(LtxParamError):
        _make_params(output_format="avi").validate()
    p = _make_params(output_format="gif")
    p.validate()


# ---------- presets ----------

def test_all_presets_valid():
    for pid, preset in PRESETS.items():
        p = LtxParams(
            prompt="test", preset=pid,
            width=preset["width"], height=preset["height"],
            num_frames=preset["num_frames"],
            num_inference_steps=preset["num_inference_steps"],
            guidance_scale=preset["guidance_scale"],
        )
        p.validate()


# ---------- capabilities ----------

def test_capabilities_descriptor():
    cap = capabilities()
    assert cap["model"] == "Lightricks/LTX-2.5"
    assert "t2v" in [m["id"] for m in cap["modes"]]
    assert "i2v" in [m["id"] for m in cap["modes"]]
    assert isinstance(cap["engine_ready"], bool)
    assert "balanced" in [p["id"] for p in cap["presets"]]
    assert "limits" in cap


# ---------- task lifecycle (without torch: fails fast at LOADING) ----------

def test_manager_starts_task_and_reports_failure_without_engine(tmp_path):
    mgr = LtxManager(tmp_path / "out")
    task = mgr.start(_make_params())
    assert task.state in (TaskState.QUEUED, TaskState.LOADING, TaskState.FAILED)
    # Wait for the worker to finish (it should fail fast if torch is missing)
    deadline = time.time() + 30
    while time.time() < deadline:
        snap = mgr.get(task.id)
        if snap.state in (TaskState.DONE, TaskState.FAILED, TaskState.CANCELLED):
            break
        time.sleep(0.1)
    snap = mgr.get(task.id)
    # If torch/diffusers are not installed, we expect FAILED with LtxEngineMissing
    # semantics in the error message. If they ARE installed, the pipeline load
    # may fail for other reasons (no model weights), but the task must still
    # reach a terminal state without crashing the manager.
    assert snap.state in (TaskState.DONE, TaskState.FAILED, TaskState.CANCELLED)
    if snap.state == TaskState.FAILED:
        assert snap.error  # error message populated


def test_manager_single_flight(tmp_path, monkeypatch):
    """A second start while one task is still active must raise LtxBusyError.

    The first revision of this test called start() twice back-to-back and
    expected the busy error, which made it timing-dependent: the worker runs on
    a daemon thread, and on a fast machine it could reach a terminal state
    before the second start() was evaluated.  _run_safe clears _active in its
    finally block, so once the worker finished the second start was legitimately
    allowed — the assertion then failed with "DID NOT RAISE" on CI while passing
    locally.  That is a flaw in the test, not in the manager: the manager's
    contract is "at most one *active* task", not "at most one task ever".

    Pin the worker inside _run with an event so the busy state is guaranteed to
    still hold when the second start() runs, then release it.
    """
    import threading

    entered = threading.Event()
    release = threading.Event()

    real_run = LtxManager._run

    def blocked_run(self, task):
        entered.set()
        # Hold the task in RUNNING until the test allows it to finish.
        release.wait(timeout=10)
        return real_run(self, task)

    monkeypatch.setattr(LtxManager, "_run", blocked_run)

    mgr = LtxManager(tmp_path / "out")
    try:
        first = mgr.start(_make_params())
        # Wait until the worker has actually entered _run, so _active is set
        # and the task is in a non-terminal state.
        assert entered.wait(timeout=10), "worker never started"

        with pytest.raises(LtxBusyError):
            mgr.start(_make_params(prompt="second"))

        # The first task is still the active one — the rejected start must not
        # have displaced it.
        assert mgr.get(first.id) is not None
        assert mgr.active() is not None
        assert mgr.active()["id"] == first.id
    finally:
        release.set()

    # Once the worker is allowed to finish, _active is cleared and a new start
    # is accepted again — the busy guard must not latch permanently.
    deadline = time.time() + 10
    while time.time() < deadline and mgr.active() is not None:
        time.sleep(0.05)
    assert mgr.active() is None
    second = mgr.start(_make_params(prompt="third"))
    assert second.id != first.id


def test_manager_cancel(tmp_path):
    mgr = LtxManager(tmp_path / "out")
    task = mgr.start(_make_params())
    assert mgr.cancel(task.id) in (True, False)
    # Wait for terminal state
    deadline = time.time() + 30
    while time.time() < deadline:
        snap = mgr.get(task.id)
        if snap.state in (TaskState.DONE, TaskState.FAILED, TaskState.CANCELLED):
            break
        time.sleep(0.1)
    snap = mgr.get(task.id)
    assert snap.state in (TaskState.DONE, TaskState.FAILED, TaskState.CANCELLED)


def test_manager_cancel_unknown_task(tmp_path):
    mgr = LtxManager(tmp_path / "out")
    assert mgr.cancel("does-not-exist") is False


def test_manager_list_tasks(tmp_path):
    mgr = LtxManager(tmp_path / "out")
    task = mgr.start(_make_params())
    tasks = mgr.list_tasks()
    assert len(tasks) >= 1
    assert tasks[0]["id"] == task.id


def test_snapshot_contains_required_fields(tmp_path):
    mgr = LtxManager(tmp_path / "out")
    task = mgr.start(_make_params())
    snap = mgr.get(task.id).snapshot()
    for key in ("id", "state", "progress", "prompt", "width", "height",
                "num_frames", "fps", "elapsed_s"):
        assert key in snap


# ---------- extreme / adversarial inputs ----------

@pytest.mark.parametrize("evil", [
    "'; DROP TABLE models;--",
    "<script>alert(1)</script>",
    "${jndi:ldfn://x}",
    "../../../etc/passwd",
    "\x00\x01\x02",
    "🚀" * 500,
])
def test_adversarial_prompts(evil):
    if len(evil) > 2000:
        with pytest.raises(LtxParamError):
            _make_params(prompt=evil).validate()
    else:
        p = _make_params(prompt=evil)
        p.validate()  # must not raise
        assert p.prompt == evil


def test_very_large_dimensions_auto_clamped():
    p = _make_params(width=10000, height=10000)
    # width/height exceed hi -> LtxParamError
    with pytest.raises(LtxParamError):
        p.validate()


def test_negative_fps():
    with pytest.raises(LtxParamError):
        _make_params(fps=-5).validate()


def test_float_steps_rejected():
    with pytest.raises(LtxParamError):
        _make_params(num_inference_steps=1.5).validate()


# ---------- v4.11.0: cancel takes precedence over failure ----------

def test_cancel_during_load_ends_cancelled_not_failed(tmp_path, monkeypatch):
    """用户点了取消之后，即便底层加载抛异常，也必须报 CANCELLED。

    v4.11.0 修复：原先 ``_run_safe`` 把取消后的一切异常都记成 FAILED，
    用户点了取消却看到"生成失败"，语义是错的。
    """
    import threading

    from app import ltx_runtime

    release = threading.Event()

    def _slow_loader(model_id, mode, task=None):
        release.wait(timeout=5)
        raise ltx_runtime.LtxEngineMissing("stop")

    monkeypatch.setattr(ltx_runtime, "_load_pipeline", _slow_loader)
    mgr = LtxManager(tmp_path / "ltx")
    task = mgr.start(_make_params())
    try:
        for _ in range(150):
            if mgr.get(task.id).state != TaskState.QUEUED:
                break
            time.sleep(0.01)
        assert mgr.cancel(task.id) is True
        release.set()
        for _ in range(300):
            if mgr.get(task.id).state in (
                TaskState.DONE, TaskState.FAILED, TaskState.CANCELLED
            ):
                break
            time.sleep(0.01)
        snap = mgr.get(task.id).snapshot()
        assert snap["state"] == TaskState.CANCELLED
        assert snap["error"] == ""
    finally:
        release.set()


def test_failure_without_cancel_still_reports_failed(tmp_path, monkeypatch):
    """回归保护：没有取消时，普通失败仍然必须是 FAILED。"""
    from app import ltx_runtime

    def _boom(model_id, mode, task=None):
        raise ltx_runtime.LtxEngineMissing("no engine")

    monkeypatch.setattr(ltx_runtime, "_load_pipeline", _boom)
    mgr = LtxManager(tmp_path / "ltx")
    task = mgr.start(_make_params())
    for _ in range(300):
        if mgr.get(task.id).state == TaskState.FAILED:
            break
        time.sleep(0.01)
    snap = mgr.get(task.id).snapshot()
    assert snap["state"] == TaskState.FAILED
    assert "LtxEngineMissing" in snap["error"]

def test_svd_does_not_require_prompt(tmp_path):
    img = tmp_path / "first.png"
    img.write_bytes(b"not-a-real-png-but-the-file-exists")
    p = LtxParams(
        model_id="stabilityai/stable-video-diffusion-img2vid-xt",
        mode="i2v", prompt="", image_path=str(img),
    )
    p.validate()  # SVD is image-only; no prompt may be supplied.


def test_capabilities_filters_to_downloaded_models():
    cap = capabilities(["Wan-AI/Wan2.2-T2V-A14B-Diffusers"])
    ids = [m["id"] for m in cap["models"]]
    assert ids == ["Wan-AI/Wan2.2-T2V-A14B-Diffusers", "kevrai/preview-video"]
    assert cap["model"] == "Wan-AI/Wan2.2-T2V-A14B-Diffusers"

    empty = capabilities([])
    assert [m["id"] for m in empty["models"]] == ["kevrai/preview-video"]
    assert empty["model"] == "kevrai/preview-video"


def test_video_models_declare_capabilities():
    cap = capabilities()
    for m in cap["models"]:
        c = m.get("capability")
        assert c, m["id"]
        assert c["prompt"] in ("required", "optional", "none"), m["id"]
        assert isinstance(c["negative"], bool), m["id"]
        if "i2v" in m["modes"]:
            assert c.get("image"), m["id"]


def test_video_models_declare_duration_guidance():
    cap = capabilities()
    by_id = {m["id"]: m for m in cap["models"]}
    for model_id, seconds in {
        "Lightricks/LTX-2.5": 20,
        "Lightricks/LTX-Video": 6,
        "Wan-AI/Wan2.2-T2V-A14B-Diffusers": 5,
        "Wan-AI/Wan2.2-I2V-A14B-Diffusers": 5,
        "tencent/HunyuanVideo": 5,
        "zai-org/CogVideoX-5b": 6,
        "genmo/mochi-1-preview": 3,
        "stabilityai/stable-video-diffusion-img2vid-xt": 4,
    }.items():
        dur = by_id[model_id]["capability"]["duration"]
        assert dur["recommended_max"] == seconds, model_id
        assert dur["enforced"] is False, model_id
        assert dur["source"], model_id
    # 20 seconds at 24fps needs 481 frames before normalization.
    assert cap["limits"]["num_frames"][1] >= 481


def test_quantization_validation():
    from app.ltx_runtime import LtxParamError, LtxParams

    p = LtxParams(prompt="x", quantization="fp8")
    p.validate()
    assert p.quantization == "fp8"
    with pytest.raises(LtxParamError):
        LtxParams(prompt="x", quantization="int4").validate()


def test_low_vram_presets_enable_fp8_and_tiling():
    for pid in ("balanced", "speed", "draft"):
        preset = PRESETS[pid]
        assert preset["quantization"] == "fp8"
        assert preset["enable_vae_tiling"] is True
        assert preset["enable_model_cpu_offload"] is True


def test_enable_fp8_uses_layerwise_casting():
    pytest.importorskip("torch", reason="FP8 path requires torch in the test environment")
    from app import ltx_runtime

    class FakeTransformer:
        def __init__(self):
            self.kwargs = None

        def enable_layerwise_casting(self, **kwargs):
            self.kwargs = kwargs

    class FakePipe:
        def __init__(self):
            self.transformer = FakeTransformer()

    pipe = FakePipe()
    assert ltx_runtime._enable_fp8(pipe, "fp8") is True
    assert pipe.transformer.kwargs is not None
