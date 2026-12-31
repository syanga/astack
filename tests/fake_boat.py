import json
import os
import sys

STATE = os.environ["FAKE_BOAT_DIR"]
BOX_HOME = "/home/user/"
STEPS = {"_box prepare": "setup", "_box run": "run"}


def emit(value):
    print(json.dumps(value), flush=True)


def fail(code, status, message):
    emit({"code": code, "error": message, "event": "error", "status": status})
    sys.exit(1)


def read_text(path):
    with open(path, "r", encoding="utf-8") as stream:
        return stream.read()


def write_text(path, text):
    with open(path, "w", encoding="utf-8") as stream:
        stream.write(text)


def read_plan():
    path = os.path.join(STATE, "plan.json")
    if not os.path.exists(path):
        return {}
    return json.loads(read_text(path))


def take(key):
    path = os.path.join(STATE, "plan.json")
    plan = json.loads(read_text(path)) if os.path.exists(path) else {}
    queue = plan.get(key) or []
    if not queue:
        return None
    plan[key] = queue[1:]
    write_text(path, json.dumps(plan))
    return queue[0]


def box(box_id):
    path = os.path.join(STATE, "boxes", box_id)
    if not os.path.isdir(path):
        fail("not_found", 404, "not found (404)")
    return path


def box_env(path):
    home = os.path.join(path, "home")
    machine = os.environ.get("FAKE_BOAT_BOX_MACHINE", os.environ.get("JOBGATE_MACHINE_FILE", ""))
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_") or key in ("GIT_CONFIG_NOSYSTEM", "GIT_CEILING_DIRECTORIES")}
    return dict(env, HOME=home, JOBGATE_HOME=home, PATH=os.environ["FAKE_BOAT_BOX_PATH"], JOBGATE_MACHINE_FILE=machine)


def option(args, name):
    return args[args.index(name) + 1] if name in args else None


def new(args):
    source = option(args, "--from")
    saved_source = os.path.join(STATE, "saved", source) if source is not None else None
    if source is not None and not os.path.isdir(saved_source):
        if take("miss_after_created"):
            box_id = "bx_miss{}".format(os.getpid())
            os.makedirs(os.path.join(STATE, "boxes", box_id, "home"), exist_ok=True)
            emit({"event": "created", "id": box_id})
        fail("snapshot_not_found", 404, 'No saved snapshot "{}".'.format(source))
    error = take("new")
    if error and not error.get("after_created"):
        fail(error["code"], error["status"], error["error"])
    boxes_dir = os.path.join(STATE, "boxes")
    count = sum(1 for name in os.listdir(boxes_dir) if name.startswith("bx_")) if os.path.isdir(boxes_dir) else 0
    box_id = "bx_{}{}".format(count + 1, os.getpid())
    path = os.path.join(boxes_dir, box_id)
    os.makedirs(path, exist_ok=True)
    if source is None:
        os.mkdir(os.path.join(path, "home"))
    else:
        import shutil
        shutil.copytree(os.path.join(saved_source, "home"), os.path.join(path, "home"), symlinks=True)
        if take("never_hydrate"):
            open(os.path.join(path, "unhydrated"), "w").close()
    emit({"event": "created", "id": box_id, "ttlSeconds": int(option(args, "--ttl") or 0)})
    if error:
        if "detail" in error:
            print(error["detail"], file=sys.stderr)
        fail(error["code"], error["status"], error["error"])
    hold = take("hold_new")
    if hold:
        import time
        open(os.path.join(STATE, "new-held"), "w").close()
        time.sleep(hold)
    emit({"event": "ready", "id": box_id, "state": "ready"})


WRAP_SH = 'p=$$; "$@" >"$0/$p.out" 2>"$0/$p.err"; c=$?; printf %s "$c" >"$0/$p.exit.tmp" && mv "$0/$p.exit.tmp" "$0/$p.exit"'


def detach(path, command):
    import subprocess
    procs = os.path.join(path, "procs")
    os.makedirs(procs, exist_ok=True)
    process = subprocess.Popen(["/bin/sh", "-c", WRAP_SH, procs, *command], cwd=os.path.join(path, "home"),
                               env=box_env(path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, start_new_session=True)
    write_text(os.path.join(procs, "{}.command".format(process.pid)), " ".join(command))
    if "_box run" in " ".join(command):
        locked = take("lock_after_run")
        if locked:
            import time
            exit_path = os.path.join(procs, "{}.exit".format(process.pid))
            while not os.path.exists(exit_path):
                time.sleep(0.005)
            os.chmod(locked, 0o500)
    emit({"pid": process.pid, "processId": process.pid, "success": True})


def vanish(path):
    import shutil
    import signal
    import time
    procs = os.path.join(path, "procs")
    if os.path.isdir(procs):
        for name in os.listdir(procs):
            if name.endswith(".command"):
                try:
                    os.killpg(int(name.split(".")[0]), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
    for _ in range(50):
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.exists(path):
            break
        time.sleep(0.01)


def attach(path, pid):
    import signal
    import time
    procs = os.path.join(path, "procs")
    command = read_text(os.path.join(procs, "{}.command".format(pid)))
    step = next((name for marker, name in STEPS.items() if marker in command), None)
    emit({"processId": int(pid), "stdoutOffset": 0, "stderrOffset": 0, "type": "attached"})
    if os.path.exists(os.path.join(procs, "{}.oom".format(pid))):
        emit({"exitCode": None, "signal": "SIGKILL", "status": "exited", "type": "exit"})
        sys.exit(137)
    offsets = {"stdout": 0, "stderr": 0}
    plan = read_plan()
    planned = plan.get("vanish", [])
    stalls = plan.get("stall", [])
    stall = bool(stalls) and stalls[0] == step
    if stall:
        take("stall")
    frame_bytes = plan.get("frame_bytes") or 0
    late_drops = plan.get("drop_after_output", [])
    drop_after_output = bool(late_drops) and late_drops[0] == step
    if drop_after_output:
        take("drop_after_output")
    drops = plan.get("drop", [])
    exit_path = os.path.join(procs, "{}.exit".format(pid))
    if drops and drops[0] == step:
        take("drop")
        while not os.path.exists(exit_path):
            time.sleep(0.005)
        fail("unavailable", 503, "the connection dropped")
    if planned and planned[0] == step:
        take("vanish")
        time.sleep(0.02)
        vanish(path)
        fail("not_found", 404, "the connection to the box closed")
    out_of_memory = plan.get("oom", [])
    if out_of_memory and out_of_memory[0] == step:
        take("oom")
        try:
            os.killpg(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
        open(os.path.join(procs, "{}.oom".format(pid)), "w").close()
        emit({"exitCode": None, "signal": "SIGKILL", "status": "exited", "type": "exit"})
        sys.exit(137)
    out_path = os.path.join(procs, "{}.out".format(pid))
    err_path = os.path.join(procs, "{}.err".format(pid))
    while True:
        finished = os.path.exists(exit_path)
        for kind, file_path in (("stdout", out_path), ("stderr", err_path)):
            try:
                with open(file_path, "rb") as stream:
                    stream.seek(offsets[kind])
                    data = stream.read()
            except FileNotFoundError:
                data = b""
            if data and stall and kind == "stdout":
                newline = data.find(b"\n")
                if newline == -1:
                    continue
                first_line = data[:newline + 1]
                offsets[kind] += len(first_line)
                emit({"data": first_line.decode("utf-8", "replace"), "nextOffset": offsets[kind], "type": kind})
                time.sleep(600)
            for start in range(0, len(data), frame_bytes or len(data) or 1):
                piece = data[start:start + (frame_bytes or len(data))]
                offsets[kind] += len(piece)
                emit({"data": piece.decode("utf-8", "replace"), "nextOffset": offsets[kind], "type": kind})
        if finished and drop_after_output:
            fail("unavailable", 503, "the connection dropped")
        if finished:
            code = int(read_text(exit_path))
            emit({"exitCode": code, "signal": None, "status": "exited", "type": "exit"})
            sys.exit(code)
        if not os.path.isdir(path):
            fail("not_found", 404, "the box is gone")
        time.sleep(0.005)


def status(path, pid):
    if take("status_fail"):
        fail("unavailable", 503, "the box did not answer")
    if take("status_gone"):
        fail("not_found", 404, "not found (404)")
    procs = os.path.join(path, "procs")
    if os.path.exists(os.path.join(procs, "{}.oom".format(pid))):
        if take("status_without_memory_flag"):
            emit({"running": False, "exitCode": None, "signal": "SIGKILL"})
            return
        if take("status_not_out_of_memory"):
            emit({"running": False, "exitCode": None, "oomKilled": False, "signal": "SIGKILL"})
            return
        emit({"running": False, "exitCode": None, "oomKilled": True, "signal": "SIGKILL"})
        return
    exit_file = os.path.join(procs, "{}.exit".format(pid))
    code = int(read_text(exit_file)) if os.path.exists(exit_file) else None
    if code is not None:
        cli = take("cli_gone_after_status")
        if cli:
            os.replace(cli, cli + ".gone")
    emit({"running": code is None, "exitCode": code, "oomKilled": False, "signal": None})


def exec_(args):
    path = box(args[0])
    if "--attach" in args:
        attach(path, option(args, "--attach"))
    elif "--status" in args:
        status(path, option(args, "--status"))
    elif "--detach" in args:
        detach(path, args[args.index("--") + 1:])
    else:
        import subprocess
        result = subprocess.run(args[args.index("--") + 1:], cwd=os.path.join(path, "home"), env=box_env(path),
                                capture_output=True, text=True)
        emit({"exitCode": result.returncode, "stdout": result.stdout, "stderr": result.stderr, "oomKilled": False,
              "signal": None})
        sys.exit(result.returncode)


def scp(args):
    import shutil
    source, target = args
    box_id, _, remote = target.partition(":")
    path = box(box_id)
    if not remote.startswith(BOX_HOME):
        fail("bad_path", 400, "the fake copies only into " + BOX_HOME)
    rel = remote[len(BOX_HOME):]
    destination = os.path.join(path, "home", rel)
    shutil.copyfile(source, destination)
    uploads = os.path.join(STATE, "uploads")
    os.makedirs(uploads, exist_ok=True)
    shutil.copyfile(source, os.path.join(uploads, "{}-{}".format(len(os.listdir(uploads)) + 1, os.path.basename(destination))))


def snapshot(args):
    import shutil
    if args[0] == "rm":
        shutil.rmtree(os.path.join(STATE, "saved", args[1]), ignore_errors=True)
        emit({"removed": args[1]})
        return
    error = take("save")
    if error:
        fail(error["code"], error["status"], error["error"])
    path = box(args[0])
    saved = os.path.join(STATE, "saved", args[1])
    shutil.rmtree(saved, ignore_errors=True)
    os.makedirs(saved, exist_ok=True)
    shutil.copytree(os.path.join(path, "home"), os.path.join(saved, "home"), symlinks=True)
    emit({"status": "saving", "snapshot": {"name": args[1], "status": "saving"}})


def snapshots():
    saved_dir = os.path.join(STATE, "saved")
    saved = sorted(os.listdir(saved_dir)) if os.path.isdir(saved_dir) else []
    emit({"named": [{"name": name, "status": "ready"} for name in saved], "snapshots": []})


def info(box_id):
    path = box(box_id)
    hydrated = not os.path.exists(os.path.join(path, "unhydrated")) and not take("unhydrated")
    emit({"sandbox": {"id": box_id, "hydrated": hydrated}})


def main(argv):
    os.makedirs(STATE, exist_ok=True)
    with open(os.path.join(STATE, "calls.jsonl"), "a", encoding="utf-8") as log:
        log.write(json.dumps(argv) + "\n")
    args = [arg for arg in argv if arg not in ("--json", "--no-update")]
    if args[0] == "new":
        new(args[1:])
    elif args[0] == "exec":
        exec_(args[1:])
    elif args[0] == "scp":
        scp(args[1:])
    elif args[0] == "extend":
        box(args[1])
        emit({"ok": True})
    elif args[0] == "delete":
        if take("delete_fail"):
            fail("unavailable", 503, "boat could not reach the box")
        hold = take("hold_delete")
        if hold:
            import time
            open(os.path.join(STATE, "delete-held"), "w").close()
            time.sleep(hold)
        vanish(box(args[1]))
        emit({"operation": {"status": "pending", "targetId": args[1]}})
    elif args[0] == "snapshot":
        snapshot(args[1:])
    elif args[0] == "snapshots":
        snapshots()
    elif args[0] == "info":
        info(args[1])
    else:
        fail("unknown_command", 400, "the fake has no command " + args[0])


if __name__ == "__main__":
    main(sys.argv[1:])
