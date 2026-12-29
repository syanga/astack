import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3


PATTERNS = {
    "premature_stop": (r"why (?:did you stop|are you stopping)|keep going|stopped (?:without|prematurely)"
                       r"|why .{1,60}stop working"),
    "permission": (r"why (?:did you (?:have to )?ask|are you asking|do i (?:have|need) to)"
                   r"|stop asking|don't ask me|already (?:approved|authorized)|do it yourself"),
    "verification": (r"still (?:broken|not working|doesn't work|failing|not loading)"
                     r"|did you (?:actually |even )?(?:test|verify|check)|are you sure .{1,60}deployed"),
    "instructions": (r"you (?:ignored|missed|forgot|were supposed to)"
                     r"|i (?:told|asked) you (?:not )?to|why did you skip"),
    "clarity": (r"eli5|i(?:'m| am) (?:still )?(?:confused|not sure i understand)"
                r"|plain english|human readable|what do you mean"),
    "pr_delivery": (r"why (?:not|can't we|didn't you|wait to) (?:just )?merge"
                    r"|did you (?:push|commit|open (?:a |the )?pr)|did not commit"),
    "context_loss": (r"we (?:already|previously) (?:agreed|decided|established)"
                     r"|you keep doing|you keep making|forgotten|lost context|i already told you"),
    "tool_misuse": (r"wrong (?:tool|skill|browser|machine|worktree|branch)|calling .{1,60} incorrectly"
                    r"|why (?:are you|aren't you|are you not) using"),
    "goal_drift": (r"without achieving|(?:not|isn't) (?:the goal|what i (?:asked|wanted))"
                   r"|wrong direction|misunderstood|in the right direction"),
}


TOOL_PATTERNS = {
    "test_import": r"no module named ['\"]tests\.test_\w+",
    "missing_module": r"no module named",
    "python_command": r"command not found: python|python: (?:command )?not found",
    "preview_tab": r"multiple browser tabs|preview tab .{1,80} was not found",
    "task_finished": r"is not running .status: completed",
    "thread_active": r"thread .{1,180} is still running",
    "invalid_parameters": r"invalid parameters for tool",
}


def failed_tools(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        yield from db.execute("""
            SELECT i.thread_id, i.turn_item_id, json_extract(i.payload_json, '$.output')
            FROM orchestration_v2_projection_turn_items i
            JOIN orchestration_v2_projection_threads t USING (thread_id)
            WHERE t.deleted_at IS NULL AND i.status = 'failed'
                AND i.type IN ('command_execution', 'dynamic_tool')
                AND CASE WHEN json_valid(i.payload_json) THEN json_type(i.payload_json) = 'object' END
            ORDER BY i.thread_id, i.turn_item_id
        """)


def t3_messages(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        yield from db.execute("""
            SELECT m.thread_id, m.message_id, json_extract(m.payload_json, '$.text')
            FROM orchestration_v2_projection_messages m
            JOIN orchestration_v2_projection_threads t USING (thread_id)
            WHERE t.deleted_at IS NULL AND m.role = 'user' AND json_valid(m.payload_json)
                AND json_extract(m.payload_json, '$.createdBy') = 'user'
                AND json_extract(m.payload_json, '$.scheduledTaskId') IS NULL
            ORDER BY m.thread_id, m.message_id
        """)


def history(path, session_key, text_key):
    with path.open(encoding="utf-8") as lines:
        for number, line in enumerate(lines, 1):
            record = json.loads(line)
            if not isinstance(record, dict) or not all(isinstance(record.get(k), str) for k in (session_key, text_key)):
                raise ValueError(f"Expected {session_key} and {text_key} on line {number}")
            yield record[session_key], number, record[text_key]


def summarize(messages, exclude, locators, patterns=PATTERNS, unit="messages"):
    counts = {name: Counter() for name in ["all", *patterns]}
    evidence = []
    for thread, position, text in messages:
        if thread in exclude:
            continue
        counts["all"][thread] += 1
        normalized = " ".join(str(text or "").lower().replace("’", "'").split())
        hits = [name for name, pattern in patterns.items() if re.search(rf"\b(?:{pattern})\b", normalized)]
        for name in hits:
            counts[name][thread] += 1
        if locators and hits:
            evidence.append({"thread": thread, "position": position, "families": hits})
    families = {name: {unit: sum(count.values()), "threads": len(count)}
                for name, count in counts.items()}
    report = families.pop("all")
    report["families"] = families
    if locators:
        report["locators"] = evidence
    return report


def main():
    parser = argparse.ArgumentParser(description="Count overlapping correction candidates, not confirmed failures.")
    parser.add_argument("--t3", type=Path, help="T3 statev2.sqlite")
    parser.add_argument("--tools", action="store_true", help="Also scan failed T3 commands and tool calls")
    parser.add_argument("--codex", type=Path, help="Codex history.jsonl")
    parser.add_argument("--claude", type=Path, help="Claude Code history.jsonl")
    parser.add_argument("--exclude-thread", action="append", default=[])
    parser.add_argument("--locators", action="store_true", help="Include private thread IDs and T3 message IDs or JSONL line numbers")
    args = parser.parse_args()
    if args.tools and not args.t3:
        parser.error("--tools requires --t3")
    sources = {}
    if args.t3:
        sources["t3"] = t3_messages(args.t3)
    if args.codex:
        sources["codex"] = history(args.codex, "session_id", "text")
    if args.claude:
        sources["claude"] = history(args.claude, "sessionId", "display")
    if not sources:
        parser.error("Provide at least one history source")
    try:
        report = {name: summarize(rows, args.exclude_thread, args.locators) for name, rows in sources.items()}
        if args.tools:
            report["failed_tools"] = summarize(failed_tools(args.t3), args.exclude_thread, args.locators,
                                               TOOL_PATTERNS, "events")
        print(json.dumps(report, indent=2))
    except (OSError, sqlite3.Error, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
