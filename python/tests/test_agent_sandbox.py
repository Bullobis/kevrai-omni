"""Sandbox plan tests; no real container is required."""
from __future__ import annotations

import json

import pytest

from app.agent import sandbox
from app.agent.workspace import MODE_APPROVAL_SHELL, WorkspaceRuntime


def test_linux_plan_blocks_network_and_scopes_writes(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: f"/usr/bin/{name}")
    plan = sandbox.build_sandbox("echo hi", tmp_path, platform="linux")
    assert plan.active is True
    assert plan.backend == "bubblewrap"
    assert plan.network is False
    assert "--unshare-net" in plan.argv
    assert "--bind" in plan.argv
    assert plan.argv[-3:] == ["/bin/sh", "-c", "echo hi"]
    # Secrets are not forwarded explicitly.
    assert plan.env == {}
    assert "--clearenv" in plan.argv


def test_linux_plan_falls_back_when_proc_mount_is_denied(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(sandbox, "_bwrap_can_mount", lambda: False)
    plan = sandbox.build_sandbox("echo hi", tmp_path, platform="linux")
    assert "--dev-bind" in plan.argv
    assert "--ro-bind" in plan.argv
    assert "/proc" in plan.argv
    assert plan.notes


def test_probe_cache_is_invalidated_when_bwrap_path_changes(monkeypatch):
    """A phantom test stub must not pin a later real bwrap to a false result."""
    monkeypatch.setattr(sandbox, "_BWRAP_CAN_MOUNT", None)
    monkeypatch.setattr(sandbox, "_BWRAP_CAN_MOUNT_PATH", None)
    monkeypatch.setattr(sandbox.shutil, "which", lambda _name: "/bin/true")
    assert sandbox._bwrap_can_mount() is True
    monkeypatch.setattr(sandbox.shutil, "which", lambda _name: "/bin/false")
    assert sandbox._bwrap_can_mount() is False


def test_linux_plan_can_allow_network(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: f"/usr/bin/{name}")
    plan = sandbox.build_sandbox("curl x", tmp_path, platform="linux",
                                 allow_network=True)
    assert "--unshare-net" not in plan.argv
    assert plan.network is True


def test_sandbox_require_fails_closed_without_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox.shutil, "which", lambda _name: None)
    with pytest.raises(sandbox.SandboxUnavailable):
        sandbox.build_sandbox("echo hi", tmp_path, platform="linux",
                              require=True)


def test_sandbox_auto_falls_back_without_backend(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox.shutil, "which", lambda _name: None)
    plan = sandbox.build_sandbox("echo hi", tmp_path, platform="linux")
    assert plan.active is False
    assert plan.backend == "none"
    assert plan.argv == ["/bin/sh", "-c", "echo hi"]


def test_macos_plan_uses_profile_and_denies_network(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: f"/usr/bin/{name}")
    plan = sandbox.build_sandbox("echo hi", tmp_path, platform="darwin")
    assert plan.active is True
    assert plan.backend == "sandbox-exec"
    assert plan.argv[0].endswith("sandbox-exec")
    profile = plan.argv[2]
    assert "(deny network*)" in profile
    assert str(tmp_path) in profile


def test_workspace_run_command_uses_active_sandbox(monkeypatch, tmp_path):
    ws = WorkspaceRuntime(tmp_path / "ws")
    ws.set_mode(MODE_APPROVAL_SHELL, acknowledge_risk=True)

    captured = {}

    class FakeProc:
        returncode = 0

        def wait(self, timeout=None):
            return 0

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        kwargs["stdout"].write(b"sandboxed ok\n")
        return FakeProc()

    monkeypatch.setattr("app.agent.workspace.subprocess.Popen", fake_popen)
    monkeypatch.setattr(
        "app.agent.workspace.build_sandbox",
        lambda *a, **k: sandbox.SandboxPlan(
            argv=["/usr/bin/bwrap", "--", "echo", "hi"],
            env={"PATH": "/usr/bin"},
            backend="bubblewrap",
            active=True,
            network=False,
            workspace=str(tmp_path / "ws"),
        ),
    )
    result = ws.run_command("echo hi")
    assert result["exit_code"] == 0
    assert result["output"] == "sandboxed ok\n"
    assert result["sandbox"] == {
        "backend": "bubblewrap", "active": True, "network": False,
    }
    assert captured["argv"] == ["/usr/bin/bwrap", "--", "echo", "hi"]
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["env"] == {"PATH": "/usr/bin"}
    audit = (tmp_path / "workspace-executions.jsonl").read_text()
    assert json.loads(audit.splitlines()[-1])["sandbox"]["backend"] == "bubblewrap"


def test_workspace_require_sandbox_refuses_to_run(monkeypatch, tmp_path):
    ws = WorkspaceRuntime(tmp_path / "ws")
    ws.set_mode(MODE_APPROVAL_SHELL, acknowledge_risk=True)
    ws._sandbox = "require"

    def unavailable(*_a, **_k):
        raise sandbox.SandboxUnavailable("no bwrap")

    monkeypatch.setattr("app.agent.workspace.build_sandbox", unavailable)
    result = ws.run_command("echo hi")
    assert result["exit_code"] is None
    assert "沙箱不可用" in result["output"]
    assert result["sandbox"]["backend"] == "unavailable"
    assert result["sandbox"]["active"] is False
