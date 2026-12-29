from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Callable

import astack_files as files

_OUTPUT_LOCK = threading.Lock()


def emit(line):
    with _OUTPUT_LOCK:
        print(line)


@dataclass(frozen=True)
class Source:
    marketplaces: dict[str, str] = field(default_factory=dict)
    plugins: tuple[str, ...] = ()


@dataclass(frozen=True)
class ConfigDir:
    path: Path
    variable: str
    home: Path
    use_env: bool

    def environment(self):
        env = dict(os.environ)
        if not self.use_env:
            env["HOME"] = str(self.home)
            env.pop(self.variable, None)
        return env


@dataclass(frozen=True)
class PluginCli:
    command: str
    list_marketplaces: tuple[str, ...]
    list_plugins: tuple[str, ...]
    add_marketplace: tuple[str, ...]
    refresh_marketplace: tuple[str, ...]
    install: tuple[str, ...]
    update: tuple[str, ...] | None
    remove_plugin: tuple[str, ...]
    remove_marketplace: tuple[str, ...]
    marketplace_names: Callable[[object], set[str]]
    plugin_ids: Callable[[object], set[str]]
    used_plugin_ids: Callable[[object], set[str]]
    list_marketplace_plugins: Callable[[str], tuple[str, ...]] | None = None


def codex_plugin_ids(data):
    return {item["pluginId"] for item in data["installed"] if item.get("installed")}


CLIS = {
    "claude": PluginCli(
        command="claude",
        list_marketplaces=("plugin", "marketplace", "list", "--json"),
        list_plugins=("plugin", "list", "--json"),
        add_marketplace=("plugin", "marketplace", "add"),
        refresh_marketplace=("plugin", "marketplace", "update"),
        install=("plugin", "install"),
        update=("plugin", "update"),
        remove_plugin=("plugin", "uninstall"),
        remove_marketplace=("plugin", "marketplace", "remove"),
        marketplace_names=lambda data: {item["name"] for item in data},
        plugin_ids=lambda data: {item["id"] for item in data if item.get("scope") == "user"},
        used_plugin_ids=lambda data: {item["id"] for item in data},
    ),
    "codex": PluginCli(
        command="codex",
        list_marketplaces=("plugin", "marketplace", "list", "--json"),
        list_plugins=("plugin", "list", "--json"),
        add_marketplace=("plugin", "marketplace", "add"),
        refresh_marketplace=("plugin", "marketplace", "upgrade"),
        install=("plugin", "add"),
        update=None,
        remove_plugin=("plugin", "remove"),
        remove_marketplace=("plugin", "marketplace", "remove"),
        marketplace_names=lambda data: {item["name"] for item in data["marketplaces"]},
        plugin_ids=codex_plugin_ids,
        used_plugin_ids=codex_plugin_ids,
        list_marketplace_plugins=lambda name: ("plugin", "list", "--marketplace", name, "--json"),
    ),
}


def marketplace(plugin):
    return plugin.partition("@")[2]


def load(path):
    if not path.exists():
        return Source()
    data = json.loads(path.read_text(encoding="utf-8"))
    marketplaces = data.get("marketplaces", {}) if isinstance(data, dict) else None
    plugins = data.get("plugins", []) if isinstance(data, dict) else None
    if not isinstance(marketplaces, dict) or not isinstance(plugins, list) or \
            not all(isinstance(name, str) and isinstance(source, str) for name, source in marketplaces.items()):
        raise ValueError("Plugin source needs a marketplaces object and a plugins list: {}".format(path))
    for plugin in plugins:
        if not isinstance(plugin, str) or not plugin.partition("@")[0] or marketplace(plugin) not in marketplaces:
            raise ValueError("Plugin must be name@marketplace with a listed marketplace: {!r}".format(plugin))
    return Source(marketplaces, tuple(dict.fromkeys(plugins)))


def check_config(target, state, config):
    recorded = state.get("plugins", {}).get(target, {}).get("config")
    if recorded and recorded != str(config.path):
        raise ValueError("{} plugins were installed in {}; set {} back to that directory to change them".format(
            target, recorded, config.variable))


def sync(target, source, state, state_path, config, dry_run, state_lock=None):
    cli = CLIS[target]
    lock = state_lock if state_lock is not None else contextlib.nullcontext()
    with lock:
        owned = state.get("plugins", {}).get(target, {})
        owned_marketplaces = set(owned.get("marketplaces", []))
        owned_plugins = set(owned.get("plugins", []))
    if not (source.plugins or owned_marketplaces or owned_plugins):
        return
    needed = list(dict.fromkeys(marketplace(plugin) for plugin in source.plugins))
    executable = shutil.which(cli.command)
    if executable is None:
        emit("SKIP {} plugins: {} not found".format(target, cli.command))
        return
    if dry_run:
        for name in needed:
            emit("MARKETPLACE {} ({})".format(name, target))
        for plugin in source.plugins:
            emit("PLUGIN {} ({})".format(plugin, target))
        for plugin in sorted(owned_plugins - set(source.plugins)):
            emit("REMOVE PLUGIN {} ({})".format(plugin, target))
        for name in sorted(owned_marketplaces - set(needed)):
            emit("REMOVE MARKETPLACE {} ({}) if no other plugin uses it".format(name, target))
        return

    env = config.environment()

    def run(prefix, *arguments):
        argv = [*prefix, *arguments]
        result = subprocess.run([executable, *argv], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, env=env)
        if result.returncode:
            tail = "\n".join((result.stderr.strip() or result.stdout.strip()).splitlines()[-5:])
            raise ValueError("{} {} failed with exit {}: {}".format(
                cli.command, " ".join(argv), result.returncode, tail))
        return result.stdout

    def query(prefix, parse):
        output = run(prefix)
        try:
            return parse(json.loads(output))
        except (ValueError, KeyError, TypeError):
            raise ValueError("Unexpected output from {} {}".format(cli.command, " ".join(prefix))) from None

    def query_plugins(parse, marketplaces):
        if cli.list_marketplace_plugins is None:
            return query(cli.list_plugins, parse)
        result = set()
        for name in marketplaces:
            result |= query(cli.list_marketplace_plugins(name), parse)
        return result

    def record():
        with lock:
            entries = state.setdefault("plugins", {})
            entries[target] = {"config": str(config.path), "marketplaces": sorted(owned_marketplaces),
                               "plugins": sorted(owned_plugins)}
            if not owned_marketplaces and not owned_plugins:
                entries.pop(target)
            if not entries:
                state.pop("plugins")
            files.save_manifest(state_path, state)

    if cli.list_marketplace_plugins is None:
        with ThreadPoolExecutor(max_workers=2) as pool:
            known_future = pool.submit(query, cli.list_marketplaces, cli.marketplace_names)
            installed_future = pool.submit(query, cli.list_plugins, cli.plugin_ids)
            known = known_future.result()
            installed = installed_future.result()
    else:
        known = query(cli.list_marketplaces, cli.marketplace_names)
        relevant = [
            name for name in dict.fromkeys([*needed, *sorted(marketplace(plugin) for plugin in owned_plugins)])
            if name in known
        ]
        installed = query_plugins(cli.plugin_ids, relevant)

    for name in needed:
        if name not in known:
            emit("ADD MARKETPLACE {} ({})".format(name, target))
            run(cli.add_marketplace, source.marketplaces[name])
            owned_marketplaces.add(name)
            record()
        emit("REFRESH MARKETPLACE {} ({})".format(name, target))
        run(cli.refresh_marketplace, name)
    for plugin in source.plugins:
        if plugin not in installed:
            emit("INSTALL PLUGIN {} ({})".format(plugin, target))
            run(cli.install, plugin)
            owned_plugins.add(plugin)
            record()
        elif cli.update:
            emit("UPDATE PLUGIN {} ({})".format(plugin, target))
            run(cli.update, plugin)
    installed |= set(source.plugins)
    for plugin in sorted(owned_plugins - set(source.plugins)):
        if plugin in installed:
            emit("REMOVE PLUGIN {} ({})".format(plugin, target))
            run(cli.remove_plugin, plugin)
            installed.discard(plugin)
        owned_plugins.discard(plugin)
        record()
    unneeded = sorted(owned_marketplaces - set(needed))
    used = query_plugins(cli.used_plugin_ids, [name for name in unneeded if name in known]) if unneeded else set()
    in_use = {marketplace(plugin) for plugin in used}
    for name in unneeded:
        if name in in_use:
            emit("KEEP MARKETPLACE {} ({}): other plugins use it".format(name, target))
        elif name in known:
            emit("REMOVE MARKETPLACE {} ({})".format(name, target))
            run(cli.remove_marketplace, name)
        owned_marketplaces.discard(name)
        record()
