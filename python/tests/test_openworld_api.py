from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture()
def openworld_client(hub_client, tmp_path, monkeypatch):
    from app import main as app_main

    monkeypatch.setattr(app_main, "APP_ROOT", tmp_path)
    return hub_client


def test_reconstruct_route_rejects_empty(openworld_client):
    r = openworld_client.post("/api/openworld/reconstruct", json={"image_paths": []})
    assert r.status_code == 422


def test_reconstruct_route_rejects_too_many(openworld_client):
    r = openworld_client.post(
        "/api/openworld/reconstruct",
        json={"image_paths": [f"/tmp/{i}.jpg" for i in range(7)]},
    )
    assert r.status_code == 422


def test_reconstruct_route_returns_scene(openworld_client, monkeypatch):
    from app import openworld_runtime as ow

    monkeypatch.setattr(
        ow, "reconstruct_scene",
        lambda paths, root, **kw: {
            "id": "scene-1", "view_count": len(paths), "points": 123,
            "ply_url": "/api/openworld/scene/scene-1.ply",
        },
    )
    r = openworld_client.post(
        "/api/openworld/reconstruct",
        json={"image_paths": ["/tmp/a.jpg", "/tmp/b.jpg"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["view_count"] == 2


def test_scene_file_route_serves_ply(openworld_client, tmp_path: Path):
    scene = tmp_path / "openworld" / "scenes" / "abc.ply"
    scene.parent.mkdir(parents=True)
    scene.write_bytes(b"ply\nformat binary_little_endian 1.0\n")
    r = openworld_client.get("/api/openworld/scene/abc.ply")
    assert r.status_code == 200
    assert r.content.startswith(b"ply")


def test_scene_file_route_rejects_missing(openworld_client):
    assert openworld_client.get("/api/openworld/scene/nope.ply").status_code == 404
    assert openworld_client.get("/api/openworld/scene/..%2Fsecret.ply").status_code == 404


# ---------------------------------------------------------------------------
# v4.19.0 增量：/api/openworld/pipeline/run 必须真实存在且 fail-closed。
# ---------------------------------------------------------------------------


def test_pipeline_run_unknown_stage(openworld_client):
    r = openworld_client.post("/api/openworld/pipeline/run", json={"stage_id": "nope"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["reason"] == "unknown_stage"


def test_pipeline_run_not_ready_never_executes(openworld_client):
    r = openworld_client.post("/api/openworld/pipeline/run", json={"stage_id": "hy_world", "input_path": "/tmp/x.png"})
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert body["reason"] in ("not_installed", "no_weights", "no_gpu", "insufficient_vram", "invalid_input")
    assert body["command"] is None


def test_pipeline_run_requires_stage_id(openworld_client):
    r = openworld_client.post("/api/openworld/pipeline/run", json={})
    assert r.status_code == 422
