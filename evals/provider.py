import json
import os
from pathlib import Path
import subprocess
import tempfile


SCHEMA = json.dumps({
    "type": "object",
    "properties": {"action": {"type": "string"}, "argument": {"type": "string"}},
    "required": ["action", "argument"],
    "additionalProperties": False,
})


def decide(harness: str, model: str, system: str, prompt: str) -> dict:
    if harness not in ("codex", "claude"):
        raise ValueError("unknown harness")
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory).resolve()
        workspace = home / "workspace"
        workspace.mkdir()
        instructions = home / "instructions.md"
        instructions.write_text(system, encoding="utf-8")
        env = {"HOME": str(home), "PATH": os.environ["PATH"]}
        config = home / f".{harness}"
        config.mkdir()
        if harness == "codex":
            schema = home / "schema.json"
            schema.write_text(SCHEMA)
            env["CODEX_HOME"] = str(config)
            auth = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
            command = [
                "codex", "exec", "--model", model, "--effort", "low", "--ephemeral",
                "-c", 'approval_policy="never"', "--disable", "sleep_tool",
                "--sandbox", "read-only", "--skip-git-repo-check", "--ignore-user-config",
                "--ignore-rules", "--web-search", "disabled", "--no-subagents", "--no-read-memories",
                "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "hooks",
                "--disable", "plugins", "--disable", "apps", "--disable", "computer_use",
                "--disable", "browser_use", "--disable", "image_generation", "--disable", "view_image",
                "-c", f"model_instructions_file={json.dumps(str(instructions))}",
                "--output-schema", str(schema), "-",
            ]
        else:
            env["CLAUDE_CONFIG_DIR"] = str(config)
            auth = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / ".credentials.json"
            command = [
                "claude", "-p", "--model", model, "--tools", "", "--strict-mcp-config",
                "--setting-sources", "", "--restricted", "--no-session-persistence",
                "--disable-slash-commands", "--system-prompt-file", str(instructions),
                "--output-format", "json", "--json-schema", SCHEMA,
            ]
        if auth.is_file():
            (config / auth.name).symlink_to(auth.resolve())
        try:
            result = subprocess.run(command, input=prompt, cwd=workspace, env=env,
                                    encoding="utf-8", capture_output=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired, UnicodeError) as exc:
            raise RuntimeError(f"{harness} {type(exc).__name__}") from None
        if result.returncode:
            if harness == "claude" and "hour limit" in result.stdout:
                raise RuntimeError("claude usage limit")
            raise RuntimeError(f"{harness} exited {result.returncode}")
        try:
            reply = json.loads(result.stdout)
        except json.JSONDecodeError:
            raise RuntimeError(f"{harness} returned invalid JSON") from None
        if harness == "claude":
            if not isinstance(reply, dict) or reply.get("is_error"):
                raise RuntimeError("claude request failed")
            reply = reply.get("structured_output")
        if (not isinstance(reply, dict) or reply.keys() != {"action", "argument"}
                or not all(isinstance(v, str) for v in reply.values()) or not reply["action"].strip()):
            raise RuntimeError(f"{harness} returned an invalid action")
        return reply
