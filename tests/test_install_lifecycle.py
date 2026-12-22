"""Deployment lifecycle and failure tests; all destinations are temporary."""

from contextlib import redirect_stdout
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
from unittest.mock import patch

from test_install import InstallerFixture


class InstallerLifecycleTests(InstallerFixture):
    def inventory(self):
        return {
            str(path.relative_to(self.home)): (
                path.read_bytes(), stat.S_IMODE(path.stat().st_mode), path.stat().st_mtime_ns
            )
            for path in self.home.rglob("*") if path.is_file()
        }

    def manager(self):
        spec = importlib.util.spec_from_file_location("astack_manager", self.repo / "scripts/manage.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def run_with_config(self, module, env, *arguments):
        # Exercise production environment handling without changing the real HOME.
        effective_env = dict(env)
        effective_env.setdefault("PATH", self.clean_path)
        with patch.object(module.Path, "home", return_value=self.home), \
                patch.dict(module.os.environ, effective_env, clear=True), \
                patch.object(module.sys, "argv", ["manage.py", *arguments]), \
                redirect_stdout(io.StringIO()):
            module.main()

    def test_full_lifecycle_all_targets_with_portable_assets(self):
        self.home = self.root / "home with spaces café"
        asset = self.skill / "references/café example.bin"
        asset.parent.mkdir()
        asset.write_bytes(bytes(range(256)))
        metadata = self.skill / "agents/openai.yaml"
        metadata.parent.mkdir()
        metadata.write_text('interface:\n  display_name: "Test skill"\n')
        (self.skill / "LICENSE").write_text("Fixture license\n")
        for relative in (".env", "__pycache__/cached.pyc", "scripts/helper.pyc"):
            excluded = self.skill / relative
            excluded.parent.mkdir(exist_ok=True)
            excluded.write_text("Do not install")
        roots = [self.home / name / "test-skill" for name in (
            ".claude/skills", ".agents/skills", ".gemini/config/skills"
        )]

        self.run_installer("--target", "all")
        self.assertNotIn("WRITE", self.run_installer("--target", "all").stdout)
        for root in roots:
            for relative in ("references/café example.bin", "agents/openai.yaml", "LICENSE"):
                self.assertEqual((root / relative).read_bytes(), (self.skill / relative).read_bytes())
            for relative in (".env", "__pycache__", "scripts/helper.pyc"):
                self.assertFalse((root / relative).exists())
            subprocess.run([str(root / "scripts/helper.sh")], check=True)

        asset.write_bytes(b"Updated binary\x00\xff")
        helper = self.skill / "scripts/helper.sh"
        helper.write_text("#!/bin/sh\nprintf 'updated\\n'\n")
        helper.chmod(0o700)
        metadata.unlink()
        self.run_installer("--target", "all")
        for root in roots:
            self.assertEqual((root / "references/café example.bin").read_bytes(), asset.read_bytes())
            self.assertFalse((root / "agents/openai.yaml").exists())
            installed_helper = root / "scripts/helper.sh"
            self.assertEqual(stat.S_IMODE(installed_helper.stat().st_mode), 0o700)
            self.assertEqual(subprocess.check_output([str(installed_helper)], text=True), "updated\n")

        managed = [Path(name) for records in self.manifest()["targets"].values() for name in records]
        self.run_installer("--target", "all", command="uninstall")
        self.assertTrue(all(not path.exists() for path in managed))
        self.assertEqual(self.manifest()["targets"], {})
        self.run_installer("--target", "all", command="uninstall")

    def test_uninstall_without_install_creates_nothing(self):
        self.run_installer("--target", "all", command="uninstall")
        self.assertFalse(self.home.exists())

    def test_uninstall_preview_leaves_every_file_unchanged(self):
        self.run_installer("--target", "all")
        before = self.inventory()
        self.run_installer("--target", "all", "--dry-run", command="uninstall")
        self.assertEqual(self.inventory(), before)

    def test_moved_checkout_can_uninstall_and_installed_helper_still_runs(self):
        self.run_installer("--target", "all")
        moved = self.root / "moved checkout"
        self.repo.rename(moved)
        self.repo = moved
        subprocess.run([str(self.home / ".agents/skills/test-skill/scripts/helper.sh")], check=True)
        self.run_installer("--target", "all", command="uninstall")
        self.assertEqual(self.manifest()["targets"], {})

    def test_uninstall_tolerates_manually_deleted_files(self):
        self.run_installer("--target", "all")
        (self.home / ".claude/CLAUDE.md").unlink()
        (self.home / ".agents/skills/test-skill/SKILL.md").unlink()
        self.run_installer("--target", "all", command="uninstall")
        self.assertEqual(self.manifest()["targets"], {})

    def test_renamed_skill_protects_local_edits_and_unmanaged_files(self):
        self.run_installer("--target", "codex")
        old = self.home / ".agents/skills/test-skill"
        (old / "SKILL.md").write_text("Local edits")
        (old / "personal.txt").write_text("Personal notes")
        renamed = self.skill.with_name("renamed-skill")
        self.skill.rename(renamed)
        entry = renamed / "SKILL.md"
        entry.write_text(entry.read_text().replace("name: test-skill", "name: renamed-skill"))
        before = self.inventory()
        self.run_installer("--target", "codex", success=False)
        self.assertEqual(self.inventory(), before)
        self.run_installer("--target", "codex", "--force")
        self.assertFalse((old / "SKILL.md").exists())
        self.assertEqual((old / "personal.txt").read_text(), "Personal notes")
        self.assertTrue((old.with_name("renamed-skill") / "SKILL.md").exists())
        backups = list((self.home / ".local/state/astack/backups").rglob("SKILL.md"))
        self.assertEqual([path.read_text() for path in backups], ["Local edits"])
        self.run_installer("--target", "codex", command="uninstall")
        self.assertEqual((old / "personal.txt").read_text(), "Personal notes")
        self.assertTrue(backups[0].exists())

    def test_retired_skills_and_uninstall_leave_no_empty_folders(self):
        (self.skill / "scripts/tool.py").write_text("")
        kept = self.repo / "skills/kept-skill"
        kept.mkdir()
        (kept / "SKILL.md").write_text((self.skill / "SKILL.md").read_text().replace("test-skill", "kept-skill"))
        self.run_installer("--target", "all")
        roots = [self.home / name for name in (".claude/skills", ".agents/skills", ".gemini/config/skills")]
        for root in roots:
            cache = root / "test-skill/scripts/__pycache__"
            cache.mkdir()
            (cache / "tool.cpython-39.pyc").write_bytes(b"stale")
        shutil.rmtree(self.skill)
        self.run_installer("--target", "all")
        for root in roots:
            self.assertEqual([path.name for path in root.iterdir()], ["kept-skill"])
        self.run_installer("--target", "all", command="uninstall")
        self.assertEqual({path.name for path in self.home.iterdir()} & {".claude", ".codex", ".agents", ".gemini"}, set())

    def test_removal_keeps_linked_folders_and_bytecode_of_other_files(self):
        shared = self.root / "dotfiles/skills"
        shared.mkdir(parents=True)
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".claude/skills").symlink_to(shared, target_is_directory=True)
        self.run_installer("--target", "claude")
        cache = shared / "test-skill/scripts/__pycache__"
        cache.mkdir()
        (cache / "mine.cpython-39.pyc").write_bytes(b"mine")
        self.run_installer("--target", "claude", command="uninstall")
        self.assertTrue((self.home / ".claude/skills").is_symlink())
        self.assertEqual([path for path in shared.rglob("*") if path.is_file()], [cache / "mine.cpython-39.pyc"])

    def test_removal_never_follows_a_link_out_of_the_skills_folder(self):
        for linked in ("__pycache__", "scripts"):
            with self.subTest(linked=linked):
                self.home = self.root / ("home " + linked)
                self.run_installer("--component", "marketing")
                scripts = self.home / ".claude/skills/brag-slim/scripts"
                outside = self.root / ("outside " + linked)
                if linked == "scripts":
                    shutil.copytree(scripts, outside)
                    shutil.rmtree(scripts)
                    scripts.symlink_to(outside, target_is_directory=True)
                    compiled = outside / "__pycache__/check_pacing.cpython-39.pyc"
                    compiled.parent.mkdir()
                else:
                    outside.mkdir()
                    (scripts / "__pycache__").symlink_to(outside, target_is_directory=True)
                    compiled = outside / "check_pacing.cpython-39.pyc"
                compiled.write_bytes(b"mine")
                regular = self.home / ".agents/skills/brag-slim/scripts/__pycache__/check_pacing.cpython-39.opt-1.pyc"
                regular.parent.mkdir()
                regular.write_bytes(b"stale")
                kept = {path: path.read_bytes() for path in outside.rglob("*") if path.is_file()}
                self.run_installer("--component", "marketing", command="uninstall")
                self.assertEqual({path: path.read_bytes() for path in outside.rglob("*") if path.is_file()}, kept)
                self.assertFalse((self.home / ".agents").exists())

    def test_uninstall_under_another_config_never_follows_a_link_out_of_the_recorded_folder(self):
        module = self.manager()
        source = self.repo / "components/marketing/skills/brag-slim"
        bytecode = Path("scripts/__pycache__/check_pacing.cpython-39.pyc")
        for linked in (".", "scripts"):
            for contents in ("bytecode only", "same source", "edited source"):
                with self.subTest(linked=linked, contents=contents):
                    case = self.root / "{} {}".format(linked, contents)
                    self.home, original, outside = case / "home", case / "original", case / "outside"
                    skill = original / "skills/brag-slim"
                    skill.mkdir(parents=True)
                    env = {"CLAUDE_CONFIG_DIR": str(original)}
                    self.run_with_config(module, env, "install", "--component", "marketing")
                    self.assertTrue((skill / "scripts/check_pacing.py").exists())
                    if contents != "bytecode only":
                        shutil.copytree(source, outside)
                    if contents == "edited source":
                        (outside / "scripts/check_pacing.py").write_text("mine")
                    (outside / bytecode).parent.mkdir(parents=True)
                    (outside / bytecode).write_bytes(b"mine")
                    shutil.rmtree(skill / linked)
                    (skill / linked).symlink_to(outside / linked, target_is_directory=True)
                    kept = {path: path.read_bytes() for path in outside.rglob("*") if path.is_file()}
                    env["CLAUDE_CONFIG_DIR"] = str(case / "replacement")
                    self.run_with_config(module, env, "uninstall", "--component", "marketing", "--force")
                    self.assertEqual({path: path.read_bytes() for path in outside.rglob("*") if path.is_file()}, kept)
                    self.assertTrue((skill / linked).is_symlink())
                    self.assertFalse((original / "skills/static-ads").exists())
                    self.assertEqual(self.manifest()["targets"], {})

    def test_agent_uninstall_under_another_config_keeps_files_behind_a_linked_hook_folder(self):
        module = self.manager()
        original, outside = self.root / "original config", self.root / "outside"
        env = {"CLAUDE_CONFIG_DIR": str(original)}
        self.run_with_config(module, env, "install", "--target", "claude")
        gate = original / "hooks/merge-gate"
        shutil.move(str(gate), str(outside))
        gate.symlink_to(outside, target_is_directory=True)
        kept = {path: path.read_bytes() for path in outside.rglob("*") if path.is_file()}
        self.assertIn(outside / "hook.py", kept)
        env["CLAUDE_CONFIG_DIR"] = str(self.root / "replacement config")
        self.run_with_config(module, env, "uninstall", "--target", "claude")
        self.assertEqual({path: path.read_bytes() for path in outside.rglob("*") if path.is_file()}, kept)
        self.assertEqual([path for path in original.rglob("*")], [original / "hooks", gate])
        self.assertEqual(self.manifest()["targets"], {})

    def test_uninstall_under_another_config_cleans_a_linked_skills_folder(self):
        module = self.manager()
        original, shared = self.root / "original config", self.root / "dotfiles"
        original.mkdir()
        shared.mkdir()
        (original / "skills").symlink_to(shared, target_is_directory=True)
        env = {"CLAUDE_CONFIG_DIR": str(original)}
        self.run_with_config(module, env, "install", "--component", "marketing/claude")
        cache = shared / "brag-slim/scripts/__pycache__"
        cache.mkdir()
        (cache / "check_pacing.cpython-39.pyc").write_bytes(b"stale")
        env["CLAUDE_CONFIG_DIR"] = str(self.root / "replacement config")
        self.run_with_config(module, env, "uninstall", "--component", "marketing/claude")
        self.assertTrue((original / "skills").is_symlink())
        self.assertEqual(list(shared.iterdir()), [])

    def test_interrupted_marketing_change_can_be_uninstalled_under_another_config(self):
        module = self.manager()
        real_replace = module.os.replace
        for interrupted in ("install", "uninstall"):
            for completed in range(12):
                with self.subTest(interrupted=interrupted, completed=completed):
                    case = self.root / "{} {}".format(interrupted, completed)
                    self.home, original = case / "home", case / "original"
                    env = {"CLAUDE_CONFIG_DIR": str(original)}
                    arguments = ("--component", "marketing/claude")
                    if interrupted == "uninstall":
                        self.run_with_config(module, env, "install", *arguments)
                    saved = []

                    def fail_after_completed_files(source, destination):
                        if Path(destination).name == "manifest.json":
                            real_replace(source, destination)
                            saved.append(destination)
                            if len(saved) > completed:
                                raise OSError(errno.ENOSPC, "Injected disk-full failure")
                        else:
                            real_replace(source, destination)

                    with patch.object(module.os, "replace", side_effect=fail_after_completed_files):
                        with self.assertRaises(OSError):
                            self.run_with_config(module, env, interrupted, *arguments)
                    env["CLAUDE_CONFIG_DIR"] = str(case / "replacement")
                    self.run_with_config(module, env, "uninstall", *arguments)
                    self.assertFalse(original.exists())
                    self.assertEqual(self.manifest()["targets"], {})

    def test_agent_change_interrupted_after_its_first_record_can_be_retried_only_in_the_same_profile(self):
        module = self.manager()
        real_replace = module.os.replace

        def fail_after_first_record(source, destination):
            real_replace(source, destination)
            if Path(destination).name == "manifest.json":
                raise OSError(errno.ENOSPC, "Injected disk-full failure")

        for target, instructions in (("claude", ".claude/CLAUDE.md"), ("codex", ".codex/AGENTS.md"),
                                     ("antigravity", ".gemini/config/GEMINI.md")):
            for interrupted in ("install", "uninstall"):
                with self.subTest(target=target, interrupted=interrupted):
                    case = self.root / "{} {}".format(target, interrupted)
                    original, replacement = case / "original", case / "replacement"
                    self.home = original
                    env = {"XDG_STATE_HOME": str(case / "state")}
                    if interrupted == "uninstall":
                        self.run_with_config(module, env, "install", "--target", target)
                    with patch.object(module.os, "replace", side_effect=fail_after_first_record):
                        with self.assertRaisesRegex(OSError, "Injected"):
                            self.run_with_config(module, env, interrupted, "--target", target)
                    self.home = replacement
                    for options in ((), ("--force",)):
                        with self.assertRaisesRegex(ValueError, "destination changed"):
                            self.run_with_config(module, env, "install", "--target", target, *options)
                    self.assertFalse(replacement.exists())
                    self.home = original
                    self.run_with_config(module, env, "install", "--target", target)
                    self.assertTrue((original / instructions).is_file())
                    state = json.loads((case / "state/astack/manifest.json").read_text())
                    self.assertTrue(all(Path(name).is_file() for name in state["targets"][target]))
                    self.assertEqual(len(list(original.rglob("test-skill/SKILL.md"))), 1)

    def test_install_never_writes_through_a_link_below_the_skills_or_hooks_folder(self):
        module = self.manager()
        for arguments, linked in ((("--component", "marketing/claude"), "skills/brag-slim"),
                                  (("--component", "marketing/claude"), "skills/brag-slim/scripts"),
                                  (("--target", "claude"), "hooks/merge-gate")):
            with self.subTest(linked=linked):
                case = self.root / linked.replace("/", " ")
                self.home, config, external_dir = case / "home", case / "config", case / "external"
                external_dir.mkdir(parents=True)
                link = config / linked
                link.parent.mkdir(parents=True)
                link.symlink_to(external_dir, target_is_directory=True)
                before = sorted(config.rglob("*"))
                env = {"CLAUDE_CONFIG_DIR": str(config)}
                for options in ((), ("--force",)):
                    with self.assertRaisesRegex(ValueError, "symlinked folder"):
                        self.run_with_config(module, env, "install", *arguments, *options)
                    self.assertEqual(list(external_dir.iterdir()), [])
                    self.assertEqual(sorted(config.rglob("*")), before)
                link.unlink()
                self.run_with_config(module, env, "install", *arguments)
                self.assertTrue(any(path.is_file() for path in link.rglob("*")))

    def test_removal_keeps_bytecode_of_a_source_whose_name_starts_the_same(self):
        (self.skill / "scripts/tool.py").write_text("")
        self.run_installer("--target", "claude")
        cache = self.home / ".claude/skills/test-skill/scripts/__pycache__"
        cache.mkdir()
        for name in ("tool.cpython-39.pyc", "tool.extra.cpython-39.pyc"):
            (cache / name).write_bytes(b"compiled")
        self.run_installer("--target", "claude", command="uninstall")
        self.assertEqual([path.name for path in cache.iterdir()], ["tool.extra.cpython-39.pyc"])

    def test_files_the_user_already_deleted_leave_no_empty_folders(self):
        kept = self.repo / "skills/kept-skill"
        kept.mkdir()
        (kept / "SKILL.md").write_text((self.skill / "SKILL.md").read_text().replace("test-skill", "kept-skill"))
        self.run_installer("--target", "claude", "--component", "marketing")
        skills = self.home / ".claude/skills"
        (skills / "test-skill/scripts/helper.sh").unlink()
        (skills / "brag-slim/scripts/check_pacing.py").unlink()
        shutil.rmtree(self.skill)
        self.run_installer("--target", "claude")
        self.assertEqual({path.name for path in skills.iterdir()}, {"kept-skill", "brag-slim", "static-ads"})
        self.run_installer("--component", "marketing", command="uninstall")
        self.assertEqual({path.name for path in skills.iterdir()}, {"kept-skill"})
        self.assertEqual(set(self.manifest()["targets"]), {"claude"})

    def test_changed_config_moves_marketing_only_through_uninstall(self):
        module = self.manager()
        original, replacement = self.root / "original config", self.root / "replacement config"
        env = {"CLAUDE_CONFIG_DIR": str(original)}
        page = "skills/brag-slim/SKILL.md"
        self.run_with_config(module, env, "install", "--component", "marketing/claude")
        env["CLAUDE_CONFIG_DIR"] = str(replacement)
        for component in ("marketing", "marketing/claude"):
            with self.assertRaisesRegex(ValueError, "destination changed"):
                self.run_with_config(module, env, "install", "--component", component, "--force")
        self.assertTrue((original / page).exists())
        self.assertFalse(replacement.exists())
        self.run_with_config(module, env, "uninstall", "--component", "marketing/claude")
        self.assertFalse(original.exists())
        self.run_with_config(module, env, "install", "--component", "marketing/claude")
        self.assertTrue((replacement / page).exists())

    def test_marketing_refuses_a_config_folder_that_contains_the_recorded_one(self):
        module = self.manager()
        outer = self.root / "profiles"
        nested = outer / "skills/profile1"
        env = {"CLAUDE_CONFIG_DIR": str(nested)}
        self.run_with_config(module, env, "install", "--component", "marketing")
        before = self.inventory(), sorted(outer.rglob("*"))
        env["CLAUDE_CONFIG_DIR"] = str(outer)
        for component in ("marketing", "marketing/claude"):
            with self.assertRaisesRegex(ValueError, "destination changed"):
                self.run_with_config(module, env, "install", "--component", component, "--force")
        self.assertEqual((self.inventory(), sorted(outer.rglob("*"))), before)
        self.run_with_config(module, env, "uninstall", "--component", "marketing")
        self.assertFalse(outer.exists())
        self.run_with_config(module, env, "install", "--component", "marketing")
        self.assertTrue((outer / "skills/brag-slim/SKILL.md").exists())

    def test_custom_environment_locations_install_and_uninstall(self):
        (self.repo / "instructions/AGENTS.md").write_text("{{SKILLS_DIR}}\n")
        module = self.manager()
        custom = self.root / "custom config"
        env = {
            "CLAUDE_CONFIG_DIR": str(custom / "claude"),
            "CODEX_HOME": str(custom / "codex"),
            "XDG_STATE_HOME": str(custom / "state"),
        }
        self.run_with_config(module, env, "install", "--target", "all")
        expected = [
            custom / "claude/CLAUDE.md", custom / "claude/skills/test-skill/SKILL.md",
            custom / "codex/AGENTS.md", custom / "codex/hooks.json", self.home / ".agents/skills/test-skill/SKILL.md",
            self.home / ".gemini/config/GEMINI.md", self.home / ".gemini/config/skills/test-skill/SKILL.md",
        ]
        self.assertTrue(all(path.is_file() for path in expected))
        claude = (custom / "claude/CLAUDE.md").read_text().splitlines()
        codex = (custom / "codex/AGENTS.md").read_text().splitlines()
        self.assertIn(str(custom / "claude/skills"), claude)
        self.assertIn(str(self.home.resolve() / ".agents/skills"), codex)
        state = custom / "state/astack/manifest.json"
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        self.assertFalse((self.home / ".local/state").exists())
        self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.home / ".codex").exists())
        self.run_with_config(module, env, "uninstall", "--target", "all")
        self.assertTrue(all(not path.exists() for path in expected))
        self.assertEqual(json.loads(state.read_text())["targets"], {})

    def test_jobgate_uninstall_prunes_the_folder_it_installed_into(self):
        module = self.manager()
        first, second = self.root / "first data", self.root / "second data"
        (second / "astack").mkdir(parents=True)
        env = {"XDG_DATA_HOME": str(first), "SHELL": "/bin/zsh", "PATH": "/usr/bin:/bin"}
        self.run_with_config(module, env, "install", "--target", "jobgate")
        self.assertTrue((first / "astack/jobgate/jobgate.py").is_file())
        self.run_with_config(module, dict(env, XDG_DATA_HOME=str(second)), "uninstall", "--target", "jobgate")
        self.assertFalse((first / "astack").exists())
        self.assertTrue((second / "astack").is_dir())

    def test_jobgate_reinstall_to_another_data_folder_prunes_the_old_one(self):
        module = self.manager()
        first, second = self.root / "first data", self.root / "second data"
        env = {"XDG_DATA_HOME": str(first), "SHELL": "/bin/zsh", "PATH": "/usr/bin:/bin"}
        self.run_with_config(module, env, "install", "--target", "jobgate")
        self.run_with_config(module, dict(env, XDG_DATA_HOME=str(second)), "install", "--target", "jobgate")
        self.assertFalse((first / "astack").exists())
        self.assertTrue((second / "astack/jobgate/jobgate.py").is_file())
        self.run_with_config(module, dict(env, XDG_DATA_HOME=str(second)), "uninstall", "--target", "jobgate")
        self.assertFalse((second / "astack").exists())

    def test_jobgate_uninstall_after_an_interrupted_one_still_prunes(self):
        module = self.manager()
        data = self.root / "data"
        env = {"XDG_DATA_HOME": str(data), "SHELL": "/bin/zsh", "PATH": "/usr/bin:/bin"}
        self.run_with_config(module, env, "install", "--target", "jobgate")
        manifest = self.home / ".local/state/astack/manifest.json"
        state = json.loads(manifest.read_text())
        for filename in list(state["targets"]["jobgate"]):
            if not filename.endswith("/.local/bin/jobgate"):
                Path(filename).unlink()
                del state["targets"]["jobgate"][filename]
        manifest.write_text(json.dumps(state))
        self.run_with_config(module, env, "uninstall", "--target", "jobgate")
        self.assertFalse((data / "astack").exists())

    def test_jobgate_uninstall_prunes_when_the_install_never_recorded_its_folder(self):
        module = self.manager()
        data = self.root / "data"
        env = {"XDG_DATA_HOME": str(data), "SHELL": "/bin/zsh", "PATH": "/usr/bin:/bin"}
        self.run_with_config(module, env, "install", "--target", "jobgate")
        manifest = self.home / ".local/state/astack/manifest.json"
        state = json.loads(manifest.read_text())
        del state["jobgate"]["lib"]
        manifest.write_text(json.dumps(state))
        self.run_with_config(module, env, "uninstall", "--target", "jobgate")
        self.assertFalse((data / "astack").exists())

    def test_jobgate_relative_zdotdir_uninstalls_from_another_folder(self):
        module = self.manager()
        (self.root / "dotfiles").mkdir()
        env = {"SHELL": "/bin/zsh", "PATH": "/usr/bin:/bin", "ZDOTDIR": "dotfiles"}
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        start = os.getcwd()
        try:
            os.chdir(str(self.root))
            self.run_with_config(module, env, "install", "--target", "jobgate")
            self.assertIn("jobgate on PATH", (self.root / "dotfiles/.zshrc").read_text())
            os.chdir(str(elsewhere))
            self.run_with_config(module, env, "uninstall", "--target", "jobgate")
        finally:
            os.chdir(start)
        self.assertFalse((self.root / "dotfiles/.zshrc").exists())
        self.assertFalse((self.root / "dotfiles/.zprofile").exists())

    def test_changed_config_requires_uninstall_then_reinstall(self):
        module = self.manager()
        original = self.root / "original config"
        replacement = self.root / "replacement config"
        env = {"CLAUDE_CONFIG_DIR": str(original)}
        self.run_with_config(module, env, "install", "--target", "claude")
        settings = original / "settings.json"
        content = json.loads(settings.read_text())
        content["personal"] = True
        settings.write_text(json.dumps(content) + "\n")
        env["CLAUDE_CONFIG_DIR"] = str(replacement)
        with self.assertRaisesRegex(ValueError, "destination changed"):
            self.run_with_config(module, env, "install", "--target", "claude")
        self.assertFalse(replacement.exists())
        self.run_with_config(module, env, "uninstall", "--target", "claude")
        self.assertFalse((original / "CLAUDE.md").exists())
        self.assertTrue(settings.exists())
        self.run_with_config(module, env, "install", "--target", "claude")
        self.assertTrue((replacement / "CLAUDE.md").exists())

    def test_changed_codex_home_moves_both_settings_files_only_through_uninstall(self):
        (self.repo / "settings/codex.json").write_text('{"model_reasoning_effort": "high"}')
        module = self.manager()
        original, replacement = self.root / "original codex", self.root / "replacement codex"
        env = {"CODEX_HOME": str(original)}
        self.run_with_config(module, env, "install", "--target", "codex")
        installed = [original / "config.toml", original / "hooks.json"]
        self.assertTrue(all(path.exists() for path in installed))
        env["CODEX_HOME"] = str(replacement)
        with self.assertRaisesRegex(ValueError, "settings destination changed"):
            self.run_with_config(module, env, "install", "--target", "codex")
        self.assertFalse(replacement.exists())
        self.run_with_config(module, env, "uninstall", "--target", "codex")
        self.assertFalse(any(path.exists() for path in installed))
        self.run_with_config(module, env, "install", "--target", "codex")
        self.assertTrue((replacement / "hooks.json").exists())

    def test_invalid_state_does_not_change_installed_files(self):
        self.run_installer()
        state = self.home / ".local/state/astack/manifest.json"
        for content in ("{invalid", '{"version": 999, "targets": {}}'):
            with self.subTest(content=content):
                state.write_text(content)
                before = self.inventory()
                for command in ("install", "uninstall"):
                    self.run_installer(command=command, success=False)
                    self.assertEqual(self.inventory(), before)

    def test_blocked_state_directory_prevents_any_installation(self):
        blocker = self.home / ".local/state/astack"
        blocker.parent.mkdir(parents=True)
        blocker.write_text("Unrelated file")
        before = self.inventory()
        self.run_installer("--target", "all", success=False)
        self.assertEqual(self.inventory(), before)

    def test_failed_file_replace_preserves_old_file_and_retry_succeeds(self):
        self.run_installer("--target", "claude")
        target = (self.home / ".claude/skills/test-skill/SKILL.md").resolve()
        original = target.read_bytes()
        original_mode = stat.S_IMODE((self.skill / "SKILL.md").stat().st_mode)
        (self.skill / "SKILL.md").write_bytes(original + b"\nUpdated instructions.\n")
        module = self.manager()
        real_replace = module.os.replace

        def fail_one_file(source, destination):
            if Path(destination) == target:
                raise OSError(errno.ENOSPC, "Injected disk-full failure")
            return real_replace(source, destination)

        with patch.object(module.os, "replace", side_effect=fail_one_file):
            with self.assertRaises(OSError):
                self.run_with_config(module, {}, "install", "--target", "claude")
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(self.manifest()["targets"]["claude"][str(target)],
                         module.files.fingerprint(original, original_mode))
        self.assertFalse(list(self.home.rglob(".astack-*")))
        self.run_installer("--target", "claude")
        self.assertEqual(target.read_bytes(), (self.skill / "SKILL.md").read_bytes())
        self.run_installer("--target", "claude", command="uninstall")
        self.assertFalse(target.exists())

    def test_force_backup_can_be_restored_after_uninstall(self):
        original = self.home / ".claude/CLAUDE.md"
        original.parent.mkdir(parents=True)
        original.write_bytes(b"Personal instructions\n")
        original.chmod(0o600)
        self.run_installer("--target", "claude", "--force")
        backup, = (self.home / ".local/state/astack/backups").rglob("CLAUDE.md")
        self.run_installer("--target", "claude", command="uninstall")
        self.assertFalse(original.exists())
        backup.rename(original)
        self.assertEqual(original.read_bytes(), b"Personal instructions\n")
        self.assertEqual(stat.S_IMODE(original.stat().st_mode), 0o600)
