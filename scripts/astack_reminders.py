from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import pwd
import re
import select
import shlex
import shutil
import subprocess
import tempfile
import time
from typing import Callable

from _vendor.tomllib import loads as toml_loads
import astack_settings
import claude_router
import memory_guard

INSTALLER = Path(__file__).resolve().parent.parent / "install.sh"
GUARD_README = "README.md#remove-the-memory-guard"
ROUTER_README = "README.md#install-the-optional-claude-router"
CODEX_HOOKS_README = "README.md#trust-codex-hooks"
CODEX_PROBE_TIMEOUT = 5.0
CODEX_EVENT_LABELS = {
    "preToolUse": "PreToolUse",
    "postToolUse": "PostToolUse",
    "permissionRequest": "PermissionRequest",
    "sessionStart": "SessionStart",
    "sessionEnd": "SessionEnd",
    "userPromptSubmit": "UserPromptSubmit",
    "preCompact": "PreCompact",
    "postCompact": "PostCompact",
    "subagentStart": "SubagentStart",
    "subagentStop": "SubagentStop",
    "stop": "Stop",
    "interrupt": "Interrupt",
}
CODEX_TRUST_STEPS = (
    "Run `codex`, enter `/hooks`, select each untrusted or modified `astack:` hook, "
    "and trust it (or open Settings > Hooks in the Codex Desktop app)."
)


@dataclass(frozen=True)
class Host:
    guard: memory_guard.Host
    linger_dir: Path
    codex_hooks: Callable[[Path, str | None], list[dict] | None] | None = None


def _read_rpc_response(stream, target_id: int, deadline: float, buffer: bytearray) -> dict | None:
    fd = stream.fileno()
    while True:
        newline = buffer.find(b"\n")
        if newline >= 0:
            raw = bytes(buffer[:newline])
            del buffer[:newline + 1]
            if not raw.strip():
                continue
            try:
                message = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            if isinstance(message, dict) and message.get("id") == target_id:
                return message
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        ready, _, _ = select.select([fd], [], [], remaining)
        if not ready:
            return None
        chunk = os.read(fd, 65536)
        if not chunk:
            return None
        buffer.extend(chunk)


def _to_snake_case(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _is_inside(path: Path, forbidden_dirs: list[Path]) -> bool:
    try:
        resolved = path.resolve()
    except (OSError, ValueError):
        return True
    ancestors = (resolved, *resolved.parents)
    for forbidden in forbidden_dirs:
        try:
            resolved_forbidden = forbidden.resolve()
        except (OSError, ValueError):
            continue
        forbidden_exists = resolved_forbidden.exists()
        for ancestor in ancestors:
            if ancestor == resolved_forbidden:
                return True
            if forbidden_exists:
                try:
                    if os.path.samefile(ancestor, resolved_forbidden):
                        return True
                except OSError:
                    pass
    return False


def _probe_temp_dir(codex_home: Path) -> str | None:
    forbidden_dirs = [codex_home]
    try:
        forbidden_dirs.append(Path.home() / ".codex")
    except RuntimeError:
        pass
    env_codex_home = os.environ.get("CODEX_HOME")
    if env_codex_home:
        try:
            forbidden_dirs.append(Path(env_codex_home).expanduser())
        except RuntimeError:
            pass
    raw_candidates = [os.environ.get(name) for name in ("TMPDIR", "TEMP", "TMP")]
    raw_candidates.extend(["/tmp", "/var/tmp"])
    seen: set[Path] = set()
    for raw in raw_candidates:
        if not raw:
            continue
        try:
            resolved = Path(raw).resolve()
        except (OSError, ValueError):
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if _is_inside(resolved, forbidden_dirs):
            continue
        if resolved.is_dir() and os.access(resolved, os.W_OK | os.X_OK):
            return str(resolved)
    return None


def _build_probe_config(real_config: Path, hooks_path: Path, tmp_hooks: Path) -> str | None:
    if not real_config.exists():
        return ""
    try:
        parsed = toml_loads(real_config.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    lines: list[str] = []
    features = parsed.get("features")
    if isinstance(features, dict):
        feature_lines = [
            "{} = {}".format(name, "true" if features[name] else "false")
            for name in ("hooks", "codex_hooks")
            if isinstance(features.get(name), bool)
        ]
        if feature_lines:
            lines.append("[features]")
            lines.extend(feature_lines)
            lines.append("")
    hooks = parsed.get("hooks")
    state = hooks.get("state") if isinstance(hooks, dict) else None
    if isinstance(state, dict):
        expected_prefix = str(hooks_path.resolve()) + ":"
        tmp_prefix = str(tmp_hooks) + ":"
        for raw_key, entry in state.items():
            if not isinstance(raw_key, str) or not isinstance(entry, dict):
                continue
            if not raw_key.startswith(expected_prefix):
                continue
            suffix = raw_key[len(expected_prefix):]
            entry_lines = []
            if isinstance(entry.get("trusted_hash"), str):
                entry_lines.append("trusted_hash = {}".format(json.dumps(entry["trusted_hash"], ensure_ascii=False)))
            if isinstance(entry.get("enabled"), bool):
                entry_lines.append("enabled = {}".format("true" if entry["enabled"] else "false"))
            if entry_lines:
                lines.append("[hooks.state.{}]".format(json.dumps(tmp_prefix + suffix, ensure_ascii=False)))
                lines.extend(entry_lines)
                lines.append("")
    return "\n".join(lines)


def probe_codex_hooks(hooks_path: Path, rendered: str | None = None) -> list[dict] | None:
    if not shutil.which("codex"):
        return None
    if rendered is not None:
        payload = rendered.encode("utf-8")
    elif hooks_path.exists():
        payload = hooks_path.read_bytes()
    else:
        return None
    temp_root = _probe_temp_dir(hooks_path.parent)
    if temp_root is None:
        return None

    with tempfile.TemporaryDirectory(prefix="astack-codex-probe-", dir=temp_root) as tmp:
        tmp_dir = Path(tmp).resolve()
        tmp_hooks = tmp_dir / "hooks.json"
        tmp_hooks.write_bytes(payload)
        probe_config = _build_probe_config(hooks_path.parent / "config.toml", hooks_path, tmp_hooks)
        if probe_config is None:
            return None
        if probe_config:
            (tmp_dir / "config.toml").write_text(probe_config, encoding="utf-8")

        env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("CODEX_") and key not in ("TMPDIR", "TEMP", "TMP")
        }
        env["CODEX_HOME"] = str(tmp_dir)
        env["TMPDIR"] = str(tmp_dir)
        process = subprocess.Popen(
            ["codex", "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(tmp_dir),
            env=env,
        )
        try:
            deadline = time.monotonic() + CODEX_PROBE_TIMEOUT
            buffer = bytearray()

            def send(message: dict) -> None:
                assert process.stdin is not None
                process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
                process.stdin.flush()

            send({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"clientInfo": {"name": "astack-install", "version": "0.1"}},
            })
            init = _read_rpc_response(process.stdout, 1, deadline, buffer)
            if not init or "result" not in init:
                return None
            send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
            send({"jsonrpc": "2.0", "id": 2, "method": "hooks/list", "params": {"cwds": [str(tmp_dir)]}})
            listing = _read_rpc_response(process.stdout, 2, deadline, buffer)
            if not listing or "result" not in listing:
                return None
            entries = listing["result"].get("data")
            if not isinstance(entries, list):
                return None
            found = []
            tmp_prefix = str(tmp_hooks) + ":"
            resolved_hooks = str(hooks_path.resolve())
            resolved_prefix = resolved_hooks + ":"
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                if entry.get("errors"):
                    return None
                for hook in entry.get("hooks", []):
                    if not isinstance(hook, dict):
                        continue
                    source = hook.get("sourcePath")
                    if isinstance(source, str) and Path(source).resolve() == tmp_hooks:
                        normalized = dict(hook)
                        normalized["sourcePath"] = resolved_hooks
                        key = normalized.get("key")
                        if isinstance(key, str):
                            for prefix in (tmp_prefix, source + ":"):
                                if key.startswith(prefix):
                                    normalized["key"] = resolved_prefix + key[len(prefix):]
                                    break
                        found.append(normalized)
            return found
        finally:
            try:
                if process.stdin:
                    process.stdin.close()
            except OSError:
                pass
            try:
                if process.stdout:
                    process.stdout.close()
            except OSError:
                pass
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)


def real_host() -> Host:
    # loginctl enable-linger USER creates the file USER here, and systemd-logind reads it at boot.
    return Host(
        guard=memory_guard.real_host(),
        linger_dir=Path("/var/lib/systemd/linger"),
        codex_hooks=probe_codex_hooks,
    )


def todo(name: str, readme: str, command: str) -> list[str]:
    return ["TODO {} ({}):".format(name, readme), "     " + command]


def guard_step(host: Host) -> list[str]:
    if not memory_guard.installed(host.guard):
        return []
    script = shlex.quote(str(Path(memory_guard.__file__).resolve()))
    return todo("memory guard uninstall", GUARD_README, "sudo python3 {} uninstall".format(script))


def linger_step(layout: dict, host: Host) -> list[str]:
    if layout["manager"] != "systemd" or (host.linger_dir / pwd.getpwuid(os.getuid()).pw_name).exists():
        return []
    return todo("claude-router linger", ROUTER_README, 'sudo loginctl enable-linger "$USER"')


def setup_step(layout: dict) -> list[str]:
    state_dir = Path(layout["state"])
    if (claude_router.read_journal(state_dir) or {}).get("phase") == "active":
        return []
    config = state_dir / "config.json"
    enrolled = config.exists() and bool(json.loads(config.read_text(encoding="utf-8")).get("accounts"))
    return todo("claude-router setup", ROUTER_README,
                "claude-router setup" if enrolled else "claude-router setup -account NAME")


def router_steps(state: dict, host: Host) -> list[str]:
    record = state.get("components", {}).get(claude_router.NAME, {})
    layout = record.get("layout")
    if not layout:
        return ["OPTIONAL claude-router is not installed ({})".format(ROUTER_README)]
    if record.get("pending"):
        command = "{} --component {}".format(shlex.quote(str(INSTALLER)), claude_router.NAME)
        return todo("claude-router install", ROUTER_README, command)
    return best_effort(lambda: linger_step(layout, host)) + best_effort(lambda: setup_step(layout))


def best_effort(step: Callable[[], list[str]]) -> list[str]:
    try:
        return step()
    except Exception:
        return []


def installed_codex_hooks(state: dict) -> tuple[Path | None, dict]:
    codex_settings = state.get("settings", {}).get("codex", {})
    if not isinstance(codex_settings, dict):
        return None, {}
    for filename, record in codex_settings.items():
        path = Path(filename)
        if path.name != "hooks.json" or not isinstance(record, dict):
            continue
        keys = record.get("keys")
        if isinstance(keys, dict) and keys:
            return path, keys
    return None, {}


def expected_codex_hook_keys(hooks_path: Path, rendered: str | None, owned_keys: dict) -> set[str]:
    if rendered is not None:
        text = rendered
    elif hooks_path.exists():
        text = hooks_path.read_text(encoding="utf-8")
    else:
        return set()
    document = json.loads(text)
    hooks_table = document.get("hooks") if isinstance(document, dict) else None
    if not isinstance(hooks_table, dict):
        return set()
    suffixes: set[str] = set()
    for raw_key, entry in owned_keys.items():
        try:
            key_path = json.loads(raw_key)
        except ValueError:
            continue
        if not (isinstance(key_path, list) and len(key_path) == 2 and key_path[0] == "hooks" and isinstance(key_path[1], str)):
            continue
        event = key_path[1]
        owned_groups = entry.get("entries") if isinstance(entry, dict) else None
        actual_groups = hooks_table.get(event)
        if not isinstance(owned_groups, list) or not isinstance(actual_groups, list):
            continue
        snake_event = _to_snake_case(event)
        matched_indices: set[int] = set()
        for owned_group in owned_groups:
            for group_index, actual_group in enumerate(actual_groups):
                if group_index in matched_indices:
                    continue
                if astack_settings.same(actual_group, owned_group):
                    matched_indices.add(group_index)
                    handlers = actual_group.get("hooks") if isinstance(actual_group, dict) else None
                    if isinstance(handlers, list):
                        for handler_index, handler in enumerate(handlers):
                            if isinstance(handler, dict):
                                suffixes.add(":{}:{}:{}".format(snake_event, group_index, handler_index))
                    break
    bases = {str(hooks_path), str(hooks_path.resolve())}
    return {base + suffix for base in bases for suffix in suffixes}


def format_pending_events(hooks: list[dict]) -> str:
    counts = Counter(CODEX_EVENT_LABELS.get(h.get("eventName", ""), h.get("eventName", "Hook")) for h in hooks)
    return ", ".join("{} {}".format(count, name) for name, count in sorted(counts.items()))


def codex_hooks_step(
    state: dict,
    host: Host,
    codex_hooks_changed: bool = False,
    codex_hooks_preview: tuple[Path, str | None, dict] | None = None,
) -> list[str]:
    if codex_hooks_preview is not None:
        hooks_path, rendered, owned_keys = codex_hooks_preview
    else:
        hooks_path, owned_keys = installed_codex_hooks(state)
        rendered = None
    if hooks_path is None or not owned_keys:
        return todo("Codex hook trust", CODEX_HOOKS_README, CODEX_TRUST_STEPS) if codex_hooks_changed else []
    expected_keys = expected_codex_hook_keys(hooks_path, rendered, owned_keys)
    if not expected_keys:
        return todo("Codex hook trust", CODEX_HOOKS_README, CODEX_TRUST_STEPS) if codex_hooks_changed else []

    probed = None
    if host.codex_hooks is not None:
        try:
            probed = host.codex_hooks(hooks_path, rendered)
        except Exception:
            probed = None
    if probed is not None:
        ours = [hook for hook in probed if hook.get("key") in expected_keys]
        if ours:
            pending_hooks = [hook for hook in ours if hook.get("trustStatus") not in ("trusted", "managed")]
            if not pending_hooks:
                return []
            noun = "hook needs" if len(pending_hooks) == 1 else "hooks need"
            return [
                "TODO Codex hook trust ({} astack {} approval; {}):".format(
                    len(pending_hooks), noun, CODEX_HOOKS_README),
                "     " + CODEX_TRUST_STEPS,
                "     Pending: " + format_pending_events(pending_hooks),
            ]
    return todo("Codex hook trust", CODEX_HOOKS_README, CODEX_TRUST_STEPS) if codex_hooks_changed else []


def pending(
    state: dict,
    host: Host | None = None,
    codex_hooks_changed: bool = False,
    codex_hooks_preview: tuple[Path, str | None, dict] | None = None,
) -> list[str]:
    machine = host or real_host()
    return (
        best_effort(lambda: codex_hooks_step(state, machine, codex_hooks_changed, codex_hooks_preview))
        + best_effort(lambda: guard_step(machine))
        + best_effort(lambda: router_steps(state, machine))
    )
