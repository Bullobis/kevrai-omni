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
