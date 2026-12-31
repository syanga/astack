#!/usr/bin/env python3
"""Deploy personal instructions, skills, and selected harness settings."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import itertools
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import threading
import uuid

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import astack_files as files
import astack_jobgate
import astack_plugins
import astack_reminders
import astack_settings
import claude_router


def destination_identity(path):
    # Resolve directory aliases, but preserve a leaf symlink that we replace itself.
    return str(path.parent.resolve() / path.name)


def git(*arguments):
    try:
        result = subprocess.run(["git", "-C", str(REPO), *arguments], capture_output=True, text=True)
    except OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def destination(spec, home, use_env):
    override = os.environ.get(spec.get("env", "")) if use_env else None
    base = Path(override).expanduser() if override else home / spec["default"]
    if not base.is_absolute():
        raise ValueError("Configuration directories must be absolute: {}".format(base))
    return base / spec["suffix"]


# Descriptions are loaded into every session; keep them short pointers, not summaries.
DESCRIPTION_LIMIT = 200
MANIFEST_VERSION = 3
# Codex spells "user-invoked" in a sidecar file; generated from the frontmatter flag when absent.
CODEX_POLICY = "policy:\n  allow_implicit_invocation: false\n"
LINK = re.compile(r"\]\(([^)\s]+)\)")
MARKETING = "marketing"
MARKETING_SKILLS = REPO / "components" / MARKETING / "skills"
ROOT_MARKERS = {"skills": "SKILL.md", "hooks": "hook.py"}
LEGACY_INSTRUCTIONS = {
    "antigravity": {"default": ".gemini/config", "suffix": "GEMINI.md"},
}


def check_links(path, text):
    for target in LINK.findall(text):
        if target.startswith(("http://", "https://", "mailto:", "#", "/")):
            continue
        if not (path.parent / target.split("#", 1)[0]).exists():
            raise ValueError("Link target is missing: {} -> {}".format(path, target))


def folder_files(folder):
    """Return each installable file in the folder as (path from the folder's parent, data, mode)."""
    result = []
    for source in sorted(folder.rglob("*")):
        if "node_modules" in source.relative_to(folder).parts:
            continue
        if source.is_symlink():
            raise ValueError("Source symlinks are unsupported: {}".format(source))
        if source.is_file():
            relative = source.relative_to(folder.parent)
            if any(part.startswith(".") or part == "__pycache__" for part in relative.parts):
                continue
            if source.suffix in (".pyc", ".pyo"):
                continue
            if source.suffix == ".md":
                check_links(source, source.read_text(encoding="utf-8"))
            result.append((relative, source.read_bytes(), stat.S_IMODE(source.stat().st_mode)))
    return result


def skill_files(root=REPO / "skills"):
    result = []
    for folder in sorted(root.iterdir()):
        if folder.name.startswith("."):
            continue
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("Expected a skill directory: {}".format(folder))
        name = folder.name
        if len(name) > 64 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
            raise ValueError("Invalid skill directory name: {}".format(name))
        entry = folder / "SKILL.md"
        if not entry.exists() and not folder_files(folder):
            continue
        content = entry.read_text(encoding="utf-8")
        frontmatter = content.split("---", 2)
        if len(frontmatter) != 3 or frontmatter[0].strip():
            raise ValueError("Missing YAML frontmatter: {}".format(entry))
        # Basic portable format check; full YAML parsing is left to each harness.
        fields = {}
        for line in frontmatter[1].splitlines():
            key, separator, value = line.partition(":")
            if separator:
                fields[key] = value.strip().strip("\"'")
        if fields.get("name") != name or not fields.get("description"):
            raise ValueError("Skill needs a matching name and description: {}".format(entry))
        if len(fields["description"]) > DESCRIPTION_LIMIT:
            raise ValueError("Skill description exceeds {} characters: {}".format(DESCRIPTION_LIMIT, entry))
        user_invoked = fields.get("disable-model-invocation") == "true"
        policy = folder / "agents/openai.yaml"
        if policy.exists():
            restricted = "allow_implicit_invocation: false" in policy.read_text(encoding="utf-8")
            if restricted != user_invoked:
                raise ValueError("agents/openai.yaml disagrees with disable-model-invocation: {}".format(policy))
        elif user_invoked:
            result.append((policy.relative_to(root), CODEX_POLICY.encode(), 0o644))
        result += folder_files(folder)
    return result


def desired_files(harness, home, use_env, skills):
    shared = (REPO / "instructions/AGENTS.md").read_text(encoding="utf-8").strip()
    overlay = (REPO / "instructions" / harness["overlay"]).read_text(encoding="utf-8").strip()
    instructions = "<!-- Generated by astack. Edit the source repository and reinstall. -->\n\n"
    instructions += shared + "\n\n" + overlay + "\n"
    skills_root = destination(harness["skills"], home, use_env)
    instructions = instructions.replace("{{SKILLS_DIR}}", str(skills_root))
    result = {str(destination(harness["instructions"], home, use_env)): (instructions.encode(), 0o644)}
    excluded = harness["skills"].get("exclude", [])
    result.update(placed_files(harness["skills"], home, use_env, [file for file in skills if file[0].parts[0] not in excluded]))
    for name in harness["hooks"]["include"]:
        result.update(placed_files(harness["hooks"], home, use_env, folder_files(REPO / "hooks" / name)))
    return result


def placed_files(spec, home, use_env, sources):
    root = destination(spec, home, use_env)
    return {str(root / relative): (data, mode) for relative, data, mode in sources}


def marketing_owner(agent):
    return "{}/{}".format(MARKETING, agent)


def target_files(target, harnesses, home, use_env, skills):
    if target == astack_jobgate.NAME:
        return astack_jobgate.desired_files(REPO / "scripts", home, use_env)
    return desired_files(harnesses[target], home, use_env, skills)


def is_root_marker(path):
    return ROOT_MARKERS.get(path.parent.parent.name) == path.name


def recorded_roots(old):
    candidates = {path.parent.parent for path in map(Path, old) if is_root_marker(path)}
    return {root for root in candidates if candidates.isdisjoint(root.parents)}


def proposed_roots(owner, harnesses, home, use_env):
    agent = owner.rpartition("/")[2]
    return [destination(harnesses[agent][kind], home, use_env) for kind in ROOT_MARKERS] if agent in harnesses else []


def containing_root(path, roots):
    return next((root for root in roots if root in path.parents), None)


def linked_folder(path, root):
    below = itertools.takewhile(lambda folder: folder != root, path.parents)
    return next((folder for folder in below if folder.is_symlink()), None)


def is_contained(path, roots, instructions):
    root = containing_root(path, roots)
    if root is None:
        return path.name == instructions
    return linked_folder(path, root) is None


def recoverable_order(filenames, desired, instructions_files):
    def rank(name):
        position = 0 if name in instructions_files else 1 if is_root_marker(Path(name)) else 2
        return position if name in desired else 3 - position
    return sorted(filenames, key=lambda name: (rank(name), name))


def destination_changed(owner, old, harnesses, home, use_env):
    component, _, agent = owner.partition("/")
    if component == MARKETING:
        return recorded_roots(old) != {destination(harnesses[agent]["skills"], home, use_env)}
    if destination_file(owner, harnesses, home, use_env) in old:
        return False
    legacy = LEGACY_INSTRUCTIONS.get(owner)
    return not (legacy and str(destination(legacy, home, use_env)) in old)


def record_new_folders(path, state):
    """Record the parents that writing the file will create, so that removal deletes only those."""
    created = {str(folder) for folder in path.parents if not folder.exists()}
    if created:
        state["folders"] = sorted(created.union(state.get("folders", [])))


def remove_bytecode(source):
    cache = source.parent / "__pycache__"
    if cache.is_symlink():
        return
    compiled_name = re.compile(re.escape(source.stem) + r"\.[^.]+(\.opt-[^.]+)?\.pyc")
    for compiled in cache.glob("*.pyc"):
        if compiled_name.fullmatch(compiled.name):
            compiled.unlink()
    with contextlib.suppress(OSError):
        cache.rmdir()


def prune_folders(path, root, state):
    """Remove each empty parent of the removed file that is in the root or that astack created."""
    created = state.get("folders", [])
    for folder in path.parents:
        if str(folder) not in created and folder != root and root not in folder.parents:
            return
        try:
            folder.rmdir()
        except FileNotFoundError:
            pass
        except OSError:
            return
        if str(folder) in created:
            created.remove(str(folder))


def destination_file(target, harnesses, home, use_env):
    if target == astack_jobgate.NAME:
        return str(astack_jobgate.bin_path(home))
    return str(destination(harnesses[target]["instructions"], home, use_env))


def settings_operations(harnesses, selected, state, home, use_env, args):
    operations = []
    for target in selected:
        old = state.get("settings", {}).get(target, {})
        specs = harnesses[target].get("settings", [])
        desired = {}
        if args.command == "install":
            paths = [str(destination(spec, home, use_env)) for spec in specs]
            if len(paths) != len(set(paths)):
                raise ValueError("{} settings destinations must be distinct".format(target))
            if set(old) - set(paths):
                raise ValueError("{} settings destination changed; uninstall this target before reinstalling".format(target))
            for spec, path in zip(specs, paths):
                source = REPO / "settings" / spec["source"]
                if source.is_symlink():
                    raise ValueError("Settings source symlinks are unsupported: {}".format(source))
                values = astack_settings.json_loads(source.read_text(encoding="utf-8"))
                if target == "claude":
                    claude_router.check_harness_settings(values)
                if list(astack_settings.leaves(values)):
                    desired[path] = (spec["format"], values)
        operations.extend(astack_settings.prepare(target, old, desired, args.force))
    return operations


def main():
    harnesses = json.loads((REPO / "harnesses.json").read_text(encoding="utf-8"))
    default_targets = list(harnesses) + [astack_jobgate.NAME]
    default_label = ", ".join(default_targets[:-1]) + ", and " + default_targets[-1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("install", "uninstall"))
    parser.add_argument("--target", action="append", choices=default_targets + ["all"],
                        help="repeat for multiple targets; default: {}, unless --component is given".format(default_label))
    parser.add_argument("--component", action="append",
                        choices=[claude_router.NAME, MARKETING] + [marketing_owner(agent) for agent in harnesses],
                        help="optional component; never selected by default or by --target all; "
                             "{0}/<agent> selects {0} for one agent without its target".format(MARKETING))
    parser.add_argument("--home", type=Path, help="alternate home; ignores configuration environment overrides")
    parser.add_argument("--dry-run", action="store_true", help="show changes without writing anything")
    parser.add_argument("--force", action="store_true", help="back up conflicting files before replacing/removing them")
    args = parser.parse_args()
    selected = args.target or ([] if args.component else default_targets)
    selected = default_targets if "all" in selected else list(dict.fromkeys(selected))
    marketing_agents = []
    if MARKETING in (args.component or []):
        marketing_agents = [target for target in selected if target in harnesses] if selected else list(harnesses)
        if not marketing_agents:
            parser.error("--component {} needs an agent target: {}".format(MARKETING, ", ".join(harnesses)))
    marketing_agents += [agent for agent in harnesses
                         if marketing_owner(agent) in (args.component or []) and agent not in marketing_agents]
    home = (args.home or Path.home()).expanduser().resolve()
    use_env = args.home is None
    state_root = destination({"default": ".local/state", "env": "XDG_STATE_HOME", "suffix": "astack"}, home, use_env)
    state_path = state_root / "manifest.json"
    # Reject a blocked state directory before changing any managed files.
    files.validate_parents(state_path)
    state_path, state, lock = claude_router.locked_state(state_root, args.dry_run)
    with lock or contextlib.nullcontext():
        deploy(args, harnesses, selected, marketing_agents, home, use_env, state_root, state_path, state, lock)
    if args.command == "install" and astack_jobgate.NAME in selected:
        astack_jobgate.offer_boat(home, args.dry_run)


def deploy(args, harnesses, selected, marketing_agents, home, use_env, state_root, state_path, state, lock):
    manifest_needs_save = not state_path.exists() or state.get("version") != MANIFEST_VERSION
    state["version"] = MANIFEST_VERSION

    skills = skill_files() if args.command == "install" else []
    plugins = astack_plugins.load(REPO / "settings/plugins.json") if args.command == "install" else astack_plugins.Source()
    agents = [target for target in selected if target in harnesses]
    settings = settings_operations(harnesses, agents, state, home, use_env, args)
    plugin_configs = {}
    for target in agents:
        if target not in astack_plugins.CLIS:
            continue
        spec = harnesses[target]["settings"][0]
        plugin_configs[target] = astack_plugins.ConfigDir(destination(spec, home, use_env).parent, spec["env"], home, use_env)
        astack_plugins.check_config(target, state, plugin_configs[target])
    component = None
    if claude_router.NAME in (args.component or []):
        component = claude_router.plan(args.command, state, claude_router.layout(home, use_env, state_root), args.force, lock)
    jobgate_lib = astack_jobgate.recorded_lib(state)
    operations = []
    conflicts = []
    desired_by_owner = {
        target: target_files(target, harnesses, home, use_env, skills) if args.command == "install" else {}
        for target in selected
    }
    marketing_skills = skill_files(MARKETING_SKILLS) if args.command == "install" and marketing_agents else []
    for agent in marketing_agents:
        desired_by_owner[marketing_owner(agent)] = placed_files(harnesses[agent]["skills"], home, use_env, marketing_skills)
    for target, desired in desired_by_owner.items():
        old = state["targets"].get(target, {})
        if args.command == "install" and old and destination_changed(target, old, harnesses, home, use_env):
            raise ValueError("{0} destination changed; uninstall {0} before reinstalling".format(target))
        roots = recorded_roots(old)
        new_roots = proposed_roots(target, harnesses, home, use_env)
        instructions = Path(destination_file(target, harnesses, home, use_env)).name if target in selected else None
        filenames = set(old) | set(desired)
        instructions_files = {name for name in filenames if Path(name).name == instructions
                              and containing_root(Path(name), new_roots if name in desired else roots) is None}
        for filename in recoverable_order(filenames, desired, instructions_files):
            path = Path(filename)
            root = containing_root(path, roots)
            if filename not in desired and target != astack_jobgate.NAME and not is_contained(path, roots, instructions):
                operations.append((target, path, "skip", None, None, False, root))
                continue
            files.validate_parents(path)
            actual = files.current_hash(path)
            expected = files.fingerprint(*desired[filename]) if filename in desired else None
            # An unmanaged file remains a conflict even when its contents match.
            conflict = actual is not None and (filename not in old or actual != old[filename])
            if conflict:
                conflicts.append(filename)
            action = "write" if filename in desired else "remove"
            if filename in desired and actual == expected and not conflict:
                action = "keep"
            new_root = containing_root(path, new_roots)
            link = linked_folder(path, new_root) if action == "write" and new_root else None
            if link:
                raise ValueError("Refusing to write through a symlinked folder: {}. "
                                 "Remove the link, or link {} itself.".format(link, new_root))
            operations.append((target, path, action, desired.get(filename), expected, conflict, root))

    # Keep ownership unambiguous when custom roots or new adapters share paths.
    owners = {}
    for target, records in state["targets"].items():
        for filename in records:
            owners.setdefault(destination_identity(Path(filename)), set()).add(target)
    for target, path, action, payload, expected, conflict, root in operations:
        if payload is not None:
            owners.setdefault(destination_identity(path), set()).add(target)
    if component:
        for path in component.paths():
            owners.setdefault(destination_identity(path), set()).add(claude_router.NAME)
    for filename, targets in owners.items():
        if len(targets) > 1:
            raise ValueError("Targets must use distinct destinations: {} ({})".format(
                filename, ", ".join(sorted(targets))))
    keys = {}
    for target, records in state.get("settings", {}).items():
        for filename, record in records.items():
            keys.setdefault(destination_identity(Path(filename)), {})[target] = set(record["keys"])
    for change in settings + (component.settings if component else []):
        keys.setdefault(destination_identity(change.path), {})[change.target] = change.owned_keys
    for filename, by_target in keys.items():
        harness_targets = {t for t in by_target if t != claude_router.NAME}
        if filename in owners or len(harness_targets) > 1:
            raise ValueError("Targets must use distinct destinations: {} ({})".format(
                filename, ", ".join(sorted(owners.get(filename, set()) | {t + " settings" for t in by_target}))))
        claimed = {}
        for target, names in by_target.items():
            for name in names:
                claimed.setdefault(name, set()).add(target)
        for name, targets in sorted(claimed.items()):
            if len(targets) > 1:
                raise ValueError("Targets must own distinct settings keys: {} [{}] ({})".format(
                    filename, ".".join(json.loads(name)), ", ".join(sorted(targets))))
    changed_files = [destination_identity(change.path) for change in settings + (component.settings if component else [])]
    if len(changed_files) != len(set(changed_files)):
        raise ValueError("Harness and component settings share a file; run the component separately")

    for change in settings:
        conflicts.extend("{} [{}]".format(change.path, key) for key in change.conflicts)
    if component:
        conflicts.extend(component.conflicts)
    if conflicts and not args.force:
        raise ValueError("Existing or locally modified files:\n  " + "\n  ".join(conflicts) +
                         "\nReconcile them, or use --force to back them up first.")

    backup_root = state_root / "backups" / uuid.uuid4().hex
    # Check all shared settings files again before starting any mutation.
    for change in settings + (component.settings if component else []):
        change.check_unchanged("preview")
    for target, path, action, payload, expected, conflict, root in operations:
        if conflict:
            backup = backup_root / str(path).lstrip("/")
            print("BACKUP {} -> {}".format(path, backup))
            if not args.dry_run:
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(backup))
        print("{} {}{}".format(action.upper(), path, " (not in the folder astack installed into)" if action == "skip" else ""))
        if args.dry_run:
            continue
        if action == "write":
            record_new_folders(path, state)
            files.atomic_write(path, *payload)
        elif action == "remove":
            if path.exists() or path.is_symlink():
                path.unlink()
            if target != astack_jobgate.NAME:
                if path.suffix == ".py":
                    remove_bytecode(path)
                prune_folders(path, root, state)
        records = state["targets"].get(target)
        key = str(path)
        record_changed = False
        if expected is None:
            if records is not None and key in records:
                del records[key]
                record_changed = True
        else:
            if records is None:
                records = state["targets"][target] = {}
                record_changed = True
            if records.get(key) != expected:
                records[key] = expected
                record_changed = True
        if records is not None and not records:
            state["targets"].pop(target, None)
            state.get("commits", {}).pop(target, None)
            record_changed = True
        if action != "keep" or conflict or record_changed or manifest_needs_save:
            # Record each completed operation. This is not a transaction across files:
            # interruption between a payload change and this write needs reconciliation.
            files.save_manifest(state_path, state)
            manifest_needs_save = False

    if astack_jobgate.NAME in selected:
        astack_jobgate.update_shell_and_library(args.command, state, home, use_env, jobgate_lib, args.dry_run,
                                                lambda: files.save_manifest(state_path, state))
    codex_hooks_change = next(
        (change for change in settings if change.target == "codex" and change.path.name == "hooks.json"),
        None,
    )
    codex_hooks_changed = bool(
        codex_hooks_change and codex_hooks_change.rendered is not None and codex_hooks_change.owned_keys
        and codex_hooks_change.rendered.encode() != (
            codex_hooks_change.path.read_bytes() if codex_hooks_change.path.exists() else b""
        )
    )
    codex_hooks_preview = None
    if args.command == "install" and args.dry_run and codex_hooks_change is not None:
        planned_keys = dict(codex_hooks_change._record["keys"]) if codex_hooks_change._record else {}
        codex_hooks_preview = (codex_hooks_change.path, codex_hooks_change.rendered, planned_keys)
    for change in settings:
        change.apply(state, state_path, backup_root, dry_run=args.dry_run)
        if not args.dry_run and not change.path.exists():
            prune_folders(change.path, None, state)
            files.save_manifest(state_path, state)
    plugin_targets = [target for target in agents if target in plugin_configs]
    if args.dry_run or len(plugin_targets) <= 1:
        for target in plugin_targets:
            astack_plugins.sync(target, plugins, state, state_path, plugin_configs[target], args.dry_run)
    else:
        state_lock = threading.Lock()
        with ThreadPoolExecutor(max_workers=len(plugin_targets)) as pool:
            futures = [
                pool.submit(
                    astack_plugins.sync, target, plugins, state, state_path,
                    plugin_configs[target], args.dry_run, state_lock,
                )
                for target in plugin_targets
            ]
        for future in futures:
            future.result()
    if component:
        claude_router.apply(component, state, state_path, backup_root, dry_run=args.dry_run)
    if args.command == "install" and not args.dry_run and desired_by_owner:
        commit = git("rev-parse", "HEAD")
        remote = git("remote", "get-url", "origin")
        had_commits = "commits" in state
        old_commits = dict(state["commits"]) if had_commits else None
        had_remote = "remote" in state
        old_remote = state.get("remote")
        commits = state.setdefault("commits", {})
        for target in desired_by_owner:
            commits.pop(target, None)
            if commit:
                commits[target] = commit
        state["remote"] = remote
        if (manifest_needs_save or not state_path.exists()
                or not had_commits or commits != old_commits
                or not had_remote or remote != old_remote):
            files.save_manifest(state_path, state)
            manifest_needs_save = False
    print("{} complete for {}.".format("Preview" if args.dry_run else args.command.capitalize(),
                                       ", ".join(selected + (args.component or []))))
    if args.command == "install":
        for line in astack_reminders.pending(
            state,
            codex_hooks_changed=codex_hooks_changed,
            codex_hooks_preview=codex_hooks_preview,
        ):
            print(line)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        print("astack: {}".format(error), file=sys.stderr)
        sys.exit(1)
