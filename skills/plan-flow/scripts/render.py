#!/usr/bin/env python3
import argparse
from graphlib import CycleError, TopologicalSorter
import json
from pathlib import Path
import re


def waves(graph):
    sorter = TopologicalSorter(graph)
    sorter.prepare()
    result = []
    while sorter.is_active():
        ready = sorter.get_ready()
        result.append(ready)
        sorter.done(*ready)
    return result


def snapshot(data):
    nodes = {}
    for item in data["nodes"]:
        key = item["id"]
        if not isinstance(key, str) or not key or key in nodes:
            raise ValueError(f"Missing or duplicate ID {key!r}")
        for field in ("title", "state"):
            if not isinstance(item[field], str) or not item[field].strip():
                raise ValueError(f"Expected a {field} for {key}")
        if not isinstance(item.get("gate", False), bool):
            raise ValueError(f"Expected a boolean gate flag for {key}")
        if not isinstance(item["needs"], list) or not all(isinstance(x, str) for x in item["needs"]):
            raise ValueError(f"Expected a list of prerequisites for {key}")
        if item.get("thread") and not re.fullmatch(r"t3-thread://v2/[\w.-]+/(?:[\w.:-]|%[0-9A-Fa-f]{2})+", item["thread"]):
            raise ValueError(f"Expected a T3 thread link for {key}")
        nodes[key] = item
    if not nodes:
        raise ValueError("No plan nodes")
    graph = {key: list(dict.fromkeys(node["needs"])) for key, node in nodes.items()}
    for key, deps in graph.items():
        missing = set(deps).difference(nodes)
        if missing:
            raise ValueError(f"{key} needs unknown IDs {sorted(missing)}")
    levels = waves(graph)
    groups = {key: node.get("group") or "Other" for key, node in nodes.items()}
    summary = {name: {} for name in groups.values()}
    for key, deps in graph.items():
        for dep in deps:
            if groups[key] != groups[dep]:
                summary[groups[key]][groups[dep]] = None
    overview = []
    if len(summary) > 1:
        try:
            overview = waves(summary)
        except CycleError:
            order = dict.fromkeys(groups[key] for level in levels for key in level)
            overview = [[name] for name in order]
    return dict(title=data["title"], as_of=data["as_of"], nodes=list(nodes.values()), levels=levels,
                overview=overview, edges={name: list(needs) for name, needs in summary.items()})


def main():
    parser = argparse.ArgumentParser(description="Render a plan-flow snapshot as standalone HTML.")
    parser.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    try:
        plan = snapshot(json.loads(args.snapshot.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    template = Path(__file__).with_name("flow.html").read_text(encoding="utf-8")
    print(template.replace("SNAPSHOT_JSON", json.dumps(plan).replace("<", r"\u003c")))


if __name__ == "__main__":
    main()
