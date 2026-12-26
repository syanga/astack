#!/usr/bin/env python3
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


WORK = Path("/home/user/astack-work")
READY = {"ready", "idle", "running"}
STARTING = {"pending", "provisioned", "starting", "cloning"}


def boat(*args, timeout=180):
    result = subprocess.run(["boat", *args], stdin=subprocess.DEVNULL, capture_output=True,
                            text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"boat {args[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout


def label(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value):
        raise argparse.ArgumentTypeError(f"invalid name: {value!r}")
    return value


def filters(labels):
    return [arg for key, value in labels.items() for arg in ("--label", f"{key}={value}")]


def lookup(labels):
    page = json.loads(boat("list", "--all", *filters(labels), "--json"))
    boxes = page["sandboxes"]
    if page["pageInfo"]["hasMore"] is not False or not isinstance(boxes, list) or len(boxes) > 1:
        raise RuntimeError("incomplete or ambiguous sandbox list")
    if not boxes:
        return None
    box = boxes[0]
    if not isinstance(box["labels"], dict) or not labels.items() <= box["labels"].items():
        raise RuntimeError("sandbox labels do not match")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", box["id"]) or box["id"] in ("self", "current"):
        raise RuntimeError("invalid sandbox ID")
    return box


def wait_for_restore(box_id):
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        info = json.loads(boat("info", box_id, "--json", timeout=60))["sandbox"]
        if info["id"] != box_id or info["state"] not in READY | STARTING:
            raise RuntimeError(f"unexpected sandbox or state for {box_id}")
        if info["hydrated"] is True and info["state"] in READY:
            return
        time.sleep(3)
    raise RuntimeError(f"timed out restoring {box_id}")


def start(args, labels, box):
    snapshot = hashlib.sha256(args.snapshot.encode()).hexdigest()[:32]
    ttl = ["--ttl", str(args.ttl)]
    created = box is None
    if created:
        result = boat("new", "--from", args.snapshot, "--type", args.type, "--no-env",
                      "--visibility", "private", *ttl, *filters(labels), "--label", f"snapshot={snapshot}", "--json")
        events = (json.loads(line) for line in result.splitlines() if line.strip())
        ids = {event["id"] for event in events if "id" in event}
        box = lookup(labels)
        if not box or ids != {box["id"]}:
            raise RuntimeError("could not confirm the new sandbox, check status before retrying")
    if box["labels"]["snapshot"] != snapshot:
        raise RuntimeError("this lane uses another snapshot, choose a different lane")
    box_id = box["id"]
    if box["state"] == "stopped" and not created:
        boat("resume", box_id, "--no-env", *ttl)
    elif box["state"] in READY | STARTING:
        if not created:
            boat("extend", box_id, *ttl)
    else:
        raise RuntimeError(f"cannot use {box_id} in state {box['state']}")
    wait_for_restore(box_id)
    return box_id


def local_file(value):
    path = Path(value)
    if (not path.parts or path.is_absolute() or any(part.lower() in ("..", ".git") for part in path.parts)
            or any(p.is_symlink() for p in (path, *path.parents))
            or (path.exists() and not path.is_file())):
        raise ValueError(f"expected a relative file without links: {value}")
    return path


PREPARE = """
from pathlib import Path
import sys
root = Path(sys.argv[1])
if root.is_symlink():
    sys.exit("linked work directory")
root.mkdir(exist_ok=True)
for arg in sys.argv[3:]:
    path = root
    for part in Path(arg).parts:
        path /= part
        if path.is_symlink():
            sys.exit("linked path: " + arg)
    if sys.argv[2] == "put":
        path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() or sys.argv[2] == "get":
        if not path.is_file():
            sys.exit("expected a regular file: " + arg)
"""


def upload(box_id, paths):
    boat("exec", box_id, "--", "python3", "-I", "-c", PREPARE, WORK, "put", *paths)
    for path in paths:
        boat("files", "put", box_id, path.absolute(), WORK / path, timeout=1800)


def pull(box_id, paths):
    status = 0
    for path in paths:
        try:
            boat("exec", box_id, "--", "python3", "-I", "-c", PREPARE, WORK, "get", path)
            local_file(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=path.parent.absolute()) as tmp:
                target = Path(tmp) / "artifact"
                boat("files", "get", box_id, WORK / path, target, timeout=1800)
                target.replace(path)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            print(f"pull failed for {path}: {error}", file=sys.stderr)
            status = 1
    return status


def stream(box_id, args):
    command = ["boat", "exec", box_id, "--stream", "--json", "--timeout", str(args.ttl), "--",
               "sh", "-c", 'cd "$1" && shift && exec "$@"', "sh", WORK, *args.command]
    outputs = {"stdout": sys.stdout, "stderr": sys.stderr}
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          encoding="utf-8") as process:
        for line in process.stdout:
            frame = json.loads(line)
            kind = frame.get("type")
            if kind in outputs:
                print(frame["data"], file=outputs[kind], end="", flush=True)
            elif kind == "error" or frame.get("event") == "error":
                print(line, file=sys.stderr, end="")
        return process.wait()


def run(args, labels):
    box = lookup(labels)
    if args.action == "status":
        print(f"{box['id']} {box['state']}" if box else "No sandbox")
        return 0
    if args.action == "exec":
        box_id = start(args, labels, box)
        print(f"Boat sandbox {box_id}", file=sys.stderr)
        upload(box_id, args.input)
        code = stream(box_id, args)
        pull_status = pull(box_id, args.pull)
        return code or pull_status
    if not box:
        if args.action == "pull":
            raise RuntimeError("no sandbox for this project and lane")
        return 0
    if args.action == "delete":
        boat("delete", box["id"], "--yes")
    elif args.action == "stop":
        if box["state"] != "stopped":
            boat("stop", box["id"])
    else:
        wait_for_restore(box["id"])
        return pull(box["id"], args.pull)
    return 0


def main():
    parser = argparse.ArgumentParser(description="Run CPU commands on a persistent Boat sandbox.")
    actions = parser.add_subparsers(dest="action", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--project", required=True, type=label)
    common.add_argument("--lane", required=True, type=label)
    execute = actions.add_parser("exec", parents=[common], help="create, resume or reuse a sandbox")
    execute.add_argument("--snapshot", required=True, type=label)
    execute.add_argument("--type", choices=["small", "default", "large"], default="small", help="size at creation")
    execute.add_argument("--ttl", type=int, default=3600, help="lifetime in seconds (default 3600)")
    execute.add_argument("--input", action="append", default=[], type=local_file, help="upload a file, repeatable")
    execute.add_argument("--pull", action="append", default=[], type=local_file, help="retrieve a file, repeatable")
    execute.add_argument("command", nargs=argparse.REMAINDER)
    actions.add_parser("status", parents=[common], help="show sandbox ID and state")
    actions.add_parser("stop", parents=[common], help="pause and preserve the disk")
    delete = actions.add_parser("delete", parents=[common], help="permanently delete the lane")
    delete.add_argument("--yes", action="store_true", required=True)
    pull = actions.add_parser("pull", parents=[common], help="retrieve files from a running sandbox")
    pull.add_argument("pull", nargs="+", type=local_file)
    args = parser.parse_args()
    if args.action == "exec":
        if args.command[:1] == ["--"]:
            args.command.pop(0)
        if not args.command or args.ttl <= 0:
            parser.error("exec requires a command and a positive TTL")
        for path in args.input:
            if not path.is_file():
                parser.error(f"input file missing: {path}")
    os.environ["BOAT_NO_UPDATE"] = "1"
    labels = {"app": "astack-runner", "project": args.project, "lane": args.lane}
    if args.action in {"status", "stop"}:
        return run(args, labels)
    locks = Path.home() / ".cache/astack/boat-run"
    locks.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (locks / f"{args.project}+{args.lane}").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("lane in use by another local runner") from None
        return run(args, labels)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired, KeyError, TypeError) as error:
        sys.exit(f"boat-run: {error}")
