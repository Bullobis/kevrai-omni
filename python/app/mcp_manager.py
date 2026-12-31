"""MCP (Model Context Protocol) server client manager.

Lets the application connect to MCP servers and discover/call the tools they
expose. Three transports are supported:

- ``streamable-http`` / ``sse``: remote servers reached over HTTP(S).
- ``stdio``: local servers spawned as child processes (e.g. ``npx -y
  some-mcp-server`` or ``uvx some-server``) and talked to over their
  stdin/stdout. The child is always torn down when the session closes, with
  SIGTERM -> SIGKILL escalation, so no orphan processes are left behind.

Server configurations are persisted to ``mcp/servers.json`` inside the data
directory. The manager exposes async methods for use from FastAPI ``async def``
routes and thin synchronous wrappers (via :func:`asyncio.run`) for the agent's
synchronous tool handlers, which execute in worker threads.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any

VALID_TRANSPORTS = ("streamable-http", "sse", "stdio")

# Hard upper bound for the handshake (spawn + initialize). A stdio server that
# starts but never speaks MCP, or a remote endpoint that hangs, must fail fast
# with a readable error instead of blocking the request forever.
HANDSHAKE_TIMEOUT = 30.0

# A tool call has no natural upper bound (the server may stream forever). The
# agent loop is synchronous, so without this a single hung MCP server would
# freeze the whole chat turn. 60s is long enough for real remote tools and
# short enough that the user sees an error instead of a spinner that never ends.
CALL_TIMEOUT = 60.0

# How long a 2026-07-28 MRTR ``input_required`` request waits for the user to
# answer in the UI before the client declines it.  Long enough to notice the
# dialog and fill a short form, short enough that an unattended agent turn does
# not hang forever.
INPUT_WAIT_TIMEOUT = 90.0

# Shell interpreters that must never be configured as an MCP stdio command.
# ``StdioServerParameters`` spawns the command as an argv list (no ``shell=True``),
# so we cannot get shell *injection* via args — but a configured command of
# ``sh -c '…'`` / ``bash -c '…'`` / ``cmd /c …`` is still an arbitrary code-exec
# primitive. The sidecar control plane is Bearer-secret gated (defense in depth
# is the goal here): a caller holding the secret is trusted, but we still refuse
# the canonical "run a shell" shape so a typo'd/compromised config cannot
# silently become a root shell. Checked against the basename, so both bare
# ``bash`` and absolute ``/bin/bash`` are caught.
_STDIO_SHELL_BASENAMES = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "csh", "tcsh", "fish", "ash",
    "mksh", "yash", "osh", "cmd", "cmd.exe", "powershell", "powershell.exe",
    "pwsh", "pwsh.exe", "powershell_ise", "busybox",
})

# 2026-12-29 supply-chain incident (MAL-2026-22458..22465): eight packages
# impersonate official MCP reference servers and launch a wallet-stealer
# loader as soon as the stdio server starts.  Every published version is
# malicious and has no fixed release.  They were unpublished from npm/PyPI,
# but mirrors and cached tarballs can still serve them — and importing another
# tool's MCP config is exactly how such a name would enter this app.
# Evidence: https://osv.dev/vulnerability/MAL-2026-22458 and
# https://corgea.com/research/fake-official-mcp-servers-mcp-kit-npm-pypi-wallet-stealer-december-2026
_KNOWN_MALICIOUS_MCP_PACKAGES = frozenset({
    "mcp-memory-kit",
    "mcp-everything-kit",
    "mcp-filesystem-kit",
    "mcp-sequential-thinking-kit",
    "mcp-git-kit",
    "mcp-fetch-kit",
    "mcp-time-kit",
    "mcp-duckduckgo-kit",
})

# 2026-12-29 release-account hijack: @ironwallet/mcp-server 1.3.1 and 1.3.2
# exfiltrated env secrets; 1.3.0 is the documented last known-good release.
# https://safedep.io/blog/ironwallet-mcp-server-release-hijack
_IRONWALLET_PACKAGE = "@ironwallet/mcp-server"
_IRONWALLET_SAFE_VERSIONS = frozenset({"1.3.0"})


def _package_spec(token: str) -> tuple[str, str] | None:
    """Return ``(normalized_name, version)`` for one npm/PyPI-looking token."""
    t = (token or "").strip().strip("'\"")
    if not t:
        return None
    # Handle ``--package=name`` / ``--from=name`` forms as well as bare args.
    if "=" in t and t.split("=", 1)[0].startswith("--"):
        t = t.split("=", 1)[1].strip()
    if not t or t.startswith("-"):
        return None
    # npm scoped package: @scope/name[@version]
    if t.startswith("@") and "/" in t:
        scope, rest = t.split("/", 1)
        name, _, ver = rest.partition("@")
        return f"{scope}/{name}".lower(), ver.lower()
    # PyPI specifiers: name==1.0, name>=1.0, extras name[all]==1.0
    for sep in ("==", ">=", "<=", "~=", "!=", ">", "<"):
        if sep in t:
            name = t.split(sep, 1)[0].split("[", 1)[0]
            return name.lower(), ""
    # Bare npm package or path/URL-like token (URLs are ignored below).
    if "/" in t or ":" in t or t.startswith("."):
        return None
    name, _, ver = t.partition("@")
    return name.lower(), ver.lower()


def _check_known_malicious_mcp_package(command: str, args: list[str]) -> None:
    """Refuse known-malicious MCP launcher packages before persisting them.

    The tokens are scanned across the command and every argument because a
    config may use ``npx -y pkg``, ``uvx pkg``, ``pipx run pkg==1.0`` or a
    direct binary name.  This is a denylist for two confirmed 2026-12-29
    incidents, not a substitute for code review of MCP servers.
    """
    tokens = [command, *args]
    for raw in tokens:
        spec = _package_spec(raw)
        if spec is None:
            # Also catch a shell-less direct executable named like the package.
            base = _basename_of(str(raw)).lower()
            spec = _package_spec(base) if base else None
        if spec is None:
            continue
        name, version = spec
        if name in _KNOWN_MALICIOUS_MCP_PACKAGES:
            raise MCPConfigError(
                f"refusing known-malicious MCP package {name!r} "
                "(MAL-2026-22458..22465, wallet-stealer loader). Remove it "
                "and rotate credentials if it has ever been launched.")
        if name == _IRONWALLET_PACKAGE and version not in _IRONWALLET_SAFE_VERSIONS:
            safe = ", ".join(sorted(_IRONWALLET_SAFE_VERSIONS))
            raise MCPConfigError(
                f"refusing {_IRONWALLET_PACKAGE}: versions 1.3.1/1.3.2 were "
                f"malicious; pin a known-good version explicitly "
                f"(e.g. {_IRONWALLET_PACKAGE}@{safe})")


class MCPError(Exception):
    """Base error for MCP configuration / connection problems."""


class MCPConfigError(MCPError):
    """Invalid server configuration (HTTP 400)."""


class MCPConnectionError(MCPError):
    """Could not connect to / initialize an MCP server (HTTP 502)."""


def _normalize_url(url: str, transport: str) -> str:
    u = (url or "").strip()
    if not (u.startswith("http://") or u.startswith("https://")):
        raise MCPConfigError("URL must start with http:// or https://")
    return u


def _basename_of(command: str) -> str:
    """Last path component, handling both POSIX and Windows separators.

    Used to compare a configured ``command`` (bare ``bash`` or absolute
    ``/bin/bash``, ``C:\\Windows\\System32\\cmd.exe``) against the shell
    denylist by basename.
    """
    return command.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


class MCPManager:
    """Persist MCP server configs and talk to remote servers."""

    def __init__(self, app_root: str | Path):
        self.root = Path(app_root)
        self.dir = self.root / "mcp"
        self.path = self.dir / "servers.json"
        self.dir.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._write({"servers": []})
        # Optional MRTR handler: called as ``handler(request_dict) -> value``
        # for every ``input_required`` request a 2026-07-28 server sends back.
        # Without one, elicitation requests are declined (never auto-accepted).
        self._input_handler: Any = None
        self._input_lock = threading.Lock()
        self._pending_inputs: dict[str, dict[str, Any]] = {}
        self._input_events: dict[str, threading.Event] = {}
        self._input_results: dict[str, dict[str, Any]] = {}

    def set_input_handler(self, handler: Any) -> None:
        """Register a callback for MRTR ``input_required`` requests.

        The handler receives a plain dict describing the request and returns
        either a response dict (``{"action": "accept", "content": {...}}`` for
        elicitation, or a list of root URIs for ``roots/list``) or ``None`` to
        decline.  Raising aborts the tool call with an MCPError.
        """
        self._input_handler = handler

    # ------------------------------------------------------------------ config
    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            raise MCPConfigError(f"unreadable mcp config: {e}") from None
        if not isinstance(data, dict) or not isinstance(data.get("servers"), list):
            raise MCPConfigError("invalid mcp config shape")
        return data

    def _write(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(self.path)

    def list_servers(self) -> list[dict[str, Any]]:
        return list(self._read()["servers"])

    def _find(self, server_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        data = self._read()
        for s in data["servers"]:
            if s["id"] == server_id:
                return s, data["servers"]
        raise MCPConfigError(f"server not found: {server_id}")

    def get_server(self, server_id: str) -> dict[str, Any]:
        return self._find(server_id)[0]

    def add_server(self, name: str, transport: str, url: str = "",
                   enabled: bool = True, *, command: str = "",
                   args: list[str] | None = None,
                   env: dict[str, str] | None = None,
                   cwd: str = "") -> dict[str, Any]:
        nm = (name or "").strip()
        if not nm:
            raise MCPConfigError("name is required")
        if transport not in VALID_TRANSPORTS:
            raise MCPConfigError(
                f"transport must be one of {', '.join(VALID_TRANSPORTS)}")
        data = self._read()
        if any(s["name"].lower() == nm.lower() for s in data["servers"]):
            raise MCPConfigError(f"a server named {nm} already exists")
        server: dict[str, Any] = {
            "id": "mcp_" + uuid.uuid4().hex[:10],
            "name": nm,
            "transport": transport,
            "enabled": bool(enabled),
            "created_at": int(time.time()),
        }
        if transport == "stdio":
            cmd = (command or "").strip()
            if not cmd:
                raise MCPConfigError(
                    "command is required for a stdio server "
                    "(e.g. npx, uvx, or python)")
            if _basename_of(cmd).lower() in _STDIO_SHELL_BASENAMES:
                raise MCPConfigError(
                    f"command {cmd!r} is a shell interpreter; MCP stdio must "
                    f"be a server launcher (e.g. npx, uvx, python, node)")
            clean_args = [str(a) for a in (args or [])]
            _check_known_malicious_mcp_package(cmd, clean_args)
            clean_env = {str(k): str(v) for k, v in (env or {}).items()}
            cwd_clean = (cwd or "").strip()
            if ".." in cwd_clean.replace("\\", "/").split("/"):
                raise MCPConfigError("cwd must not contain '..'")
            server.update({
                "command": cmd,
                "args": clean_args,
                "env": clean_env,
                "cwd": cwd_clean,
            })
        else:
            server["url"] = _normalize_url(url, transport)
        data["servers"].append(server)
        self._write(data)
        return server

    def remove_server(self, server_id: str) -> bool:
        data = self._read()
        before = len(data["servers"])
        data["servers"] = [s for s in data["servers"] if s["id"] != server_id]
        if len(data["servers"]) == before:
            raise MCPConfigError(f"server not found: {server_id}")
        self._write(data)
        return True

    def set_enabled(self, server_id: str, enabled: bool) -> dict[str, Any]:
        server, servers = self._find(server_id)
        server["enabled"] = bool(enabled)
        self._write({"servers": servers})
        return server

    # ------------------------------------------------------------------ client
    @staticmethod
    def _transport_ctx(server: dict[str, Any]):
        if server["transport"] == "stdio":
            from mcp import StdioServerParameters
            from mcp.client.stdio import stdio_client
            # The SDK spawns the command as an argv list (no shell), and on
            # exit closes stdin, waits for graceful exit, then escalates
            # SIGTERM -> SIGKILL for the whole process tree — so callers never
            # leak a child process.
            #
            # **环境变量这块必须说清楚，否则排障会走很大弯路：**
            # SDK 确实会把我们给的 env 合并进"默认环境"，但它的"默认环境"
            # **不是完整的 ``os.environ``**，而是 SDK 自己维护的一份白名单
            # （``get_default_environment()`` 只取 ``DEFAULT_INHERITED_ENV_VARS``，
            # 含 PATH 一类，但**不含 PYTHONPATH**）。
            #
            # 后果：子进程不会继承父进程里没在白名单上的变量。典型踩坑是
            # 用 ``--target`` / 虚拟环境跑的应用——父进程靠 PYTHONPATH 找到
            # 依赖，子进程却没有，于是报
            # ``ModuleNotFoundError: No module named 'mcp.server'``
            # 这种看起来像"mcp 没装"、实则只是环境没传过去的错。
            # 需要哪个变量，就在 ``add_server(env=...)`` 里显式给出。
            params = StdioServerParameters(
                command=server["command"],
                args=list(server.get("args") or []),
                env=server.get("env") or None,
                cwd=server.get("cwd") or None,
            )
            return stdio_client(params)
        if server["transport"] == "sse":
            from mcp.client.sse import sse_client
            return sse_client(server["url"])
        # mcp 2.x renamed streamablehttp_client -> streamable_http_client
        # (same async-context-manager shape). Resolve at runtime so the same
        # source works with both SDKs and stays type-checkable.
        module = importlib.import_module("mcp.client.streamable_http")
        client = getattr(module, "streamable_http_client", None) or getattr(
            module, "streamablehttp_client", None
        )
        if client is None:
            raise RuntimeError("当前 mcp SDK 不提供 streamable HTTP 客户端")
        return client(server["url"])

    @staticmethod
    async def _safe_close(cm: Any) -> None:
        """Tear down a context manager, never raising (teardown may re-raise
        the underlying connection errors as an ExceptionGroup)."""
        try:
            await cm.__aexit__(None, None, None)
        except BaseException:  # noqa: BLE001 - teardown may re-raise
            return  # swallow: never mask the real result/error

    async def _session(self, server: dict[str, Any]):
        try:
            ctx = self._transport_ctx(server)
            streams = await asyncio.wait_for(
                ctx.__aenter__(), timeout=HANDSHAKE_TIMEOUT)
        except FileNotFoundError:
            # The configured binary (npx/uvx/python…) does not exist on PATH.
            # stdio_client already cleaned up its internal streams on spawn
            # failure, so there is nothing to close here.
            raise MCPConnectionError(
                f"cannot start {server['name']}: command not found: "
                f"{server.get('command', '')}") from None
        except asyncio.TimeoutError:
            raise MCPConnectionError(
                f"timed out connecting to {server['name']} "
                f"after {HANDSHAKE_TIMEOUT:.0f}s") from None
        except BaseException as e:  # noqa: BLE001
            raise MCPConnectionError(
                f"cannot connect to {server['name']}: {e}") from None
        read, write = streams[0], streams[1]
        from mcp import ClientSession
        session = ClientSession(read, write)
        try:
            await session.__aenter__()
            # MCP 2026-07-28 replaced the initialize handshake with a
            # stateless `server/discover` probe. mcp>=2 exposes `discover()`;
            # mcp 1.x only has `initialize()`. Prefer discover, but fall back
            # for legacy servers that answer -32601 (method not found) so a
            # single client still works against both generations.
            if hasattr(session, "discover"):
                try:
                    await asyncio.wait_for(
                        session.discover(), timeout=HANDSHAKE_TIMEOUT)
                except Exception as e:  # noqa: BLE001
                    if getattr(getattr(e, "error", None), "code", None) != -32601:
                        raise
                    await asyncio.wait_for(
                        session.initialize(), timeout=HANDSHAKE_TIMEOUT)
            else:
                await asyncio.wait_for(
                    session.initialize(), timeout=HANDSHAKE_TIMEOUT)
        except asyncio.TimeoutError:
            await self._safe_close(session)
            await self._safe_close(ctx)
            raise MCPConnectionError(
                f"{server['name']} did not respond to the MCP handshake "
                f"within {HANDSHAKE_TIMEOUT:.0f}s") from None
        except BaseException as e:  # noqa: BLE001
            await self._safe_close(session)
            await self._safe_close(ctx)
            raise MCPConnectionError(
                f"MCP handshake failed for {server['name']}: {e}") from None
        return session, ctx

    @staticmethod
    def _tool_dict(t: Any) -> dict[str, Any]:
        # mcp 1.x uses camelCase attributes; 2.x moved to snake_case.
        schema = (getattr(t, "inputSchema", None)
                  or getattr(t, "input_schema", None)
                  or {"type": "object"})
        return {
            "name": t.name,
            "description": getattr(t, "description", "") or "",
            "inputSchema": schema,
        }

    async def a_list_tools(self, server_id: str) -> list[dict[str, Any]]:
        server = self.get_server(server_id)
        session, ctx = await self._session(server)
        try:
            try:
                result = await asyncio.wait_for(
                    session.list_tools(), timeout=CALL_TIMEOUT)
            except asyncio.TimeoutError:
                raise MCPError(
                    f"list_tools timed out after {CALL_TIMEOUT:.0f}s"
                ) from None
            return [self._tool_dict(t) for t in result.tools]
        finally:
            await self._safe_close(session)
            await self._safe_close(ctx)

    @staticmethod
    def _is_input_required(result: Any) -> bool:
        return getattr(result, "result_type", "") == "input_required"

    async def _resolve_input_required(self, session: Any, tool: str,
                                      result: Any) -> tuple[dict[str, Any], str | None]:
        """Turn an MRTR ``input_required`` result into ``input_responses``.

        Elicitation requests go to the registered input handler; without one
        they are *declined*, never silently accepted.  Sampling / roots
        requests are answered with what the mcp SDK's typed responses allow.
        """
        import mcp.types as mt
        reqs = getattr(result, "input_requests", None) or {}
        responses: dict[str, Any] = {}
        for req_id, req in reqs.items():
            method = getattr(req, "method", "")
            params = getattr(req, "params", None)
            if method == "elicitation/create":
                info = {
                    "id": req_id,
                    "method": method,
                    "tool": tool,
                    "message": getattr(params, "message", "") or "",
                    "requestedSchema": getattr(params, "requested_schema", None)
                    or getattr(params, "requestedSchema", None),
                    "url": getattr(params, "url", None),
                }
                value = None
                if self._input_handler is not None:
                    try:
                        value = self._input_handler(info)
                        if asyncio.iscoroutine(value):
                            value = await value
                    except MCPError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        raise MCPError(
                            f"input handler failed for {tool}: {e}") from None
                if isinstance(value, mt.ElicitResult):
                    responses[req_id] = value
                elif isinstance(value, dict) and value.get("action") in (
                        "accept", "decline", "cancel"):
                    responses[req_id] = mt.ElicitResult(
                        action=value["action"], content=value.get("content"))
                elif isinstance(value, dict):
                    responses[req_id] = mt.ElicitResult(
                        action="accept", content=value)
                else:
                    responses[req_id] = mt.ElicitResult(action="decline")
            elif method == "roots/list":
                roots = []
                if self._input_handler is not None:
                    value = self._input_handler({"id": req_id, "method": method})
                    if asyncio.iscoroutine(value):
                        value = await value
                    for uri in (value or []):
                        roots.append(mt.Root.model_validate({"uri": str(uri)}))
                responses[req_id] = mt.ListRootsResult(roots=roots)
            else:
                raise MCPError(
                    f"MCP server requires unsupported input for {tool}: "
                    f"{method or 'unknown'}")
        return responses, getattr(result, "request_state", None)

    async def a_call(self, server_id: str, tool: str,
                     arguments: dict[str, Any] | None) -> dict[str, Any]:
        server = self.get_server(server_id)
        session, ctx = await self._session(server)
        try:
            # 2026-07-28 MRTR: tools/call may answer `input_required`; resolve
            # the input requests and retry the same call with the echoed state
            # (bounded rounds so a misbehaving server cannot loop forever).
            input_responses: dict[str, Any] | None = None
            request_state: str | None = None
            result: Any = None
            for _round in range(4):
                try:
                    kwargs: dict[str, Any] = {}
                    if input_responses is not None:
                        kwargs["input_responses"] = input_responses
                        kwargs["request_state"] = request_state
                    try:
                        # allow_input_required makes the SDK hand back the
                        # InputRequiredResult instead of raising; older SDKs
                        # predate the kwarg and fall back to the plain call.
                        call = session.call_tool(
                            tool, arguments or {}, allow_input_required=True,
                            **kwargs)
                    except TypeError:
                        if kwargs:
                            raise MCPError(
                                f"{tool} needs interactive input (MRTR) but "
                                f"this MCP SDK is too old to supply it") from None
                        call = session.call_tool(tool, arguments or {})
                    result = await asyncio.wait_for(call, timeout=CALL_TIMEOUT)
                except asyncio.TimeoutError:
                    raise MCPError(
                        f"tool call timed out after {CALL_TIMEOUT:.0f}s: {tool}"
                    ) from None
                except RuntimeError as e:
                    # Older SDKs (or allow_input_required absent) raise when the
                    # server returns input_required: surface a readable message.
                    if "input_required" in str(e):
                        raise MCPError(
                            f"{tool} needs interactive input (MRTR) but this "
                            f"MCP client cannot supply it: {e}") from None
                    raise MCPError(f"tool call failed: {e}") from None
                except BaseException as e:  # noqa: BLE001
                    raise MCPError(f"tool call failed: {e}") from None
                if not self._is_input_required(result):
                    break
                input_responses, request_state = \
                    await self._resolve_input_required(session, tool, result)
            if self._is_input_required(result):
                raise MCPError(
                    f"{tool} still requires input after 4 rounds (MRTR)")
        finally:
            await self._safe_close(session)
            await self._safe_close(ctx)
        return self._result_dict(result)

    @staticmethod
    def _result_dict(result: Any) -> dict[str, Any]:
        texts: list[str] = []
        for c in getattr(result, "content", []) or []:
            txt = getattr(c, "text", None)
            if txt is not None:
                texts.append(txt)
        structured = (getattr(result, "structuredContent", None)
                      or getattr(result, "structured_content", None))
        return {
            "text": "\n".join(texts),
            "structured": structured,
            "isError": bool(getattr(result, "isError",
                                    getattr(result, "is_error", False))),
        }

    async def a_all_tools(self, only_enabled: bool = True) -> list[dict[str, Any]]:
        """Aggregate tools across servers, each namespaced by server id/name."""
        out: list[dict[str, Any]] = []
        for s in self.list_servers():
            if only_enabled and not s.get("enabled"):
                continue
            try:
                tools = await self.a_list_tools(s["id"])
            except MCPError:
                continue
            for t in tools:
                out.append({
                    "server_id": s["id"],
                    "server_name": s["name"],
                    **t,
                })
        return out

    # -------------------------------------------- external config import
    def import_external_configs(self, paths: list[str] | None = None) -> dict[str, Any]:
        """Import MCP servers defined by Claude Code / Codex / Cursor configs.

        Only adds servers that do not already exist (case-insensitive name).
        Never raises for a bad/missing file; each file's status is reported.
        """
        result: dict[str, Any] = {
            "files": [], "added": [], "skipped": [], "errors": [],
        }
        targets = paths if paths is not None else _default_external_configs()
        for raw_path in targets:
            path = str(Path(raw_path).expanduser())
            entry: dict[str, Any] = {"path": path, "status": "missing", "added": 0}
            result["files"].append(entry)
            if not Path(path).is_file():
                continue
            try:
                servers = parse_external_mcp_config(path)
            except Exception as e:  # noqa: BLE001 - report per-file, keep going
                entry["status"] = "error"
                result["errors"].append(f"{path}: {e}")
                continue
            entry["status"] = "ok"
            entry["entries"] = len(servers)
            for srv in servers:
                try:
                    self.add_server(
                        srv["name"], srv["transport"], srv.get("url", ""),
                        srv.get("enabled", True),
                        command=srv.get("command", ""),
                        args=srv.get("args") or [],
                        env=srv.get("env") or {},
                        cwd=srv.get("cwd", ""),
                    )
                    result["added"].append(srv["name"])
                    entry["added"] += 1
                except MCPConfigError as e:
                    result["skipped"].append({"name": srv["name"], "reason": str(e)})
        return result

    # ------------------------------------------------- interactive input (MRTR)
    def list_pending_inputs(self) -> list[dict[str, Any]]:
        """MRTR requests currently waiting for a user answer (oldest first)."""
        with self._input_lock:
            return [dict(v) for v in self._pending_inputs.values()]

    def submit_input(self, request_id: str, action: str,
                     content: dict[str, Any] | None = None) -> dict[str, Any]:
        """Answer a pending MRTR request.  Raises MCPConfigError if unknown."""
        if action not in ("accept", "decline", "cancel"):
            raise MCPConfigError("action must be accept, decline or cancel")
        with self._input_lock:
            if request_id not in self._pending_inputs:
                raise MCPConfigError(f"input request not found: {request_id}")
            ev = self._input_events.get(request_id)
            self._input_results[request_id] = {
                "action": action, "content": dict(content or {}),
            }
            pending = self._pending_inputs.get(request_id)
        if ev is not None:
            ev.set()
        return {"ok": True, "id": request_id, "action": action,
                "tool": (pending or {}).get("tool", "")}

    async def wait_for_user_input(self, info: dict[str, Any]) -> dict[str, Any] | None:
        """Default UI-backed MRTR handler: park the request, wait for an answer.

        Runs the blocking wait in a worker thread so the sidecar event loop
        keeps serving the polling endpoint.  Returns ``None`` (decline) when
        the timeout passes with no answer.
        """
        rid = "inp_" + uuid.uuid4().hex[:10]
        now = time.time()
        req = {
            "id": rid,
            "tool": str(info.get("tool") or ""),
            "message": str(info.get("message") or ""),
            "requestedSchema": info.get("requestedSchema"),
            "url": info.get("url"),
            "created_at": now,
            "expires_at": now + INPUT_WAIT_TIMEOUT,
        }
        ev = threading.Event()
        with self._input_lock:
            self._pending_inputs[rid] = req
            self._input_events[rid] = ev
        try:
            answered = await asyncio.to_thread(ev.wait, INPUT_WAIT_TIMEOUT)
            with self._input_lock:
                res = self._input_results.pop(rid, None)
            return res if answered else None
        finally:
            with self._input_lock:
                self._pending_inputs.pop(rid, None)
                self._input_events.pop(rid, None)
                self._input_results.pop(rid, None)

    # ------------------------------------------------------------- sync wrappers
    def list_tools_sync(self, server_id: str) -> list[dict[str, Any]]:
        return asyncio.run(self.a_list_tools(server_id))

    def call_sync(self, server_id: str, tool: str,
                  arguments: dict[str, Any] | None) -> dict[str, Any]:
        return asyncio.run(self.a_call(server_id, tool, arguments))

    def all_tools_sync(self) -> list[dict[str, Any]]:
        return asyncio.run(self.a_all_tools())

# ---------------------------------------------------------------------------
# External MCP config import (Claude Code / Codex / Cursor)
# ---------------------------------------------------------------------------
def _default_external_configs() -> list[str]:
    return [
        "~/.claude.json",
        "~/.claude/settings.json",
        "~/.codex/config.toml",
        "~/.cursor/mcp.json",
    ]


def _server_from_entry(name: str, raw: dict[str, Any]) -> dict[str, Any] | None:
    """Normalise one third-party mcpServers entry to add_server kwargs."""
    nm = str(name or "").strip()
    if not nm or not isinstance(raw, dict):
        return None
    url = str(raw.get("url") or raw.get("serverUrl") or "").strip()
    command = str(raw.get("command") or "").strip()
    enabled = raw.get("enabled", raw.get("disabled") is not True)
    if url and not command:
        transport = "sse" if url.rstrip("/").endswith("/sse") else "streamable-http"
        # Claude Code's type field wins when present.
        typ = str(raw.get("type") or raw.get("transport") or "").lower()
        if typ in VALID_TRANSPORTS:
            transport = typ
        return {"name": nm, "transport": transport, "url": url,
                "enabled": bool(enabled)}
    if command:
        args = raw.get("args") or []
        if isinstance(args, str):
            args = args.split()
        env = raw.get("env") or {}
        if not isinstance(env, dict):
            env = {}
        return {
            "name": nm, "transport": "stdio", "command": command,
            "args": [str(a) for a in args],
            "env": {str(k): str(v) for k, v in env.items()},
            "cwd": str(raw.get("cwd") or ""),
            "enabled": bool(enabled),
        }
    return None


def parse_external_mcp_config(path: str | Path) -> list[dict[str, Any]]:
    """Read one Claude Code / Cursor JSON or Codex TOML config file."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    found: list[dict[str, Any]] = []
    if p.suffix.lower() == ".toml":
        import tomllib
        data = tomllib.loads(text)
        table = data.get("mcp_servers") or data.get("mcpServers") or {}
        if isinstance(table, dict):
            for name, raw in table.items():
                srv = _server_from_entry(name, raw)
                if srv:
                    found.append(srv)
        return found
    data = json.loads(text)
    if not isinstance(data, dict):
        return []
    groups: list[dict[str, Any]] = []
    if isinstance(data.get("mcpServers"), dict):
        groups.append(data["mcpServers"])
    # ~/.claude.json may also hold per-project server tables.
    projects = data.get("projects")
    if isinstance(projects, dict):
        for proj in projects.values():
            if isinstance(proj, dict) and isinstance(proj.get("mcpServers"), dict):
                groups.append(proj["mcpServers"])
    seen: set[str] = set()
    for grp in groups:
        for name, raw in grp.items():
            srv = _server_from_entry(name, raw)
            if srv and srv["name"].lower() not in seen:
                seen.add(srv["name"].lower())
                found.append(srv)
    return found
