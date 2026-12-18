"""Engine-market availability verdicts (native / external / unsupported)."""
from __future__ import annotations

import json
from pathlib import Path

from app import availability


def _catalog_engine_ids() -> list[str]:
    path = Path(__file__).resolve().parents[2] / "catalog" / "engines.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    return [e["id"] for e in data["engines"]]


def test_native_engines_resolve_to_real_routes() -> None:
    for eid in ("llama.cpp", "mnn", "diffusers", "transformers", "kokoro-engine",
                "chatterbox", "rapidocr", "ming-tts", "pymupdf", "audio-separator",
                "insightface", "onnxruntime", "hunyuanworld", "sam3d"):
        v = availability.describe_engine(eid)
        assert v["status"] == "native", (eid, v)
        assert "reason" in v and v["route"] is not None


def test_external_engines_name_the_service() -> None:
    for eid, service in (("vllm", "vLLM"), ("sglang", "SGLang"), ("ollama", "Ollama"),
                         ("comfyui", "ComfyUI"), ("cosyvoice", "CosyVoice"),
                         ("comfyui-fl-minimaxmusic3", "ComfyUI")):
        v = availability.describe_engine(eid)
        assert v["status"] == "external", (eid, v)
        assert v["service"] == service
        assert "启动" in v["reason"]


def test_unknown_engine_is_unsupported_not_fake_native() -> None:
    v = availability.describe_engine("does-not-exist")
    assert v["status"] == "unsupported"
    assert v["route"] == ""


def test_every_engine_in_catalog_has_explicit_verdict() -> None:
    ids = _catalog_engine_ids()
    assert len(ids) == 39
    statuses = {eid: availability.describe_engine(eid)["status"] for eid in ids}
    assert set(statuses.values()) <= {"native", "external", "unsupported"}
    # The only unsupported rows must be deliberate, never accidental.
    assert [k for k, v in statuses.items() if v == "unsupported"] == []
    native = [k for k, v in statuses.items() if v == "native"]
    assert len(native) == 26


def test_engines_status_rows_carry_availability(tmp_path: Path) -> None:
    from app import engines as engines_mod

    rows = engines_mod.list_engines_status({"vllm": {"name": "vLLM"}}, tmp_path)
    assert rows[0]["availability"]["status"] == "external"
    rows = engines_mod.list_engines_status({"piper": {"name": "Piper"}}, tmp_path)
    assert rows[0]["availability"]["status"] == "native"


def test_engines_api_rows_carry_availability(hub_client) -> None:
    r = hub_client.get("/api/engines")
    assert r.status_code == 200, r.text
    body = r.json()
    rows = body.get("engines") if isinstance(body, dict) else body
    assert rows and len(rows) == 39
    by_id = {row["id"]: row for row in rows}
    assert by_id["llama.cpp"]["availability"]["status"] == "native"
    assert by_id["vllm"]["availability"]["status"] == "external"
    assert by_id["vllm"]["availability"]["service"] == "vLLM"


def test_external_scan_api_reports_probed_endpoints(hub_client, monkeypatch) -> None:
    from app import external_probe

    monkeypatch.setattr(external_probe, "scan",
                        lambda **kw: {"ok": True, "found": [], "probed": 9, "cached": False})
    r = hub_client.get("/api/engines/external-scan")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["probed"] == 9
