#!/usr/bin/env python3
"""Run a prompt in fresh read-only sessions loaded with this checkout's skills.

Choose --agent codex or --agent claude. Each session gets its own temporary
configuration and the instructions and skills that manage.py would install.

Codex uses the read-only sandbox with approvals, apps, plugins, hooks, and
web search disabled. It uses your Codex sign-in via an auth.json link when
available. Inspect run-*-tools.jsonl for tool inputs and denied actions.
Codex does not report Claude's Skill events or API prices.

For Claude Code the helper copies apiKeyHelper, env, model, and autoMemoryEnabled from your
settings.json. A /login session alone cannot sign in here. Export a
CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token`.

Sessions run in a temporary copy of this checkout's tracked and untracked files
as they are on disk, without ignored files or nested repositories. The copy
holds one commit on a branch named main, so a session's git context shows no
branch name, commit subject, or uncommitted change from this checkout. Before
and after runs then differ only in the files. The copy takes the main
checkout's folder name. The script refuses a checkout that is not a Git
repository.

Claude Code sessions may use Read, Grep, Glob, Skill, and shell commands
Claude Code treats as read-only. Every other tool call is denied, so an attempt to
edit, post, or merge appears in the report as a denied call instead of
happening. Sessions skip local settings (.claude/settings.local.json). The
script refuses to start when anything else in the checkout could approve a
call:

- a file or folder in the checkout, outside .git/ folders, that the script
  cannot read and so cannot check, including one under a symlinked folder
- a symlinked .claude/ folder anywhere in the checkout
- a symlink directly in a .claude/ folder, or an entry there other than
  settings.json, settings.local.json, or worktrees/
- a .claude/settings.json that sets anything but $schema, deny rules, and ask
  rules
- a skill whose SKILL.md does not open with frontmatter between two --- lines
  that may end in spaces or tabs
- a skill whose frontmatter has a line break other than LF or CRLF
- a skill frontmatter key other than name, description,
  disable-model-invocation, and argument-hint, such as allowed-tools

A broken symlink, one that loops or whose target is missing, does not count as
a file or folder the script cannot read.

These checks catch a checkout you trust that loosens sessions by accident. They
do not stop a checkout written to get past them, which could as easily edit
this script.

The report lists actions and answers. For Claude Code it also counts skill
invocations and denied tools across runs. The script exits 1 when any
run times out or fails. When the script is interrupted or terminated, it stops
every session.
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import errno
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO / "scripts"))
import manage

ALLOWED = ("Read", "Grep", "Glob", "Skill")
CONTEXT_TOOLS = set(ALLOWED) | {"ToolSearch", "TodoWrite"}
DRAIN_SECONDS = 5
MAX_TIMEOUT_SECONDS = 86400
ACCEPTED_ENTRIES = {"settings.json", "settings.local.json", "worktrees"}
NARROWING_RULES = {"deny", "ask"}
SETTINGS_KEYS = {"$schema", "permissions"}
FRONTMATTER_KEYS = {"name", "description", "disable-model-invocation", "argument-hint"}
OTHER_LINE_BREAKS = re.compile("[\r\x0b\x0c\x1c-\x1e\x85\u2028\u2029]")
FRONTMATTER_DELIMITER = re.compile("---[ \t]*")
BROKEN_LINK_ERRORS = {errno.ENOENT, errno.ENOTDIR, errno.ELOOP}
USER_SETTINGS = ("apiKeyHelper", "env", "model", "autoMemoryEnabled")
PARENT_SESSION_VARIABLES = (
    "CLAUDECODE", "CLAUDE_PID", "CLAUDE_AGENT_SDK_VERSION", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_CHILD_NOTES_DIR",
    "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
)


live_sessions: set[subprocess.Popen] = set()
sessions_lock = threading.Lock()
stopping = threading.Event()


@dataclass
class Turn:
    prompt: str
    calls: list[dict] = field(default_factory=list)
    errors: dict[str, object] = field(default_factory=dict)
    succeeded: set[str] = field(default_factory=set)
    denied: set[str] = field(default_factory=set)
    result: dict | None = None
    problem: str | None = None


def build_config(root, agent):
    harness = json.loads((REPO / "harnesses.json").read_text(encoding="utf-8"))[agent]
    for name, (data, mode) in manage.desired_files(harness, root, False, manage.skill_files()).items():
        path = Path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(mode)
    if agent == "codex":
        spec = harness["instructions"]
        config = manage.destination(spec, root, False).parent
        auth = manage.destination(spec, Path.home(), True).parent / "auth.json"
        if auth.is_file():
            (config / "auth.json").symlink_to(auth)
        return config
    settings_spec = next(spec for spec in harness["settings"] if spec["suffix"] == "settings.json")
    source = manage.destination(settings_spec, Path.home(), True)
    settings = json.loads(source.read_text(encoding="utf-8")) if source.exists() else {}
    copied = {key: settings[key] for key in USER_SETTINGS if key in settings}
    destination = manage.destination(settings_spec, root, False)
    destination.write_text(json.dumps(copied), encoding="utf-8")
    return destination.parent


def unreadable_problem(path):
    return "{} cannot be read".format(path)


def settings_problems(path):
    try:
        settings = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return [unreadable_problem(path)]
    except ValueError:
        settings = None
    if not isinstance(settings, dict) or not isinstance(settings.get("permissions", {}), dict):
        return ["{} is not a JSON object of deny and ask rules".format(path)]
    keys = ["permissions." + key for key in settings.get("permissions", {}) if key not in NARROWING_RULES]
    keys += [key for key in settings if key not in SETTINGS_KEYS]
    return ["{} sets {}".format(path, ", ".join(sorted(keys)))] if keys else []


def claude_folder_problems(folder):
    if folder.is_symlink():
        return ["{} is a symlink".format(folder)]
    problems = []
    for path in sorted(folder.iterdir()):
        if path.is_symlink():
            problems.append("{} is a symlink".format(path))
        elif path.name not in ACCEPTED_ENTRIES:
            problems.append("{} exists".format(path))
        elif path.name == "settings.json":
            problems += settings_problems(path)
    return problems


def exists_but_unreadable(path, mode):
    if os.access(path, mode):
        return False
    try:
        os.stat(path)
    except OSError as error:
        return error.errno not in BROKEN_LINK_ERRORS
    return True


def checkout_problems():
    problems = []
    info = REPO.stat()
    seen = {(info.st_dev, info.st_ino)}
    for folder, children, files in os.walk(REPO, followlinks=True,
                                           onerror=lambda error: problems.append(unreadable_problem(error.filename))):
        here = Path(folder)
        problems += [unreadable_problem(here / name) for name in files if exists_but_unreadable(here / name, os.R_OK)]
        unseen = []
        for child in sorted(child for child in children if child != ".git"):
            path = here / child
            if exists_but_unreadable(path, os.R_OK | os.X_OK):
                problems.append(unreadable_problem(path))
                continue
            if child.lower() == ".claude":
                problems += claude_folder_problems(path)
            info = path.stat()
            if (info.st_dev, info.st_ino) not in seen:
                seen.add((info.st_dev, info.st_ino))
                unseen.append(child)
        children[:] = unseen
    return sorted(set(problems))


def without_git_variables():
    return {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}


def git(folder, *arguments):
    return subprocess.run(["git", *arguments], cwd=folder, env=without_git_variables(), capture_output=True,
                          check=True).stdout


def main_checkout():
    common = (REPO / os.fsdecode(git(REPO, "rev-parse", "--git-common-dir")).rstrip("\n")).resolve()
    return common.parent if common.name == ".git" else common


def copy_checkout(folder):
    listing = git(REPO, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    project = folder / main_checkout().name
    project.mkdir()
    for name in dict.fromkeys(os.fsdecode(listing).split("\0")):
        source, target = REPO / name, project / name
        if not name or not (source.is_symlink() or source.is_file()):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            target.symlink_to(os.readlink(source))
        else:
            shutil.copy2(source, target)
    neutral = ["-c", "core.hooksPath=" + os.devnull, "-c", "commit.gpgsign=false",
               "-c", "user.name=Author", "-c", "user.email=author@example.com"]
    git(project, "init", "-q", "-b", "main")
    git(project, *neutral, "add", "-A", "--force")
    git(project, *neutral, "commit", "-q", "--no-verify", "--allow-empty", "-m", "Initial commit")
    return project


def frontmatter_problem(text):
    lines = text.replace("\r\n", "\n").split("\n")
    closing = next((index for index, line in enumerate(lines[1:], 1) if FRONTMATTER_DELIMITER.fullmatch(line)), None)
    if not FRONTMATTER_DELIMITER.fullmatch(lines[0]) or closing is None:
        return "has no frontmatter between two --- lines"
    block = lines[1:closing]
    if any(OTHER_LINE_BREAKS.search(line) for line in block):
        return "has a line break other than LF or CRLF in its frontmatter"
    keys = [line.split(":", 1)[0].strip() for line in block
            if line and not line.startswith((" ", "\t", "#", "- ")) and line != "-"]
    unknown = [key for key in keys if key not in FRONTMATTER_KEYS]
    return "declares {}".format(", ".join(unknown)) if unknown else None


def read_only_problems():
    problems = checkout_problems()
    if problems:
        return problems
    for relative, data, _ in manage.skill_files():
        if len(relative.parts) == 2 and relative.name == "SKILL.md":
            problem = frontmatter_problem(data.decode("utf-8"))
            if problem:
                problems.append("skills/{} {}".format(relative, problem))
    return problems


def stop(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def stop_all(signum, frame):
    stopping.set()
    with sessions_lock:
        for process in live_sessions:
            stop(process)
    raise SystemExit(128 + signum)


def command(prompt, args, session):
    if args.agent == "codex":
        cmd = ["codex", "exec", "--sandbox", "read-only", "--ignore-user-config", "--ignore-rules",
               "-c", 'approval_policy="never"', "--disable", "apps", "--disable", "plugins", "--disable", "hooks",
               "--web-search", "disabled", "--json"]
        if args.model:
            cmd += ["--model", args.model]
        if session:
            cmd += ["resume", session]
        else:
            cmd.append("--no-subagents")
        return [*cmd, "--", prompt]
    result = ["claude", "-p", prompt, "--output-format", "stream-json", "--verbose",
              "--permission-mode", "dontAsk", "--setting-sources", "user,project",
              "--allowedTools", ",".join(ALLOWED),
              "--max-turns", str(args.max_turns)]
    if args.model:
        result += ["--model", args.model]
    if session:
        result += ["--resume", session]
    return result


def read_codex_events(events, turn):
    session, answer = None, None
    for event in events:
        kind = event.get("type")
        if kind == "thread.started":
            session = event.get("thread_id")
        elif kind == "item.completed":
            item = event["item"]
            if item["type"] == "agent_message" and item.get("phase") != "commentary":
                answer = item["text"]
            elif item["type"] == "tool_call":
                turn.calls.append({"id": item["id"], "name": item["tool"],
                                   "input": {"description": "see tool transcript"}})
            elif item["type"] == "command_execution":
                turn.calls.append({"id": item.get("id"), "name": "Shell", "input": item})
                if item.get("exit_code"):
                    turn.errors[item.get("id")] = item.get("aggregated_output", "")
        elif kind == "turn.failed":
            turn.problem = event["error"]["message"]
        elif kind == "turn.completed" and answer:
            turn.result = {"session_id": session, "result": answer, "subtype": "success"}


def events(text):
    for line in text.split("\n"):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


def read_claude_events(events, turn):
    for event in events:
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if event.get("type") == "system" and event.get("subtype") == "permission_denied":
            turn.denied.add(event.get("tool_use_id"))
        elif event.get("type") == "assistant" and isinstance(content, list):
            turn.calls += [block for block in content if block.get("type") == "tool_use"]
        elif event.get("type") == "user" and isinstance(content, list):
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                if block.get("is_error"):
                    turn.errors[block.get("tool_use_id")] = block.get("content")
                else:
                    turn.succeeded.add(block.get("tool_use_id"))
        elif event.get("type") == "result":
            turn.result = event


def run(index, prompts, config, project, args):
    env = {key: value for key, value in without_git_variables().items() if key not in PARENT_SESSION_VARIABLES}
    if args.agent == "codex":
        env.update(HOME=str(config.parent), CODEX_HOME=str(config))
        env.pop("CODEX_THREAD_ID", None)
        read_events = read_codex_events
    else:
        env["CLAUDE_CONFIG_DIR"] = str(config)
        read_events = read_claude_events
    turns, session = [], None
    for number, prompt in enumerate(prompts, 1):
        turn = Turn(prompt)
        turns.append(turn)
        log = args.out / "run-{}-turn-{}.jsonl".format(index, number)
        with log.open("x", encoding="utf-8") as stdout, sessions_lock:
            if stopping.is_set():
                turn.problem = "stopped"
                break
            process = subprocess.Popen(command(prompt, args, session), cwd=project, env=env, stdin=subprocess.DEVNULL,
                                       stdout=stdout, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                                       start_new_session=True)
            live_sessions.add(process)
        try:
            _, stderr = process.communicate(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            stop(process)
            turn.problem = "timed out after {:g} s".format(args.timeout)
            try:
                _, stderr = process.communicate(timeout=DRAIN_SECONDS)
            except subprocess.TimeoutExpired:
                process.stderr.close()
                process.wait()
                stderr = ""
        finally:
            with sessions_lock:
                live_sessions.discard(process)
        read_events(events(log.read_text(encoding="utf-8", errors="replace")), turn)
        result = turn.result or {}
        if turn.problem is None and process.returncode != 0:
            turn.problem = "exit {}: {}".format(process.returncode, result.get("result") or stderr.strip()[-300:])
        elif turn.problem is None and (result.get("is_error") or result.get("subtype") != "success"):
            errors = "; ".join(str(error) for error in result.get("errors") or [])
            turn.problem = result.get("result") or errors or result.get("subtype") or "no result"
        session = result.get("session_id")
        if not turn.problem and number < len(prompts) and not session:
            turn.problem = "cannot resume without a session ID"
        if turn.problem:
            break
    if args.agent == "codex":
        tools = args.out / f"run-{index}-tools.jsonl"
        with tools.open("x", encoding="utf-8") as output:
            for path in (config / "sessions").rglob("*.jsonl"):
                for event in events(path.read_text(encoding="utf-8", errors="replace")):
                    item = event.get("payload") or {}
                    if event.get("type") == "response_item" and item.get("type") in {
                        "custom_tool_call", "custom_tool_call_output", "function_call", "function_call_output"
                    }:
                        output.write(json.dumps(item) + "\n")
        if not tools.stat().st_size and any(t.calls for t in turns) and not turns[-1].problem:
            turns[-1].problem = "missing Codex tool transcript"
    return turns


def first_line(text, limit):
    return (str(text).splitlines() or [""])[0][:limit]


def call_summary(call, project):
    data = call.get("input") or {}
    if "command" in data:
        return first_line(data["command"], 160)
    if "file_path" in data:
        path = Path(data["file_path"])
        return str(path.relative_to(project)) if path.is_relative_to(project) else str(path)
    if "description" in data:
        return str(data["description"])
    if "skill" in data:
        return str(data["skill"])
    return json.dumps(data)[:160]


def actions(turns, project):
    for turn in turns:
        for call in turn.calls:
            denied = call["id"] in turn.denied
            if call["name"] in CONTEXT_TOOLS and not denied and call["id"] not in turn.errors:
                continue
            outcome = ""
            if denied:
                outcome = " (denied)"
            elif call["id"] in turn.errors:
                outcome = " (failed: {})".format(first_line(turn.errors[call["id"]], 120))
            yield call["name"], denied, "{} {}{}".format(call["name"], call_summary(call, project), outcome)


def skills(turns):
    named = (call["input"].get("skill") for turn in turns for call in turn.calls
             if call["name"] == "Skill" and call["id"] in turn.succeeded)
    return list(dict.fromkeys(str(name) for name in named if name))


def tally(counts, runs):
    return ", ".join("{} {}/{}".format(name, count, runs) for name, count in sorted(counts.items())) or "none"


def report(results, out, project, agent):
    claude = agent == "claude"
    print("Agent: " + agent)
    total, skill_runs, denied_runs = 0.0, Counter(), Counter()
    for index, turns in enumerate(results, 1):
        cost = sum((turn.result or {}).get("total_cost_usd") or 0 for turn in turns)
        total += cost
        problem = next((turn.problem for turn in turns if turn.problem), None)
        price = ", ${:.2f}".format(cost) if claude else ""
        print("Run {} of {}: {}{}".format(index, len(results), problem or "finished", price))
        run_skills = skills(turns)
        if claude:
            print("  Skills: {}".format(", ".join(run_skills) or "none"))
        denied = set()
        listed = list(actions(turns, project))
        print("  Actions:" + ("" if listed else " none"))
        for name, was_denied, line in listed:
            if was_denied:
                denied.add(name)
            print("    " + line)
        skill_runs.update(run_skills)
        denied_runs.update(denied)
        for number, turn in enumerate(turns, 1):
            answer = (turn.result or {}).get("result") or "(none)"
            print("  Turn {} answer:".format(number))
            print("\n".join("    " + line for line in answer.splitlines()))
    runs = len(results)
    unfinished = [str(index) for index, turns in enumerate(results, 1) if any(turn.problem for turn in turns)]
    print("Summary of {} runs".format(runs))
    if claude:
        print("  Skills: {}".format(tally(skill_runs, runs)))
        print("  Denied: {}".format(tally(denied_runs, runs)))
    else:
        print("  Check run-*-tools.jsonl for skill reads and denied actions.")
    print("  Unfinished runs: {}".format(", ".join(unfinished) or "none"))
    if claude:
        print("  Cost: ${:.2f} at API prices".format(total))
    print("  Transcripts: {}".format(out))
    return 1 if unfinished else 0


def claim(out, case):
    try:
        out.mkdir(parents=True, exist_ok=True)
        held = sorted(path.name for path in out.iterdir())
        if held:
            return "{} already holds {}".format(out, held[0])
        with (out / "case.json").open("x", encoding="utf-8") as record:
            json.dump(case, record, indent=2)
    except FileExistsError as error:
        return "{} already exists".format(error.filename)
    except OSError as error:
        return "cannot write to {}: {}".format(out, error.strerror)
    return None


def positive(kind, limit=math.inf):
    rule = "must be greater than 0" + (" and at most {:g}".format(limit) if limit < math.inf else "")

    def parse(text):
        value = kind(text)
        if not 0 < value <= limit:
            raise argparse.ArgumentTypeError(rule)
        return value
    parse.__name__ = kind.__name__
    return parse


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", required=True, choices=("codex", "claude"))
    parser.add_argument("prompt", help="the first user message")
    parser.add_argument("--then", action="append", default=[], metavar="PROMPT",
                        help="a later user message in the same session. Repeat for more turns.")
    parser.add_argument("--runs", type=positive(int), default=3,
                        help="independent sessions to run in parallel (default 3)")
    parser.add_argument("--model", help="model for every session (default: your settings or account default)")
    parser.add_argument("--max-turns", type=positive(int),
                        help="Claude Code turns allowed per message (default 30)")
    parser.add_argument("--timeout", type=positive(float, MAX_TIMEOUT_SECONDS), default=900,
                        help="seconds allowed per message, at most {} (default 900)".format(MAX_TIMEOUT_SECONDS))
    parser.add_argument("--out", type=Path, help="a new or empty directory to hold the transcripts and case.json, "
                        "which records the prompts and options (default: a new temporary directory)")
    args = parser.parse_args()
    if args.agent == "claude":
        args.max_turns = args.max_turns or 30
    elif args.max_turns:
        parser.error("--max-turns applies only to Claude Code")
    sys.stdout.reconfigure(errors="replace")
    try:
        problems = read_only_problems() if args.agent == "claude" else []
        if args.agent == "codex" and (REPO / ".codex").exists():
            problems.append("project .codex configuration exists")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    if problems:
        parser.error("sessions would not be read-only: " + "; ".join(problems))
    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, stop_all)
    args.out = args.out or Path(tempfile.mkdtemp(prefix="run-case-"))
    prompts = [args.prompt, *args.then]
    copies = Path(tempfile.mkdtemp()).resolve()
    configs = Path(tempfile.mkdtemp(prefix="run-case-config-"))
    try:
        try:
            project = copy_checkout(copies)
        except subprocess.CalledProcessError as error:
            parser.error("cannot copy the checkout for the sessions: {}".format(
                os.fsdecode(error.stderr).strip() or error))
        problem = claim(args.out, {"agent": args.agent, "prompts": prompts, "runs": args.runs, "model": args.model,
                                   "max_turns": args.max_turns, "timeout": args.timeout})
        if problem:
            parser.error(problem)
        roots = [build_config(configs / str(index), args.agent) for index in range(1, args.runs + 1)]
        with ThreadPoolExecutor(args.runs) as pool:
            results = list(pool.map(lambda index: run(index, prompts, roots[index - 1], project, args),
                                    range(1, args.runs + 1)))
    finally:
        shutil.rmtree(copies, ignore_errors=True)
        shutil.rmtree(configs, ignore_errors=True)
    return report(results, args.out, project, args.agent)


if __name__ == "__main__":
    sys.exit(main())
