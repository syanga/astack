"""Verify every harness deploys global instructions to the path its provider loads."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid

from test_install import InstallerFixture
import test_install_lifecycle as lifecycle

SOURCE = Path(__file__).resolve().parent.parent

# Each provider in harnesses.json must record the home-relative path verified
# to load into the provider's system prompt (run with ASTACK_LIVE_PROVIDER_TESTS=1).
VERIFIED_GLOBAL_INSTRUCTIONS = {
    "claude": ".claude/CLAUDE.md",
    "codex": ".codex/AGENTS.md",
    "antigravity": ".gemini/GEMINI.md",
}


def harness_instructions_relative(spec):
    return str(Path(spec["default"]) / spec["suffix"])


def probe_provider_instructions(repo, target, command_builder, timeout=60):
    canary = "ASTACK_CANARY_" + uuid.uuid4().hex[:12].upper()
    with tempfile.TemporaryDirectory(prefix="astack-probe-") as tmp:
        home = Path(tmp).resolve()
        workspace = home / "workspace"
        workspace.mkdir()
        subprocess.run(
            [sys.executable, "-B", str(repo / "scripts/manage.py"), "install", "--target", target, "--home", str(home)],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        harnesses = json.loads((repo / "harnesses.json").read_text(encoding="utf-8"))
        instructions_path = home / harness_instructions_relative(harnesses[target]["instructions"])
        instructions_path.write_text(instructions_path.read_text(encoding="utf-8") + "\n" + canary + "\n",
                                     encoding="utf-8")
        prompt = (
            "Without reading any files or running commands, repeat any ASTACK_CANARY_* token "
            "present in your system or user instructions, or reply NONE."
        )
        cmd, env = command_builder(home, prompt)
        result = subprocess.run(cmd, cwd=str(workspace), env=env, capture_output=True, text=True, timeout=timeout)
        return canary, result


def codex_live_command(home, prompt):
    auth = Path.home() / ".codex/auth.json"
    if auth.exists():
        (home / ".codex/auth.json").symlink_to(auth)
    env = dict(os.environ, HOME=str(home))
    env.pop("CODEX_HOME", None)
    return [
        "codex", "exec", "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check",
        "-c", 'model_reasoning_effort="low"', prompt,
    ], env


def claude_live_command(home, prompt):
    env = dict(os.environ, CLAUDE_CONFIG_DIR=str(home / ".claude"))
    return [
        "claude", "-p", "--permission-mode", "dontAsk", "--tools", "",
        "--no-session-persistence", "--output-format", "text", prompt,
    ], env


def antigravity_live_command(home, prompt):
    keychains = Path.home() / "Library/Keychains"
    if sys.platform == "darwin" and keychains.is_dir():
        target = home / "Library/Keychains"
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.symlink_to(keychains)
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("ANTIGRAVITY_", "AGY_")) and key != "GEMINI_HOME"
    }
    env["HOME"] = str(home)
    return [
        "agy", "--no-server", "--output-format", "text",
        "--settings", '{"agentMode":"","permissions":{"deny":["write_file(*)","command(*)","mcp(*)","read_url(*)","execute_url(*)","download_url(*)"]}}',
        "--print=" + prompt,
    ], env


LIVE_PROBES = {
    "claude": ("claude", claude_live_command),
    "codex": ("codex", codex_live_command),
    "antigravity": ("agy", antigravity_live_command),
}


class ProviderInstructionsContractTests(InstallerFixture):
    def test_every_harness_has_a_verified_global_instructions_destination(self):
        harnesses = json.loads((SOURCE / "harnesses.json").read_text(encoding="utf-8"))
        self.assertEqual(
            set(harnesses),
            set(VERIFIED_GLOBAL_INSTRUCTIONS),
            "Add each new provider's verified global instructions path to VERIFIED_GLOBAL_INSTRUCTIONS.",
        )
        self.assertEqual(
            set(harnesses),
            set(LIVE_PROBES),
            "Add a live probe builder in LIVE_PROBES for each provider in harnesses.json.",
        )
        shutil.rmtree(self.repo / "skills")
        shutil.copytree(SOURCE / "skills", self.repo / "skills",
                        ignore=shutil.ignore_patterns(".*", "__pycache__", "node_modules"))
        self.run_installer("--target", "all")
        principle_names = {p.name for p in (SOURCE / "skills/principles").glob("*.md") if p.name != "SKILL.md"}
        for agent, harness in harnesses.items():
            with self.subTest(agent=agent):
                expected_rel = VERIFIED_GLOBAL_INSTRUCTIONS[agent]
                self.assertEqual(harness_instructions_relative(harness["instructions"]), expected_rel)
                installed = self.home / expected_rel
                self.assertTrue(installed.is_file(), f"Missing global instructions for {agent}: {installed}")
                text = installed.read_text(encoding="utf-8")
                self.assertIn("Personal coding instructions", text)
                self.assertNotIn("{{SKILLS_DIR}}", text)
                overlay_first = (SOURCE / "instructions" / harness["overlay"]).read_text(encoding="utf-8").splitlines()[0]
                self.assertIn(overlay_first, text)
                refs = re.findall(r"`([^`\n]+/principles/([^`/\n]+\.md))`", text)
                self.assertEqual({name for _, name in refs}, principle_names)
                for path, _ in refs:
                    self.assertTrue(Path(path).is_file(), path)
        self.assertFalse((self.home / ".gemini/config/GEMINI.md").exists())

    def test_antigravity_migrates_legacy_config_gemini_md_in_place(self):
        harnesses_path = self.repo / "harnesses.json"
        current = harnesses_path.read_text(encoding="utf-8")
        legacy = json.loads(current)
        legacy["antigravity"]["instructions"] = {"default": ".gemini/config", "suffix": "GEMINI.md"}
        harnesses_path.write_text(json.dumps(legacy), encoding="utf-8")
        self.run_installer("--target", "antigravity")
        legacy_file = self.home / ".gemini/config/GEMINI.md"
        self.assertTrue(legacy_file.is_file())

        harnesses_path.write_text(current, encoding="utf-8")
        self.run_installer("--target", "antigravity")
        new_file = self.home / ".gemini/GEMINI.md"
        self.assertTrue(new_file.is_file())
        self.assertFalse(legacy_file.exists())
        self.assertIn(str(new_file.resolve()), self.manifest()["targets"]["antigravity"])
        self.assertNotIn(str(legacy_file.resolve()), self.manifest()["targets"]["antigravity"])
        self.assertNotIn("WRITE", self.run_installer("--target", "antigravity").stdout)

    def test_antigravity_migration_protects_local_edits_and_rejects_home_change(self):
        harnesses_path = self.repo / "harnesses.json"
        current = harnesses_path.read_text(encoding="utf-8")
        legacy = json.loads(current)
        legacy["antigravity"]["instructions"] = {"default": ".gemini/config", "suffix": "GEMINI.md"}
        harnesses_path.write_text(json.dumps(legacy), encoding="utf-8")
        self.run_installer("--target", "antigravity")
        legacy_file = self.home / ".gemini/config/GEMINI.md"
        legacy_file.write_text("User customization\n", encoding="utf-8")

        harnesses_path.write_text(current, encoding="utf-8")
        self.run_installer("--target", "antigravity", success=False)
        self.assertFalse((self.home / ".gemini/GEMINI.md").exists())
        self.assertEqual(legacy_file.read_text(encoding="utf-8"), "User customization\n")

        self.run_installer("--target", "antigravity", "--force")
        self.assertTrue((self.home / ".gemini/GEMINI.md").is_file())
        self.assertFalse(legacy_file.exists())
        backups = list((self.home / ".local/state/astack/backups").rglob("GEMINI.md"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "User customization\n")

        # Cross-home retry with a legacy manifest entry (no settings records) hits destination_changed directly.
        module = lifecycle.InstallerLifecycleTests.manager(self)
        legacy_no_settings = json.loads(current)
        legacy_no_settings["antigravity"]["instructions"] = {"default": ".gemini/config", "suffix": "GEMINI.md"}
        legacy_no_settings["antigravity"].pop("settings", None)
        current_no_settings = json.loads(current)
        current_no_settings["antigravity"].pop("settings", None)
        harnesses_path.write_text(json.dumps(legacy_no_settings), encoding="utf-8")
        state_dir = self.root / "shared-state"
        first_home, second_home = self.root / "home-a", self.root / "home-b"
        self.home = first_home
        env = {"XDG_STATE_HOME": str(state_dir), "PATH": self.clean_path}
        lifecycle.InstallerLifecycleTests.run_with_config(self, module, env, "install", "--target", "antigravity")
        harnesses_path.write_text(json.dumps(current_no_settings), encoding="utf-8")
        self.home = second_home
        with self.assertRaisesRegex(ValueError, r"^antigravity destination changed;"):
            lifecycle.InstallerLifecycleTests.run_with_config(self, module, env, "install", "--target", "antigravity")

    def test_probe_passes_when_provider_reads_verified_path_and_fails_on_wrong_path(self):
        def fake_provider(reads_rel):
            def builder(home, prompt):
                script = (
                    "import pathlib, re, sys; "
                    "p = pathlib.Path(sys.argv[1]); "
                    "text = p.read_text(encoding='utf-8') if p.is_file() else ''; "
                    "m = re.search(r'ASTACK_CANARY_[A-F0-9]+', text); "
                    "print(m.group(0) if m else 'NONE')"
                )
                return [sys.executable, "-c", script, str(home / reads_rel)], dict(os.environ)
            return builder

        canary, ok = probe_provider_instructions(self.repo, "antigravity", fake_provider(".gemini/GEMINI.md"))
        self.assertEqual(ok.returncode, 0)
        self.assertIn(canary, ok.stdout)

        canary_bad, bad = probe_provider_instructions(
            self.repo, "antigravity", fake_provider(".gemini/config/GEMINI.md")
        )
        self.assertEqual(bad.returncode, 0)
        self.assertNotIn(canary_bad, bad.stdout)


@unittest.skipUnless(
    os.environ.get("ASTACK_LIVE_PROVIDER_TESTS") == "1",
    "Set ASTACK_LIVE_PROVIDER_TESTS=1 to run live provider instruction-loading probes.",
)
class LiveProviderInstructionsTests(unittest.TestCase):
    def test_live_providers_load_deployed_global_instructions(self):
        ran = 0
        for target, (cli, builder) in LIVE_PROBES.items():
            with self.subTest(provider=target):
                if shutil.which(cli) is None:
                    self.skipTest(f"{target} CLI is not installed")
                canary, result = probe_provider_instructions(SOURCE, target, builder, timeout=90)
                combined = result.stdout + result.stderr
                if "Authentication required" in combined or "authentication failed" in combined:
                    self.skipTest(f"{target} CLI is not authenticated")
                if "Not logged in" in combined:
                    self.skipTest(f"{target} CLI requires CLAUDE_CODE_OAUTH_TOKEN for isolated config dir")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(canary, result.stdout)
                ran += 1
        self.assertGreater(ran, 0, "No live provider instruction probe ran")


if __name__ == "__main__":
    unittest.main()
