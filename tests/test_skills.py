"""Check the repository's own skills against the installer's rules and against each other."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parent.parent
SKILL_ROOTS = (SOURCE / "skills", SOURCE / "components/marketing/skills")


class RepositorySkillsTests(unittest.TestCase):
    def test_shared_instructions_reference_each_principle_once(self):
        principles = SOURCE / "skills/principles"
        names = [path.name for path in principles.glob("*.md") if path.name != "SKILL.md"]
        shared = (SOURCE / "instructions/AGENTS.md").read_text(encoding="utf-8")
        references = re.findall(r"[^`\s]*principles/[^`\s]+\.md\b", shared)
        self.assertCountEqual(references, ["{{SKILLS_DIR}}/principles/" + name for name in names])

    def test_shared_instructions_skill_paths_exist(self):
        skills_root = (SOURCE / "skills").resolve()
        shared = (SOURCE / "instructions/AGENTS.md").read_text(encoding="utf-8")
        paths = re.findall(r"\{\{SKILLS_DIR\}\}/([^`\s]+)", shared)
        self.assertTrue(paths)
        for rel in paths:
            resolved = (skills_root / rel).resolve()
            self.assertTrue(resolved.is_relative_to(skills_root) and resolved.is_file(), rel)

    def test_antigravity_instructions_stay_under_16000_bytes(self):
        with tempfile.TemporaryDirectory() as home:
            subprocess.run(
                [sys.executable, "-B", str(SOURCE / "scripts/manage.py"), "install",
                 "--target", "antigravity", "--home", home],
                check=True, stdout=subprocess.DEVNULL,
            )
            self.assertLess((Path(home) / ".gemini/config/GEMINI.md").stat().st_size, 16_000)

    def test_harnesses_name_only_skills_and_hooks_that_exist(self):
        for agent, harness in json.loads((SOURCE / "harnesses.json").read_text(encoding="utf-8")).items():
            for name in harness["skills"]["exclude"]:
                self.assertTrue((SOURCE / "skills" / name / "SKILL.md").is_file(), (agent, name))
            for name in harness["hooks"]["include"]:
                self.assertTrue((SOURCE / "hooks" / name / "hook.py").is_file(), (agent, name))

    def test_every_skill_passes_install_checks(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); import manage; "
             "manage.skill_files(); manage.skill_files(manage.MARKETING_SKILLS)",
             str(SOURCE / "scripts")],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_no_skill_text_has_a_dollar_before_a_digit(self):
        # Claude Code replaces $0, $1, and so on in SKILL.md with the slash command's arguments.
        found = [
            "{}:{}: {}".format(path.relative_to(SOURCE), number, line.strip())
            for root in SKILL_ROOTS
            for path in sorted(root.glob("*/SKILL.md"))
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if re.search(r"\$\d", line)
        ]
        self.assertEqual(found, [], "Write amounts such as 7 cents or 0.07 USD:\n" + "\n".join(found))

    def test_no_skill_disables_model_invocation(self):
        disabled = []
        for root in (*SKILL_ROOTS, SOURCE / ".agents/skills"):
            if not root.exists():
                continue
            for path in sorted(root.glob("*/SKILL.md")):
                parts = path.read_text(encoding="utf-8").split("---", 2)
                if len(parts) == 3 and re.search(r"(?im)^\s*disable-model-invocation\s*:", parts[1]):
                    disabled.append(str(path.relative_to(SOURCE)))
            for path in sorted(root.glob("*/agents/openai.yaml")):
                uncommented = "\n".join(
                    re.sub(r"(?:^|\s)#.*$", "", line)
                    for line in path.read_text(encoding="utf-8").splitlines()
                )
                if re.search(r'(?i)["\']?allow_implicit_invocation["\']?\s*:\s*["\']?false\b', uncommented):
                    disabled.append(str(path.relative_to(SOURCE)))
        self.assertEqual(disabled, [], "Skills must stay model-invoked:\n" + "\n".join(disabled))

    def test_review_pr_copies_provider_execution_invocations(self):
        def invocations(skill_path):
            text = (SOURCE / "skills" / skill_path).read_text(encoding="utf-8")
            blocks = re.findall(r"^```bash\n(.*?)^```", text, re.DOTALL | re.MULTILINE)
            return {block for block in blocks if block.startswith(("codex ", "claude ", "agy "))}

        providers = invocations("arena/PROVIDERS.md")
        self.assertEqual({block.split()[0] for block in providers}, {"codex", "claude", "agy"})
        self.assertEqual(invocations("review-pr/SKILL.md"), providers)


if __name__ == "__main__":
    unittest.main()
