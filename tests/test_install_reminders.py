from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import subprocess
import sys
import tempfile
import unittest

from test_claude_router_install import ComponentFixture
from test_install import InstallerFixture
from test_memory_guard import install_guard_as_earlier_versions_did

SOURCE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SOURCE / "scripts"))
import astack_reminders
import claude_router
import memory_guard

ROUTER_README = "README.md#install-the-optional-claude-router"
LINGER = 'sudo loginctl enable-linger "$USER"'
SETUP = "claude-router setup -account NAME"
KILLED_AT_BINARY_RENAME = r'''
import os, runpy, sys
rename = os.replace
def replace(source, destination, **options):
    if os.path.basename(str(destination)) == "claude-router":
        os._exit(137)
    rename(source, destination, **options)
os.replace = replace
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
'''
PRINT_REMINDERS = r'''
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import astack_reminders, memory_guard
root = Path(sys.argv[2])
host = astack_reminders.Host(guard=memory_guard.Host(root), linger_dir=root / "linger")
print("\n".join(astack_reminders.pending(json.loads(sys.argv[3]), host)))
'''


class ReminderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="astack reminders ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        lru_gen = self.root / "sys/kernel/mm/lru_gen"
        lru_gen.mkdir(parents=True)
        (lru_gen / "enabled").write_text("0x0007\n")
        (lru_gen / "min_ttl_ms").write_text("0\n")
        self.guard = memory_guard.Host(self.root)
        linger_dir = self.root / "var/lib/systemd/linger"
        self.linger = linger_dir / pwd.getpwuid(os.getuid()).pw_name
        self.host = astack_reminders.Host(guard=self.guard, linger_dir=linger_dir)
        self.router_state = self.root / "router state"
        self.router_state.mkdir()

    def pending(self, state=None):
        return "\n".join(astack_reminders.pending(state or {"targets": {}}, self.host))

    def guard_command(self, output):
        commands = [shlex.split(line) for line in output.splitlines() if "memory_guard.py" in line]
        return commands[0] if commands else None

    def setup_command(self, output):
        commands = [line.strip() for line in output.splitlines() if line.strip().startswith("claude-router setup")]
        return commands[0] if commands else None

    def installed_router(self, manager):
        layout = {"data": str(self.root / "router data"), "state": str(self.router_state), "manager": manager,
                  "service": "dev.astack.claude-router", "descriptor": None}
        return {"targets": {}, "components": {"claude-router": {"layout": layout}}}

    def activate(self):
        claude_router.write_journal(self.router_state, {"phase": "active", "settings": str(self.root / "settings.json")})

    def test_guard_reminder_gives_the_uninstall_command_while_the_guard_is_installed(self):
        self.assertIsNone(self.guard_command(self.pending()))

        install_guard_as_earlier_versions_did(self.root, before=0)
        command = self.guard_command(self.pending())
        self.assertEqual(command, ["sudo", "python3", str(SOURCE / "scripts/memory_guard.py"), "uninstall"])

        with redirect_stdout(io.StringIO()):
            memory_guard.uninstall(self.guard, dry_run=False)
        self.assertIsNone(self.guard_command(self.pending()))

    def test_router_that_is_not_installed_gets_one_line_that_calls_it_optional(self):
        lines = [line for line in self.pending().splitlines() if "claude-router" in line]

        self.assertEqual(len(lines), 1)
        self.assertIn("optional", lines[0].lower())
        self.assertIn(ROUTER_README, lines[0])

    def test_installed_systemd_router_names_linger_then_setup_until_each_is_done(self):
        state = self.installed_router("systemd")
        output = self.pending(state)
        self.assertLess(output.index(LINGER), output.index(SETUP))

        self.linger.parent.mkdir(parents=True)
        self.linger.touch()
        output = self.pending(state)
        self.assertNotIn(LINGER, output)
        self.assertIn(SETUP, output)

        self.activate()
        self.assertNotIn("claude-router", self.pending(state))

    def test_only_a_systemd_router_names_linger(self):
        self.assertIn(LINGER, self.pending(self.installed_router("systemd")))

        output = self.pending(self.installed_router("launchd"))
        self.assertIn(SETUP, output)
        self.assertNotIn(LINGER, output)

    def test_a_router_install_with_pending_writes_names_neither_linger_nor_setup(self):
        state = self.installed_router("systemd")
        record = state["components"]["claude-router"]
        record["pending"] = {str(self.root / "router data/bin/claude-router"): "sha256 of the unfinished write"}
        output = self.pending(state)
        self.assertIn("--component claude-router", output)
        self.assertNotIn(LINGER, output)
        self.assertNotIn(SETUP, output)

        record["pending"] = {}
        output = self.pending(state)
        self.assertNotIn("--component claude-router", output)
        self.assertIn(LINGER, output)
        self.assertIn(SETUP, output)

    def test_setup_reminder_reuses_the_accounts_that_config_json_lists(self):
        state = self.installed_router("launchd")
        config = self.router_state / "config.json"
        for text in ("{}", json.dumps({"accounts": []})):
            config.write_text(text)
            self.assertEqual(self.setup_command(self.pending(state)), SETUP)

        config.write_text(json.dumps({"accounts": [{"id": "work", "capacity": 1}]}))
        self.assertEqual(self.setup_command(self.pending(state)), "claude-router setup")

    def test_a_machine_with_every_step_done_gets_no_reminders(self):
        state = self.installed_router("systemd")
        self.assertNotEqual(self.pending(state), "")

        self.linger.parent.mkdir(parents=True)
        self.linger.touch()
        self.activate()

        self.assertEqual(astack_reminders.pending(state, self.host), [])

    def test_a_reminder_that_cannot_read_its_state_leaves_the_others(self):
        install_guard_as_earlier_versions_did(self.root, before=0)
        (self.router_state / "config.json").write_text("[]")
        output = self.pending(self.installed_router("systemd"))

        self.assertIsNone(self.setup_command(output))
        self.assertIsNotNone(self.guard_command(output))
        self.assertIn(LINGER, output)

    def test_a_linger_check_that_cannot_read_the_layout_leaves_the_setup_reminder(self):
        output = self.pending({"targets": {}, "components": {"claude-router": {"layout": {"state": str(self.router_state)}}}})

        self.assertNotIn(LINGER, output)
        self.assertEqual(self.setup_command(output), SETUP)

    def test_a_malformed_router_record_leaves_the_guard_reminder(self):
        install_guard_as_earlier_versions_did(self.root, before=0)
        for components in (None, {"claude-router": {"layout": "x"}}):
            output = self.pending({"targets": {}, "components": components})
            self.assertIsNotNone(self.guard_command(output), components)

    def test_codex_hook_trust_reminder_detects_untrusted_and_modified_hooks(self):
        hooks_path = self.root / ".codex/hooks.json"
        state = {
            "targets": {},
            "settings": {
                "codex": {
                    str(hooks_path): {
                        "keys": {
                            json.dumps(["hooks", "PreToolUse"]): {
                                "entries": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "cmd-pre"}]}]
                            },
                            json.dumps(["hooks", "Stop"]): {
                                "entries": [{"hooks": [{"type": "command", "command": "cmd-stop"}]}]
                            },
                        }
                    }
                }
            },
        }

        def host_with(probed):
            return astack_reminders.Host(guard=self.guard, linger_dir=self.linger.parent, codex_hooks=lambda p, r: probed)

        # Untrusted and modified astack hooks still warn even when hooks.json did not change this run.
        output = "\n".join(astack_reminders.pending(
            state,
            host_with([
                {"handlerType": "command", "command": "cmd-pre", "eventName": "preToolUse", "trustStatus": "untrusted", "enabled": True},
                {"handlerType": "command", "command": "cmd-stop", "eventName": "stop", "trustStatus": "modified", "enabled": True},
                {"handlerType": "command", "command": "user-other", "eventName": "stop", "trustStatus": "untrusted", "enabled": True},
            ]),
            codex_hooks_changed=False,
        ))
        self.assertIn("2 astack hooks need approval", output)
        self.assertIn("README.md#trust-codex-hooks", output)
        self.assertIn("1 PreToolUse, 1 Stop", output)

        # Trusted or managed astack hooks stay quiet even if a user hook is untrusted or an astack hook is disabled.
        quiet = "\n".join(astack_reminders.pending(
            state,
            host_with([
                {"handlerType": "command", "command": "cmd-pre", "eventName": "preToolUse", "trustStatus": "trusted", "enabled": False},
                {"handlerType": "command", "command": "cmd-stop", "eventName": "stop", "trustStatus": "managed", "enabled": True},
                {"handlerType": "command", "command": "user-other", "eventName": "stop", "trustStatus": "untrusted", "enabled": True},
            ]),
            codex_hooks_changed=True,
        ))
        self.assertNotIn("Codex hook trust", quiet)

        # Probe failure falls back to codex_hooks_changed without breaking other reminders.
        failing_host = astack_reminders.Host(
            guard=self.guard, linger_dir=self.linger.parent,
            codex_hooks=lambda p, r: (_ for _ in ()).throw(RuntimeError("boom")),
        )
        fallback = "\n".join(astack_reminders.pending(state, failing_host, codex_hooks_changed=True))
        self.assertIn("TODO Codex hook trust (README.md#trust-codex-hooks):", fallback)
        self.assertNotIn("Codex hook trust", "\n".join(astack_reminders.pending(state, failing_host, codex_hooks_changed=False)))

    def test_every_readme_link_names_a_readme_section(self):
        install_guard_as_earlier_versions_did(self.root, before=0)
        output = self.pending() + "\n" + self.pending(self.installed_router("systemd")) + "\n" + "\n".join(
            astack_reminders.pending({"targets": {}}, self.host, codex_hooks_changed=True))
        headings = re.findall(r"^#+ (.+)$", (SOURCE / "README.md").read_text(encoding="utf-8"), re.MULTILINE)
        anchors = {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}
        linked = set(re.findall(r"README\.md#([\w-]+)", output))

        self.assertEqual(len(linked), 3)
        self.assertLessEqual(linked, anchors)


class InstallerReminderTests(InstallerFixture):
    def test_install_and_preview_print_reminders_after_the_result_and_uninstall_prints_none(self):
        for arguments in (("--dry-run",), ()):
            lines = self.run_installer("--target", "claude", *arguments).stdout.splitlines()
            done = next(i for i, line in enumerate(lines) if line.endswith("complete for claude."))
            self.assertIn(ROUTER_README, "\n".join(lines[done + 1:]))

        result = self.run_installer("--target", "claude", command="uninstall")
        self.assertIn("Uninstall complete for claude.", result.stdout)
        self.assertNotIn("README.md#", result.stdout)

    def test_the_guard_command_names_this_checkout_even_when_its_path_has_spaces(self):
        host_files = self.root / "host files"
        install_guard_as_earlier_versions_did(host_files, before=0)
        result = subprocess.run([sys.executable, "-c", PRINT_REMINDERS, str(self.repo / "scripts"), str(host_files),
                                 json.dumps({"targets": {}})], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

        commands = [shlex.split(line) for line in result.stdout.splitlines() if "memory_guard.py" in line]
        script = (self.repo / "scripts/memory_guard.py").resolve()
        self.assertEqual(commands, [["sudo", "python3", str(script), "uninstall"]])


class InterruptedRouterInstallTests(ComponentFixture):
    def test_an_interrupted_router_install_names_the_install_again_instead_of_setup(self):
        killed = subprocess.run(
            [sys.executable, "-c", KILLED_AT_BINARY_RENAME, str(self.repo / "scripts/manage.py"),
             "install", "--home", str(self.home), "--component", "claude-router"],
            cwd=str(self.root), capture_output=True, text=True, env=self.env)
        self.assertEqual(killed.returncode, 137, killed.stderr)
        self.assertFalse((self.data / "bin/claude-router").exists())

        output = self.run_installer("--target", "claude", env=self.env).stdout
        commands = [shlex.split(line) for line in output.splitlines() if "--component" in line]
        self.assertEqual(commands, [[str((self.repo / "install.sh").resolve()), "--component", "claude-router"]])
        self.assertNotIn("claude-router setup", output)

        self.component()
        output = self.run_installer("--target", "claude", env=self.env).stdout
        self.assertIn(SETUP, output)
        self.assertNotIn("--component", output)


FAKE_CODEX = r'''#!{python}
import hashlib, json, os, sys
from pathlib import Path

if sys.argv[1:4] != ["app-server", "--listen", "stdio://"]:
    sys.exit(2)

codex_home = Path(os.environ["CODEX_HOME"]).resolve()
hooks_path = codex_home / "hooks.json"
config_path = codex_home / "config.toml"
trusted = set()
if config_path.exists():
    for line in config_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# fake-trusted:"):
            trusted.add(line.split(":", 1)[1].strip())

EVENT_MAP = {{"PreToolUse": "preToolUse", "SessionStart": "sessionStart", "Stop": "stop"}}

for raw in sys.stdin:
    msg = json.loads(raw)
    method = msg.get("method")
    if method == "initialize":
        print(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "result": {{}}}}), flush=True)
    elif method == "hooks/list":
        data = json.loads(hooks_path.read_text(encoding="utf-8")) if hooks_path.exists() else {{}}
        hooks = []
        for event, groups in data.get("hooks", {{}}).items():
            for group in groups:
                for hook in group.get("hooks", []):
                    digest = hashlib.sha256(json.dumps(hook, sort_keys=True).encode()).hexdigest()
                    status = "trusted" if digest in trusted else "untrusted"
                    hooks.append({{
                        "handlerType": hook.get("type", "command"),
                        "command": hook.get("command", ""),
                        "eventName": EVENT_MAP.get(event, event),
                        "sourcePath": str(hooks_path),
                        "statusMessage": hook.get("statusMessage"),
                        "trustStatus": status,
                        "enabled": True,
                    }})
        print(json.dumps({{"jsonrpc": "2.0", "id": msg["id"], "result": {{"data": [{{"cwd": str(codex_home), "hooks": hooks, "errors": [], "warnings": []}}]}}}}), flush=True)
'''


class CodexHookReminderTests(InstallerFixture):
    def fake_codex_env(self):
        fake_bin = self.root / "fake-codex-bin"
        fake_bin.mkdir(exist_ok=True)
        codex_bin = fake_bin / "codex"
        codex_bin.write_text(FAKE_CODEX.format(python=sys.executable), encoding="utf-8")
        codex_bin.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([str(fake_bin), str(Path(sys.executable).parent), "/usr/bin", "/bin"])
        return env

    def no_codex_env(self):
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), "/usr/bin", "/bin"])
        return env

    def trust_installed_hooks_in_fake_codex(self):
        hooks_path = self.home / ".codex/hooks.json"
        data = json.loads(hooks_path.read_text(encoding="utf-8"))
        lines = []
        for groups in data.get("hooks", {}).values():
            for group in groups:
                for hook in group.get("hooks", []):
                    digest = hashlib.sha256(json.dumps(hook, sort_keys=True).encode()).hexdigest()
                    lines.append("# fake-trusted:" + digest)
        (self.home / ".codex/config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_codex_hook_trust_reminder_detects_untrusted_hooks_until_trusted_and_keeps_home_clean(self):
        env = self.fake_codex_env()
        self.assertNotIn("Codex hook trust", self.run_installer("--target", "claude", env=env).stdout)

        preview = self.run_installer("--target", "codex", "--dry-run", env=env).stdout
        self.assertIn("10 astack hooks need approval", preview)
        self.assertIn("1 PreToolUse, 8 SessionStart, 1 Stop", preview)
        self.assertFalse((self.home / ".codex").exists())

        first = self.run_installer("--target", "codex", env=env).stdout
        self.assertIn("10 astack hooks need approval", first)
        self.assertEqual(sorted(p.name for p in (self.home / ".codex").iterdir()), ["AGENTS.md", "hooks.json"])

        # Still untrusted on a repeat install -> reminder stays visible.
        second = self.run_installer("--target", "codex", env=env).stdout
        self.assertIn("10 astack hooks need approval", second)

        # Once trusted -> reminder disappears.
        self.trust_installed_hooks_in_fake_codex()
        third = self.run_installer("--target", "codex", env=env).stdout
        self.assertNotIn("Codex hook trust", third)

        # Updating a hook triggers the reminder again until re-trusted.
        (self.repo / "settings/codex-hooks.json").write_text(json.dumps(
            {"hooks": {"Stop": {"$entries": [{"hooks": [{"type": "command", "command": "true"}]}]}}}))
        fourth = self.run_installer("--target", "codex", env=env).stdout
        self.assertIn("1 astack hook needs approval", fourth)
        self.assertIn("1 Stop", fourth)

        self.assertNotIn("Codex hook trust", self.run_installer("--target", "codex", command="uninstall", env=env).stdout)

    def test_codex_hook_trust_reminder_falls_back_to_changed_when_codex_cli_is_absent(self):
        env = self.no_codex_env()
        trust = "TODO Codex hook trust (README.md#trust-codex-hooks)"
        self.assertNotIn(trust, self.run_installer("--target", "claude", env=env).stdout)
        self.assertIn(trust, self.run_installer("--target", "codex", "--dry-run", env=env).stdout)
        self.assertIn(trust, self.run_installer("--target", "codex", env=env).stdout)
        self.assertNotIn(trust, self.run_installer("--target", "codex", env=env).stdout)
        (self.repo / "settings/codex-hooks.json").write_text(json.dumps(
            {"hooks": {"Stop": {"$entries": [{"hooks": [{"type": "command", "command": "true"}]}]}}}))
        self.assertIn(trust, self.run_installer("--target", "codex", env=env).stdout)
        hooks_file = self.home / ".codex/hooks.json"
        existing = json.loads(hooks_file.read_text())
        existing["hooks"]["Stop"].insert(0, {"hooks": [{"type": "command", "command": "mine"}]})
        hooks_file.write_text(json.dumps(existing))
        (self.repo / "settings/codex-hooks.json").write_text(json.dumps({}))
        self.assertNotIn(trust, self.run_installer("--target", "codex", env=env).stdout)
        self.assertNotIn(trust, self.run_installer("--target", "codex", command="uninstall", env=env).stdout)


if __name__ == "__main__":
    unittest.main()
