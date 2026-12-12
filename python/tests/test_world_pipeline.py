"""world_pipeline: only claim ready when code, weights and VRAM are all present."""
from __future__ import annotations

from pathlib import Path

from app import world_pipeline


def test_gpu_detection_never_raises(monkeypatch):
    monkeypatch.setattr(world_pipeline.shutil, "which", lambda _: None)
    assert world_pipeline.detect_gpu() == {"available": False, "name": "", "memory_mb": 0}


def test_empty_root_reports_nothing_ready(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(world_pipeline, "detect_gpu", lambda: {"available": False, "name": "", "memory_mb": 0})
    status = world_pipeline.pipeline_status(tmp_path)
    assert status["ready"] is False
    assert status["ready_count"] == 0
    assert status["total"] == len(world_pipeline.STAGES)
    assert all(not s["installed"] for s in status["stages"])


def test_code_only_is_not_ready(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(world_pipeline, "detect_gpu", lambda: {"available": True, "name": "RTX", "memory_mb": 80 * 1024})
    root = tmp_path / "openworld" / "world"
    for stage in world_pipeline.STAGES:
        d = root / stage["dir"]
        d.mkdir(parents=True)
        (d / "README.md").write_text("cloned", encoding="utf-8")
    status = world_pipeline.pipeline_status(tmp_path)
    assert all(s["installed"] for s in status["stages"])
    assert all(not s["weights"] for s in status["stages"])
    assert status["ready"] is False, "代码在但权重不在，不能报 ready"


def test_weights_without_gpu_is_not_ready(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(world_pipeline, "detect_gpu", lambda: {"available": False, "name": "", "memory_mb": 0})
    root = tmp_path / "openworld" / "world"
    for stage in world_pipeline.STAGES:
        d = root / stage["dir"]
        d.mkdir(parents=True)
        (d / "checkpoints").mkdir()
    status = world_pipeline.pipeline_status(tmp_path)
    assert all(s["weights"] for s in status["stages"])
    assert all(not s["gpu_ok"] for s in status["stages"])
    assert status["ready"] is False, "权重在但没显卡，不能报 ready"


def test_all_three_present_is_ready(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(world_pipeline, "detect_gpu", lambda: {"available": True, "name": "RTX", "memory_mb": 80 * 1024})
    root = tmp_path / "openworld" / "world"
    for stage in world_pipeline.STAGES:
        d = root / stage["dir"]
        d.mkdir(parents=True)
        (d / "checkpoints").mkdir()
    status = world_pipeline.pipeline_status(tmp_path)
    assert status["ready"] is True
    assert status["ready_count"] == status["total"]


# ---------------------------------------------------------------------------
# v4.19.0 增量：阶段元数据必须与官方 README 一致（2026-11 核对），
# 且 run_stage 只在真实 ready 时执行、失败必须带 stderr 摘要。
# 官方依据：
#   HY-Motion ModelScope README: VRAM(min) 26GB 标准 / 24GB Lite，
#     CLI = python3 local_infer.py --model_path ckpts/tencent/HY-Motion-1.0
#   HY-World gitcode 官方 README 镜像:
#     python -m hyworld2.worldrecon.pipeline --input_path ... --output_path ...
#   UniRig 官方 README: generate_skeleton.sh → generate_skin.sh → merge.sh
#   Hunyuan3D-2.1 官方 README 镜像: python main.py --input_image ... --output_dir ...
# ---------------------------------------------------------------------------


def _stage(sid):
    return next(s for s in world_pipeline.STAGES if s["id"] == sid)


def test_hy_motion_metadata_matches_official_readme():
    s = _stage("hy_motion")
    assert s["min_vram_gb"] == 26, "官方 ModelScope README: 标准版最低 26GB，不是 7GB"
    assert "local_infer.py" in s["command"]
    assert "hymotion.generate" not in s["command"], "不存在的模块入口必须移除"


def test_hy_world_command_includes_output_path():
    assert "--output_path" in _stage("hy_world")["command"]


def test_unirig_metadata_covers_full_chain():
    s = _stage("unirig")
    for step in ("generate_skeleton.sh", "generate_skin.sh", "merge.sh"):
        assert step in s["command"], f"UniRig 官方三步链缺 {step}"


def test_character_command_matches_official_cli():
    s = _stage("character")
    assert "main.py" in s["command"] and "--input_image" in s["command"]


def test_run_stage_rejects_unknown_stage(tmp_path: Path):
    res = world_pipeline.run_stage("nope", tmp_path)
    assert res["ok"] is False
    assert res["reason"] == "unknown_stage"


def test_run_stage_never_executes_when_not_ready(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(world_pipeline, "detect_gpu", lambda: {"available": False, "name": "", "memory_mb": 0})
    calls = []

    def spy(*a, **k):
        calls.append(a)
        raise AssertionError("must not execute")

    res = world_pipeline.run_stage("hy_world", tmp_path, input_path="x.png", runner=spy)
    assert res["ok"] is False
    assert res["reason"] in ("not_installed", "no_weights", "no_gpu", "insufficient_vram")
    assert calls == []


def test_run_stage_requires_valid_input(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(world_pipeline, "detect_gpu", lambda: {"available": True, "name": "RTX", "memory_mb": 80 * 1024})
    root = tmp_path / "openworld" / "world" / "hy-world-2"
    root.mkdir(parents=True)
    (root / "checkpoints").mkdir()
    res = world_pipeline.run_stage("hy_world", tmp_path, input_path=str(tmp_path / "missing.png"))
    assert res["ok"] is False
    assert res["reason"] == "invalid_input"


def _make_ready(tmp_path, monkeypatch, sid="hy_world", dirname="hy-world-2"):
    monkeypatch.setattr(world_pipeline, "detect_gpu", lambda: {"available": True, "name": "RTX", "memory_mb": 80 * 1024})
    d = tmp_path / "openworld" / "world" / dirname
    d.mkdir(parents=True)
    (d / "checkpoints").mkdir()
    return d


def test_run_stage_success_reports_command_and_outputs(tmp_path: Path, monkeypatch):
    d = _make_ready(tmp_path, monkeypatch)
    img = tmp_path / "in.png"
    img.write_bytes(b"png")
    out = tmp_path / "out"

    class FakeCompleted:
        returncode = 0
        stdout = "done"
        stderr = ""

    def fake_runner(cmd, **kw):
        assert kw.get("cwd") == str(d)
        out.mkdir(exist_ok=True)
        (out / "points.ply").write_bytes(b"ply")
        return FakeCompleted()

    res = world_pipeline.run_stage("hy_world", tmp_path, input_path=str(img), output_dir=str(out), runner=fake_runner)
    assert res["ok"] is True
    assert res["returncode"] == 0
    assert "--input_path" in res["command"] and "--output_path" in res["command"]
    assert any("points.ply" in o for o in res["outputs"])


def test_run_stage_failure_surfaces_stderr(tmp_path: Path, monkeypatch):
    _make_ready(tmp_path, monkeypatch)
    img = tmp_path / "in.png"
    img.write_bytes(b"png")

    class FakeCompleted:
        returncode = 1
        stdout = ""
        stderr = "CUDA out of memory. Tried to allocate 20.00 GiB"

    res = world_pipeline.run_stage("hy_world", tmp_path, input_path=str(img), runner=lambda *a, **k: FakeCompleted())
    assert res["ok"] is False
    assert res["reason"] == "exit_nonzero"
    assert "CUDA out of memory" in res["stderr_tail"]


def test_run_stage_timeout_is_reported_not_raised(tmp_path: Path, monkeypatch):
    _make_ready(tmp_path, monkeypatch)
    img = tmp_path / "in.png"
    img.write_bytes(b"png")
    import subprocess as sp

    def boom(*a, **k):
        raise sp.TimeoutExpired(cmd="x", timeout=1)

    res = world_pipeline.run_stage("hy_world", tmp_path, input_path=str(img), runner=boom)
    assert res["ok"] is False
    assert res["reason"] == "timeout"


def test_unirig_chain_stops_at_first_failure(tmp_path: Path, monkeypatch):
    _make_ready(tmp_path, monkeypatch, sid="unirig", dirname="unirig")
    mesh = tmp_path / "char.glb"
    mesh.write_bytes(b"glb")
    calls = []

    class Fail:
        returncode = 2
        stdout = ""
        stderr = "skeleton prediction failed"

    def runner(cmd, **kw):
        calls.append(cmd)
        return Fail()

    res = world_pipeline.run_stage("unirig", tmp_path, input_path=str(mesh), runner=runner)
    assert res["ok"] is False
    assert len(calls) == 1, "第一步失败后不得继续跑 skin/merge"
    assert "skeleton prediction failed" in res["stderr_tail"]


def test_hy_motion_requires_prompt(tmp_path: Path, monkeypatch):
    _make_ready(tmp_path, monkeypatch, sid="hy_motion", dirname="hy-motion")
    res = world_pipeline.run_stage("hy_motion", tmp_path, prompt="  ")
    assert res["ok"] is False
    assert res["reason"] == "invalid_input"
