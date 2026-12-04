"""OS-level sandbox plans for approved agent commands.

The workspace path guard is not a security boundary: a user-approved shell can
still read ``~/.ssh`` or POST data to the network.  This module builds a
best-effort, platform-native sandbox *around* the already-approved command:

* Linux  — bubblewrap (``bwrap``): new namespaces, no network by default,
  read-only system directories, only the workspace writable, cleared env.
* macOS  — ``sandbox-exec`` profile: deny by default, read-only system paths,
  writes only inside the workspace and temp dir, network denied.
* Windows — no portable unprivileged sandbox is available from Python.  The
  plan is marked inactive and the caller must surface that honestly.  A
  ``require`` mode fails closed instead of pretending.

The functions here only *build* argv/env; execution stays in
``workspace.WorkspaceRuntime`` so timeout, process-group kill, output caps and
the audit log remain in one place.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SANDBOX_AUTO = "auto"
SANDBOX_REQUIRE = "require"
SANDBOX_OFF = "off"
VALID_SANDBOX_MODES = (SANDBOX_AUTO, SANDBOX_REQUIRE, SANDBOX_OFF)

# Minimal environment inside the sandbox.  Secrets are never forwarded.
ENV_ALLOW = (
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TERM",
    "PYTHONIOENCODING", "PYTHONUTF8", "PYTHONUNBUFFERED",
)


class SandboxUnavailable(RuntimeError):
    """The requested sandbox backend is not available on this machine."""


_BWRAP_OK: bool | None = None
_BWRAP_OK_PATH: str | None = None
_BWRAP_CAN_MOUNT: bool | None = None
_BWRAP_CAN_MOUNT_PATH: str | None = None


def _bwrap_available() -> bool:
    """Probe bubblewrap once per resolved binary; installed-but-unusable is common."""
    global _BWRAP_OK, _BWRAP_OK_PATH
    path = shutil.which("bwrap")
    if _BWRAP_OK is not None and path == _BWRAP_OK_PATH:
        return _BWRAP_OK
    _BWRAP_OK_PATH = path
    if not path:
        _BWRAP_OK = False
        return False
    # Tests stub ``which`` without creating the binary; don't probe a phantom.
    if not Path(path).exists():
        _BWRAP_OK = True
        return True
    try:
        probe = subprocess.run(  # noqa: S603 - fixed bwrap probe
            [path, "--ro-bind", "/", "/", "--", "true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        _BWRAP_OK = probe.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _BWRAP_OK = False
    return _BWRAP_OK


def _bwrap_can_mount() -> bool:
    """Can this kernel/container mount a fresh proc and dev inside bwrap?

    Nested containers often allow user namespaces but deny ``mount`` for
    proc/dev.  Probing once lets normal desktops keep the stronger plan while
    containers fall back to read-only host proc and explicit device binds.
    """
    global _BWRAP_CAN_MOUNT, _BWRAP_CAN_MOUNT_PATH
    path = shutil.which("bwrap")
    if _BWRAP_CAN_MOUNT is not None and path == _BWRAP_CAN_MOUNT_PATH:
        return _BWRAP_CAN_MOUNT
    # A different/updated bwrap binary must not inherit a probe result from a
    # phantom test stub or a previously installed path.
    _BWRAP_CAN_MOUNT_PATH = path
    if not path or not Path(path).exists():
        _BWRAP_CAN_MOUNT = True
        return True
    try:
        probe = subprocess.run(  # noqa: S603 - fixed bwrap probe
            [path, "--unshare-pid", "--proc", "/proc", "--dev", "/dev",
             "--", "/bin/true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        _BWRAP_CAN_MOUNT = probe.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _BWRAP_CAN_MOUNT = False
    return _BWRAP_CAN_MOUNT


@dataclass(frozen=True)
class SandboxPlan:
    argv: list[str]
    env: dict[str, str]
    backend: str
    active: bool
    network: bool
    workspace: str
    description: str = ""
    notes: list[str] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {
            "backend": self.backend,
            "active": self.active,
            "network": self.network,
            "description": self.description,
            "notes": list(self.notes),
        }


def _minimal_env(base: dict[str, str] | None = None) -> dict[str, str]:
    source = base if base is not None else os.environ
    env = {k: source[k] for k in ENV_ALLOW if k in source}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.setdefault("LANG", "C.UTF-8")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _command_argv(command: str | list[str], shell: bool) -> list[str]:
    if isinstance(command, (list, tuple)):
        return [str(part) for part in command]
    if shell:
        return ["/bin/sh", "-c", str(command)]
    # A string without shell mode is still parsed conservatively.
    return shlex.split(str(command))


def _linux_plan(
    command: str | list[str],
    workspace: Path,
    *,
    shell: bool,
    allow_network: bool,
    env: dict[str, str],
) -> SandboxPlan:
    bwrap = shutil.which("bwrap")
    if not bwrap or not _bwrap_available():
        raise SandboxUnavailable("未安装 bubblewrap（bwrap）")
    inner = _command_argv(command, shell)
    env = dict(env)
    env["HOME"] = str(workspace)
    env["TMPDIR"] = "/tmp"  # noqa: S108 - private tmpfs
    argv: list[str] = [
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-cgroup",
        "--cap-drop", "ALL",
    ]
    if _bwrap_can_mount():
        argv += ["--proc", "/proc", "--dev", "/dev"]
        notes = []
    else:
        # Nested-container fallback: a fresh proc/dev cannot be mounted, but
        # read-only host proc and explicit device nodes still make the sandbox
        # usable without giving the command host write access.
        argv += ["--dir", "/dev"]
        for dev in ("null", "zero", "random", "urandom"):
            argv += ["--dev-bind", f"/dev/{dev}", f"/dev/{dev}"]
        argv += ["--ro-bind", "/proc", "/proc"]
        notes = ["当前环境无法挂载独立 /proc，已回退为只读宿主 /proc"]
    argv += [
        "--tmpfs", "/tmp",  # noqa: S108 - private tmpfs, not a host path
        "--tmpfs", "/home",
        "--tmpfs", "/root",
    ]
    if not allow_network:
        argv.append("--unshare-net")
    # Read-only system roots.  Missing paths are skipped so the same plan works
    # on merged-/usr and classic layouts.
    for path in ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64",
                 "/etc", "/opt", "/srv"):
        if Path(path).exists():
            argv += ["--ro-bind", path, path]
    # A managed/venv Python may live outside the standard roots; bind its
    # prefix read-only so ``sys.executable`` still works inside the sandbox.
    exe = Path(sys.executable).resolve()
    prefix = exe.parent.parent
    if prefix.exists() and not any(
        str(prefix) == p or str(prefix).startswith(p + "/")
        for p in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/opt")
    ):
        argv += ["--ro-bind", str(prefix), str(prefix)]
    # Recreate the workspace's parent chain after tmpfs /home, then bind it
    # writable.  Commands keep seeing their normal absolute path.
    for parent in reversed(workspace.parents):
        if str(parent) not in ("/", "/home"):
            argv += ["--dir", str(parent)]
    argv += [
        "--bind", str(workspace), str(workspace),
        "--chdir", str(workspace),
        "--clearenv",
    ]
    for key, value in env.items():
        argv += ["--setenv", key, value]
    argv += ["--", *inner]
    return SandboxPlan(
        argv=argv,
        env={},  # bwrap sets the environment explicitly
        backend="bubblewrap",
        active=True,
        network=allow_network,
        workspace=str(workspace),
        description="bubblewrap：独立 PID/IPC/网络命名空间，系统目录只读，仅工作区可写",
        notes=notes,
    )


def _macos_profile(workspace: Path) -> str:
    # Keep the profile deliberately small: read system roots and the
    # workspace, write only the workspace and temp dirs, no network.
    root = str(workspace)
    return f"""(version 1)
(deny default)
(allow process*)
(allow signal (target self))
(allow sysctl-read)
(allow mach-lookup)
(allow file-read-metadata)
(allow file-read* (subpath "/usr") (subpath "/bin") (subpath "/sbin")
    (subpath "/System") (subpath "/Library") (subpath "/private/etc")
    (subpath "/opt") (subpath "{root}"))
(allow file-write* (subpath "{root}") (subpath "/private/tmp")
    (subpath "/tmp"))
(deny network*)
"""


def _macos_plan(
    command: str | list[str],
    workspace: Path,
    *,
    shell: bool,
    allow_network: bool,
    env: dict[str, str],
) -> SandboxPlan:
    sandbox_exec = shutil.which("sandbox-exec")
    if not sandbox_exec:
        raise SandboxUnavailable("未找到 sandbox-exec")
    inner = _command_argv(command, shell)
    profile = _macos_profile(workspace)
    if allow_network:
        profile = profile.replace("(deny network*)", "(allow network*)")
    argv = [sandbox_exec, "-p", profile, *inner]
    return SandboxPlan(
        argv=argv,
        env=env,
        backend="sandbox-exec",
        active=True,
        network=allow_network,
        workspace=str(workspace),
        description="sandbox-exec：默认拒绝，系统目录只读，仅工作区可写，默认禁网",
        notes=["sandbox-exec 在较新 macOS 上已标记弃用，仍可作为进程级兜底"],
    )


def available_backends(platform: str | None = None) -> list[str]:
    plat = platform or sys.platform
    if plat.startswith("linux"):
        return ["bubblewrap"] if _bwrap_available() else []
    if plat == "darwin":
        return ["sandbox-exec"] if shutil.which("sandbox-exec") else []
    return []


def build_sandbox(
    command: str | list[str],
    workspace: Path | str,
    *,
    shell: bool = True,
    allow_network: bool = False,
    require: bool = False,
    platform: str | None = None,
    base_env: dict[str, str] | None = None,
) -> SandboxPlan:
    """Return a sandbox plan, or a transparent no-op plan when unavailable.

    ``require=True`` raises :class:`SandboxUnavailable` instead of falling back
    to the host, which is what the "require" workspace setting uses.
    """
    workspace = Path(workspace).expanduser().resolve()
    env = _minimal_env(base_env)
    plat = platform or sys.platform
    try:
        if plat.startswith("linux"):
            return _linux_plan(command, workspace, shell=shell,
                               allow_network=allow_network, env=env)
        if plat == "darwin":
            return _macos_plan(command, workspace, shell=shell,
                               allow_network=allow_network, env=env)
    except SandboxUnavailable:
        if require:
            raise
        # Fall through to the no-op plan.
    if require:
        raise SandboxUnavailable(
            f"{plat} 上没有可用的进程级沙箱；已拒绝在当前设置下执行命令"
        )
    return SandboxPlan(
        argv=_command_argv(command, shell),
        env=env,
        backend="none",
        active=False,
        network=True,
        workspace=str(workspace),
        description="当前平台没有可用的进程级沙箱，命令将在宿主用户权限下执行",
        notes=["审批门仍然生效，但它不是文件/网络隔离"],
    )


__all__ = [
    "SANDBOX_AUTO",
    "SANDBOX_OFF",
    "SANDBOX_REQUIRE",
    "VALID_SANDBOX_MODES",
    "SandboxPlan",
    "SandboxUnavailable",
    "available_backends",
    "build_sandbox",
]
