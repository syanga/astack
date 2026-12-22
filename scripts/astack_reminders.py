from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import pwd
import select
import shlex
import shutil
import subprocess
import tempfile
import time
from typing import Callable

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


def probe_codex_hooks(hooks_path: Path, rendered: str | None = None) -> list[dict] | None:
    if not shutil.which("codex"):
        return None
    if rendered is not None:
        payload = rendered.encode("utf-8")
    elif hooks_path.exists():
        payload = hooks_path.read_bytes()
    else:
        return None

    with tempfile.TemporaryDirectory(prefix="astack-codex-probe-") as tmp:
        tmp_dir = Path(tmp).resolve()
        tmp_hooks = tmp_dir / "hooks.json"
        tmp_hooks.write_bytes(payload)
        real_config = hooks_path.parent / "config.toml"
        if real_config.exists():
            config_text = real_config.read_text(encoding="utf-8")
            for old in {str(hooks_path), str(hooks_path.resolve())}:
                config_text = config_text.replace(old + ":", str(tmp_hooks) + ":")
            (tmp_dir / "config.toml").write_text(config_text, encoding="utf-8")

        env = dict(os.environ, CODEX_HOME=str(tmp_dir))
        process = subprocess.Popen(
            ["codex", "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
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
                        found.append(hook)
            return found
        finally:
            try:
                if process.stdin:
                    process.stdin.close()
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


def commands_from_groups(groups: object) -> set[str]:
    commands = set()
    if not isinstance(groups, list):
        return commands
    for group in groups:
        if not isinstance(group, dict):
            continue
        for hook in group.get("hooks", []):
            if isinstance(hook, dict) and isinstance(hook.get("command"), str):
                commands.add(hook["command"])
    return commands


def installed_codex_hooks(state: dict) -> tuple[Path | None, set[str]]:
    codex_settings = state.get("settings", {}).get("codex", {})
    if not isinstance(codex_settings, dict):
        return None, set()
    for filename, record in codex_settings.items():
        path = Path(filename)
        if path.name != "hooks.json" or not isinstance(record, dict):
            continue
        commands = set()
        for entry in (record.get("keys") or {}).values():
            if isinstance(entry, dict):
                commands |= commands_from_groups(entry.get("entries"))
        if commands:
            return path, commands
    return None, set()


def format_pending_events(hooks: list[dict]) -> str:
    counts = Counter(CODEX_EVENT_LABELS.get(h.get("eventName", ""), h.get("eventName", "Hook")) for h in hooks)
    return ", ".join("{} {}".format(count, name) for name, count in sorted(counts.items()))


def codex_hooks_step(
    state: dict,
    host: Host,
    codex_hooks_changed: bool = False,
    codex_hooks_preview: tuple[Path, str, set[str]] | None = None,
) -> list[str]:
    if codex_hooks_preview is not None:
        hooks_path, rendered, owned_commands = codex_hooks_preview
    else:
        hooks_path, owned_commands = installed_codex_hooks(state)
        rendered = None
    if hooks_path is None or not owned_commands:
        return todo("Codex hook trust", CODEX_HOOKS_README, CODEX_TRUST_STEPS) if codex_hooks_changed else []

    probed = None
    if host.codex_hooks is not None:
        try:
            probed = host.codex_hooks(hooks_path, rendered)
        except Exception:
            probed = None
    if probed is not None:
        ours = [
            hook for hook in probed
            if hook.get("handlerType") == "command" and hook.get("command") in owned_commands
        ]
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
    codex_hooks_preview: tuple[Path, str, set[str]] | None = None,
) -> list[str]:
    machine = host or real_host()
    return (
        best_effort(lambda: codex_hooks_step(state, machine, codex_hooks_changed, codex_hooks_preview))
        + best_effort(lambda: guard_step(machine))
        + best_effort(lambda: router_steps(state, machine))
    )
