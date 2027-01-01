"""Publish a workflow with the reviewed evidence behind it, and export one published revision as files."""

from contextlib import closing, contextmanager
from datetime import date
import errno
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

from . import Refusal, intake, links, root, search, store

FORMAT = 1
ANSWERED = {True: "", False: " No rival or objection in this argument cites this finding.",
            None: " It is not known whether the author answers this, because an answer can cite findings only."}
BASES = ("supported practice", "adaptation", "hypothesis", "open choice")
SUPPORTS, REJECTS = "supports", "does not support"
TABLES = ("library", "revisions", "sources", "locators", "source_revisions", "extents", "packets", "passages",
          "findings", "coverage", "assignments", "held_packets", "assignment_steps", "questions", "claims", "studies",
          "links", "exclusions", "goals", "reports", "report_inputs", "arguments", "report_points", "point_evidence",
          "reviews", "steps", "step_needs")
OWNERS = {"library": None, "extents": ("source_revision_id", "source_revisions"),
          "findings": ("packet_id", "packets"), "coverage": ("packet_id", "packets")}
GENERATED = """SELECT DISTINCT source_id FROM source_revisions WHERE source_id IN ({}) AND (role = 'synthesis'
    OR content_sha256 IN (SELECT content_sha256 FROM source_revisions WHERE role = 'synthesis'))"""
FIRST_TEXTS = """SELECT source_id, text FROM source_revisions JOIN passages USING (source_revision_id)
    WHERE source_id IN ({}) AND first <= 1 AND text IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM findings WHERE finding_id = passage_id)"""
READ_IN = """SELECT finding_id, packet_id, kind, assignment, source_revision_id FROM findings
    JOIN packets USING (packet_id) WHERE finding_id IN ({})"""


def stale(message, **details):
    return Refusal(5, message, status="stale", **details)


def listed(shape, name, least=0):
    """Read a list that must be there, so that an empty one is a statement and not an omission."""
    if not isinstance(shape.left.get(name), list) or len(shape.left[name]) < least:
        shape.refuse(name, "must be a list" + " with at least one entry" * bool(least))
    return shape.many(name)


def texts(shape, name, least=0):
    values = shape.take(name, list, bool(least)) or []
    if len(values) < least or any(not isinstance(value, str) or not value.strip() for value in values):
        shape.refuse(name, "must be a list of texts" + " with at least one entry" * bool(least))
    return list(dict.fromkeys(values))


def slug(shape, name):
    value = shape.text(name, True)
    if not links.NAME.fullmatch(value) or links.RECORD_ID.fullmatch(value):
        shape.refuse(name, "takes 1 to 64 lower-case letters, digits, and hyphens, and cannot look like an ID")
    return value


def distinct(shape, items):
    names = [item["name"] for item in items]
    for name in names:
        if names.count(name) > 1:
            raise Refusal(4, "{}: the name {!r} is used twice".format(shape.where, name))
    return items


def read_point(shape):
    return intake.closed(shape, {"text": shape.text("text", True), "evidence": texts(shape, "evidence")})


def read_review(shape):
    review = {"reviewer": shape.text("reviewer", True), "revision": shape.number("revision", True),
              "verdict": shape.text("verdict", True), "reason": shape.text("reason", True)}
    if review["verdict"] not in (SUPPORTS, REJECTS):
        shape.refuse("verdict", "must be {!r} or {!r}".format(SUPPORTS, REJECTS))
    return intake.closed(shape, review)


def read_argument(shape):
    return intake.closed(shape, {
        "name": slug(shape, "name"), "conclusion": shape.text("conclusion", True),
        "reasoning": shape.text("reasoning", True),
        "premises": [intake.closed(item, {
            "claim": item.text("claim", True), "evidence": texts(item, "evidence", 1),
            "reviews": [read_review(review) for review in listed(item, "reviews", 1)]})
            for item in listed(shape, "premises", 1)],
        "rival": read_point(intake.Shape(shape.take("rival", dict, True), shape.where + " rival")),
        "objections": [read_point(item) for item in listed(shape, "objections")],
        "reversal": texts(shape, "reversal", 1)})


def read_input(shape):
    item = {"name": " ".join(shape.text("name", True).split()), "text": shape.text("text", True),
            "provided": shape.text("provided"), "missing": shape.text("missing")}
    if (item["provided"] is None) == (item["missing"] is None):
        raise Refusal(4, "{}: give 'provided', which says where the input is, or 'missing', which says why it is "
                         "not here".format(shape.where))
    return intake.closed(shape, item)


def read_step(shape):
    step = {"name": slug(shape, "name"), "action": shape.text("action", True), "basis": shape.text("basis", True),
            "arguments": texts(shape, "arguments"),
            "inputs": list(dict.fromkeys(" ".join(name.split()) for name in texts(shape, "inputs"))),
            "after": texts(shape, "after"), "check": shape.text("check", True),
            "fallback": shape.text("fallback", True), "experiment": shape.text("experiment")}
    if step["basis"] not in BASES:
        shape.refuse("basis", "must be one of: " + ", ".join(BASES))
    if step["basis"] in BASES[:2] and not step["arguments"]:
        shape.refuse("arguments", "must name what makes this step {}. Without an argument, it is a hypothesis or an "
                                  "open choice".format(step["basis"]))
    if step["basis"] == "open choice" and step["experiment"] is None:
        shape.refuse("experiment", "must give the cheapest test that would settle this open choice")
    return intake.closed(shape, step)


def read_proposal(path):
    shape = intake.Shape(intake.load_json(path), path.name)
    goal = intake.Shape(shape.take("goal", dict, True), path.name + " goal")
    proposal = {
        "report": slug(shape, "report"), "title": shape.text("title", True), "author": shape.text("author", True),
        "cutoff": shape.text("cutoff", True), "searched": shape.text("searched", True),
        "goal": intake.closed(goal, {
            "name": slug(goal, "name"), "version": goal.number("version", True),
            "objective": goal.text("objective", True), "constraints": texts(goal, "constraints")}),
        "inputs": distinct(shape, [read_input(item) for item in listed(shape, "inputs")]),
        "arguments": distinct(shape, [read_argument(item) for item in listed(shape, "arguments", 1)]),
        "experience": [read_point(item) for item in listed(shape, "experience")],
        "steps": distinct(shape, [read_step(item) for item in listed(shape, "steps", 1)])}
    shape.done()
    try:
        valid = date.fromisoformat(proposal["cutoff"]).isoformat() == proposal["cutoff"]
    except ValueError:
        valid = False
    if not valid:
        raise Refusal(4, "{}: 'cutoff' is the last day of the search, such as 2026-01-31".format(path.name))
    check_needs(path.name, proposal)
    return proposal


def check_needs(where, proposal):
    known = {part: {item["name"] for item in proposal[part]} for part in ("arguments", "inputs")}
    known["after"] = set()
    for step in proposal["steps"]:
        for part, names in known.items():
            for name in step[part]:
                if name not in names:
                    raise Refusal(4, "{}: step {!r} names {!r} in {!r}, and {}".format(
                        where, step["name"], name, part, "no earlier step has that name" if part == "after" else
                        "the file does not describe it"))
        known["after"].add(step["name"])
    needed = {name for step in proposal["steps"] for name in step["inputs"]}
    for item in proposal["inputs"]:
        if item["missing"] and item["name"] not in needed:
            raise Refusal(4, "{}: the input {!r} is missing, and no step needs it. Name it in the 'inputs' of each "
                             "step that it blocks".format(where, item["name"]))


def origins(connection, finding):
    """Return every source that the content of a finding comes from."""
    reached, frontier = set(), {finding}
    while frontier:
        reached |= frontier
        found = {row["to_id"] for row in links.links_at(connection, "from_id", frontier, ("reports", "derives"))}
        found.update(links.sources_of(connection, links.of_type(frontier, "fnd")).values())
        frontier = found - reached
    return links.of_type(reached, "src")


def generated_sources(connection, sources):
    """Return the sources that hold an answer or an export. An older version of the skill saved an export as an
    ordinary source, so the first text of each source counts too."""
    return {row["source_id"] for row in links.select(connection, GENERATED, sources)} | {
        row["source_id"] for row in links.select(connection, FIRST_TEXTS, sources) if intake.is_export(row["text"])}


def relied_findings(connection, finding):
    """Map a finding, and each finding that it reports or derives from, to the ones that it names itself. Sources are
    left out, because a finding does not rely on everything that was read in its source."""
    edges, frontier = {}, {finding}
    while frontier:
        found = {record: set() for record in frontier}
        for row in links.links_at(connection, "from_id", frontier, ("reports", "derives")):
            if row["to_id"].startswith("fnd"):
                found[row["from_id"]].add(row["to_id"])
        edges.update(found)
        frontier = set().union(*found.values()) - edges.keys()
    return edges


def check_finding(connection, library, reference, where, past):
    """Return the row of a finding that can be evidence now: from primary sources, with nothing stale behind it."""
    finding = links.resolve(connection, library, reference, ("fnd",), where)
    generated = generated_sources(connection, origins(connection, finding))
    if generated:
        raise Refusal(4, "{}: {} comes from {}, an answer or export written from a library. That is never evidence. "
                         "Cite the original passage behind it".format(where, finding, ", ".join(sorted(generated))))
    edges = relied_findings(connection, finding)
    chain = {row["finding_id"]: row for row in links.select(connection, READ_IN, edges)}
    newer = links.replacements(connection, chain)
    for record in [finding, *sorted(chain.keys() - {finding})]:
        corrections = [] if record == finding else [
            chain[other] for other in chain if other != record and record in links.reach(edges, other)]
        reason = why_stale(connection, library, chain[record], newer.get(record, ()), corrections, past)
        if reason:
            raise stale("{}: {}{}".format(where, "" if record == finding else "{} relies on {}, and ".format(
                finding, record), reason), records=[record])
    return chain[finding]


def why_stale(connection, library, row, newer, corrections, past):
    """Say what replaced a finding, unless a finding that corrects it is what the evidence rests on."""
    if row["packet_id"] in past and not any(
            (other["assignment"], other["source_revision_id"]) == (row["assignment"], row["source_revision_id"])
            and other["packet_id"] not in past for other in corrections):
        return "a later reading replaced {}".format(row["finding_id"])
    later = search.describe_source(connection, library, row["source_revision_id"])["later_revision"]
    if later and later not in [other["source_revision_id"] for other in corrections]:
        return "{} was read in {}, and the source now has {}. Read the later revision and cite it".format(
            row["finding_id"], row["source_revision_id"], later)
    fixed = {other["finding_id"] for other in corrections}
    left = [record for record in newer if record not in fixed | set(links.sources_of(connection, fixed).values())]
    return "{} is superseded by {}".format(row["finding_id"], ", ".join(left)) if left else None


def same_person(one, other):
    return " ".join(one.split()).casefold() == " ".join(other.split()).casefold()


def check_premise(change, premise, where, author, past):
    """Replace the references of a premise with IDs, once each review holds for the evidence as it is now."""
    connection, library = change.connection, change.library
    claim = links.resolve(connection, library, premise["claim"], ("clm",), where)
    newer = links.replacements(connection, [claim])
    if newer:
        raise stale("{}: {} is superseded by {}".format(where, claim, ", ".join(newer[claim])), records=[claim])
    findings = [check_finding(connection, library, reference, where, past) for reference in premise["evidence"]]
    if all(row["kind"] == "inference" for row in findings):
        raise Refusal(4, "{}: every finding cited is an inference by a reader. Cite a quotation or a reported result "
                         "too".format(where))
    support = {}
    for row in links.links_at(connection, "to_id", [claim], ("supports",)):
        support.setdefault(row["from_id"], []).append(row)
    for review in premise["reviews"]:
        if same_person(review["reviewer"], author):
            raise Refusal(4, "{}: {} wrote the report, so another reader must review it".format(where, author))
        if review["verdict"] == REJECTS:
            raise Refusal(4, "{}: {} found that the evidence does not support the claim: {}".format(
                where, review["reviewer"], review["reason"]))
        if review["revision"] > change.start:
            raise Refusal(4, "{}: the review names revision {}, and the library is at {}".format(
                where, review["revision"], change.start))
        for row in findings:
            finding = row["finding_id"]
            if finding not in support:
                raise Refusal(4, "{}: no link says that {} supports {}. Save one with the link command, and have it "
                                 "reviewed".format(where, finding, claim))
            others = [link for link in support[finding] if not same_person(link["author"], review["reviewer"])]
            if not others:
                raise Refusal(4, "{}: {} wrote the link from {}, so another reader must review it".format(
                    where, review["reviewer"], finding))
            if all(link["revision"] > review["revision"] for link in others):
                raise stale("{}: the link from {} is newer than the review at revision {}".format(
                    where, finding, review["revision"]), records=[finding])
    return {**premise, "claim": claim, "evidence": list(dict.fromkeys(row["finding_id"] for row in findings))}


@contextmanager
def as_seen_at(connection, revision):
    """Let this connection count the links of an earlier revision. Temporary views hide what was saved later, so the
    write transaction goes on and the library file stays as it is."""
    hidden = ("links", "packets", "assignment_steps")

    def count_again():
        connection.execute("DROP VIEW temp.current_links")
        connection.execute("DROP TABLE temp.replaced_findings")
        links.set_replaced_apart(connection)
    for table in hidden:
        connection.execute("CREATE TEMP VIEW {0} AS SELECT rowid, * FROM main.{0} WHERE revision <= {1:d}".format(
            table, revision))
    try:
        count_again()
        yield
    finally:
        for table in hidden:
            connection.execute("DROP VIEW temp.{}".format(table))
        count_again()


def check_reviews(connection, arguments):
    """Refuse a review when opposition counts against its claim now and did not at the revision that was reviewed. An
    old challenge can come to count through a later link, so the age of the challenge does not matter."""
    premises = [(argument["name"], premise) for argument in arguments for premise in argument["premises"]]

    def opposing():
        return {claim: {row["link_id"]: row["from_id"] for row in links.opposition_to(connection, [claim])}
                for claim in {premise["claim"] for _, premise in premises}}
    now = opposing()
    for revision in sorted({review["revision"] for _, premise in premises for review in premise["reviews"]}):
        with as_seen_at(connection, revision):
            then = opposing()
        for name, premise in premises:
            claim = premise["claim"]
            unseen = list(dict.fromkeys(record for link, record in now[claim].items() if link not in then[claim]))
            if unseen and any(review["revision"] == revision for review in premise["reviews"]):
                raise stale("{}: at revision {}, this did not count against {}: {}. Review it again".format(
                    name, revision, claim, ", ".join(unseen)), records=unseen)


def check_goal(connection, goal):
    """Return the ID of a goal version that is saved already, or None for the next version."""
    rows = connection.execute("SELECT * FROM goals WHERE name = ? ORDER BY version", (goal["name"],)).fetchall()
    latest = len(rows)
    if goal["version"] == latest + 1:
        return None
    if not 1 <= goal["version"] <= latest:
        raise Refusal(4, "goal {!r} has {} saved versions, so the next one is {}".format(
            goal["name"], latest, latest + 1))
    if goal["version"] < latest:
        raise stale("goal {!r} is now at version {}, not {}".format(goal["name"], latest, goal["version"]),
                    goal_version=latest)
    row = rows[-1]
    if (row["objective"], json.loads(row["constraints"])) != (goal["objective"], goal["constraints"]):
        raise Refusal(5, "version {} of goal {!r} is saved with other content. A changed goal takes version {}".format(
            latest, goal["name"], latest + 1), goal_version=latest)
    return row["goal_id"]


def run_publish(arguments):
    proposal = read_proposal(arguments.file)
    digest = intake.fingerprint([proposal, arguments.expect_revision])
    library = root.find(arguments.library)
    with store.writing(library, arguments.expect_revision) as change:
        connection = change.connection
        links.set_replaced_apart(connection)
        known = connection.execute("SELECT * FROM reports WHERE proposal_sha256 = ?", (digest,)).fetchone()
        if known:
            reasons = moved_on(connection, known)
            if reasons:
                raise stale("this report is saved at revision {}, and {}".format(known["revision"], reasons[0]),
                            reasons=reasons, report_id=known["report_id"], published_revision=known["revision"],
                            **library.describe(change.revision))
            report_id = known["report_id"]
        else:
            if arguments.expect_revision != change.start:
                raise stale("the library is at revision {}, not {}. Read what changed, have the affected premises "
                            "reviewed again, then retry".format(change.start, arguments.expect_revision),
                            **library.describe(change.start))
            report_id = save(change, check(change, proposal), digest)
        report = load(connection, report_id)
        return {**library.describe(change.revision), "saved": "unchanged" if known else "added", **summary(report),
                "opposition": [entry for argument in report["arguments"] for entry in dissent(connection, argument)]}


def check(change, proposal):
    connection, library, past = change.connection, change.library, search.replaced(change.connection)

    def cited(point, where):
        return {**point, "evidence": list(dict.fromkeys(
            check_finding(connection, library, reference, where, past)["finding_id"]
            for reference in point["evidence"]))}
    goal_id = check_goal(connection, proposal["goal"])
    arguments = [{
        **argument, "rival": cited(argument["rival"], argument["name"] + " rival"),
        "objections": [cited(point, argument["name"] + " objections") for point in argument["objections"]],
        "premises": [check_premise(change, premise, "{} premises[{}]".format(argument["name"], number),
                                   proposal["author"], past) for number, premise in enumerate(argument["premises"])]}
        for argument in proposal["arguments"]]
    check_reviews(connection, arguments)
    return {**proposal, "goal": {**proposal["goal"], "goal_id": goal_id}, "arguments": arguments,
            "experience": [cited(point, "experience") for point in proposal["experience"]]}


def save(change, proposal, digest):
    change.begin("publish")

    def add(table, prefix, column, **values):
        record = store.new_id(prefix)
        change.insert(table, **{column: record}, **values, revision=change.revision)
        return record

    def add_point(role, evidence=(), argument_id=None, claim_id=None, text=None, reviews=()):
        point_id = add("report_points", "pnt", "point_id", report_id=report_id, argument_id=argument_id, role=role,
                       claim_id=claim_id, text=text)
        for finding in evidence:
            add("point_evidence", "evd", "evidence_id", point_id=point_id, finding_id=finding)
        for review in reviews:
            add("reviews", "rvw", "review_id", point_id=point_id, reviewer=review["reviewer"],
                reviewed_revision=review["revision"], reason=review["reason"])

    goal, author = proposal["goal"], proposal["author"]
    goal_id = goal["goal_id"] or add(
        "goals", "gol", "goal_id", name=goal["name"], version=goal["version"], objective=goal["objective"],
        constraints=json.dumps(goal["constraints"], ensure_ascii=False), author=author)
    earlier = change.connection.execute("SELECT count(*) FROM reports WHERE name = ?", (proposal["report"],))
    report_id = add("reports", "rpt", "report_id", name=proposal["report"], version=earlier.fetchone()[0] + 1,
                    title=proposal["title"], goal_id=goal_id, cutoff=proposal["cutoff"], searched=proposal["searched"],
                    author=author, proposal_sha256=digest)
    ids = {"inputs": {item["name"]: add("report_inputs", "inp", "input_id", report_id=report_id, **item)
                      for item in proposal["inputs"]}, "arguments": {}, "after": {}}
    for argument in proposal["arguments"]:
        argument_id = ids["arguments"][argument["name"]] = add(
            "arguments", "arg", "argument_id", report_id=report_id,
            **{name: argument[name] for name in ("name", "conclusion", "reasoning")})
        for premise in argument["premises"]:
            add_point("premise", premise["evidence"], argument_id, claim_id=premise["claim"],
                      reviews=premise["reviews"])
        for role, points in (("rival", [argument["rival"]]), ("objection", argument["objections"]),
                             ("reversal", [{"text": text} for text in argument["reversal"]])):
            for point in points:
                add_point(role, argument_id=argument_id, **point)
    for point in proposal["experience"]:
        add_point("experience", **point)
    for step in proposal["steps"]:
        step_id = ids["after"][step["name"]] = add("steps", "stp", "step_id", report_id=report_id, **{
            name: step[name] for name in ("name", "action", "basis", "fallback", "experiment")},
            validation=step["check"])
        for part, column in (("arguments", "argument_id"), ("inputs", "input_id"), ("after", "after_step_id")):
            for name in step[part]:
                add("step_needs", "ned", "need_id", step_id=step_id, **{column: ids[part][name]})
    return report_id


def rows(connection, table, column, value):
    return [dict(row) for row in connection.execute(
        "SELECT * FROM {} WHERE {} = ? ORDER BY rowid".format(table, column), (value,))]


def load(connection, report_id):
    """Read one report back as the parts that its author wrote, with each step marked if something blocks it."""
    report, = rows(connection, "reports", "report_id", report_id)
    goal, = rows(connection, "goals", "goal_id", report["goal_id"])
    inputs, arguments, points, steps = (rows(connection, table, "report_id", report_id)
                                        for table in ("report_inputs", "arguments", "report_points", "steps"))
    for point in points:
        point["evidence"] = [row["finding_id"] for row in rows(
            connection, "point_evidence", "point_id", point["point_id"])]
        point["reviews"] = rows(connection, "reviews", "point_id", point["point_id"])
    for argument in arguments:
        for role in ("premise", "rival", "objection", "reversal"):
            argument[role] = [point for point in points
                              if (point["argument_id"], point["role"]) == (argument["argument_id"], role)]
    blocked = set()
    for step in steps:
        needs = rows(connection, "step_needs", "step_id", step["step_id"])
        for part, items, column, own in (("arguments", arguments, "argument_id", "argument_id"),
                                         ("inputs", inputs, "input_id", "input_id"),
                                         ("after", steps, "after_step_id", "step_id")):
            wanted = {need[column] for need in needs}
            step[part] = [item for item in items if item[own] in wanted]
        step["missing"] = [item["name"] for item in step["inputs"] if item["missing"]]
        step["waits_for"] = [item["name"] for item in step["after"] if item["name"] in blocked]
        step["blocked"] = bool(step["missing"] or step["waits_for"])
        if step["blocked"]:
            blocked.add(step["name"])
    return {**report, "goal": {**goal, "constraints": json.loads(goal["constraints"])}, "inputs": inputs,
            "arguments": arguments, "steps": steps,
            "experience": [point for point in points if point["role"] == "experience"],
            "status": "partial" if any(item["missing"] for item in inputs) else "report"}


def summary(report):
    return {"status": report["status"], "report": report["name"], "report_id": report["report_id"],
            "version": report["version"], "title": report["title"], "published_revision": report["revision"],
            "goal": {name: report["goal"][name] for name in ("goal_id", "name", "version")},
            "missing": [{"input": item["name"], "reason": item["missing"]}
                        for item in report["inputs"] if item["missing"]],
            "blocked": [{"step": step["name"], "missing": step["missing"], "waits_for": step["waits_for"]}
                        for step in report["steps"] if step["blocked"]],
            "usable": [step["name"] for step in report["steps"] if not step["blocked"]]}


def dissent(connection, argument):
    """List all recorded opposition to the premises, and whether a rival or an objection cites it. Those cite findings
    only, so for a claim that opposes, nobody can tell from the records, and `answered` is None."""
    answered = {finding for role in ("rival", "objection") for point in argument[role] for finding in point["evidence"]}
    return [{"argument": argument["name"], "claim_id": premise["claim_id"], "kind": row["kind"],
             "record": row["from_id"], "against": row["to_id"], "reason": row["reason"], "author": row["author"],
             "answered": row["from_id"] in answered if row["from_id"].startswith("fnd") else None}
            for premise in argument["premise"] for row in links.opposition_to(connection, [premise["claim_id"]])]


def moved_on(connection, report):
    """Say why a published report may no longer be current. Publishing a report adds no evidence, so it is no reason."""
    reasons = ["the library changed at revision {} ({})".format(row["revision"], row["action"])
               for row in connection.execute("SELECT * FROM revisions WHERE revision > ? AND action != 'publish' "
                                             "ORDER BY revision LIMIT 1", (report["revision"],))]
    goal = connection.execute("""SELECT later.name, later.version FROM goals JOIN goals AS later USING (name)
        WHERE goals.goal_id = ? AND later.version > goals.version ORDER BY later.version DESC LIMIT 1""",
                              (report["goal_id"],)).fetchone()
    if goal:
        reasons.append("goal {!r} is now at version {}".format(goal["name"], goal["version"]))
    later = connection.execute("SELECT max(version) FROM reports WHERE name = ?", (report["name"],)).fetchone()[0]
    if later > report["version"]:
        reasons.append("version {} of the report is published".format(later))
    return reasons


def current_state(connection, report):
    reasons = moved_on(connection, report)
    return {"status": "stale", "reasons": reasons, "published_as": report["status"]} if reasons else {
        "status": report["status"]}


@contextmanager
def as_of(connection, revision):
    """Yield a copy in memory that holds the records of one revision, so every query answers as it did then."""
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as copy:
        connection.backup(copy)
        copy.row_factory = sqlite3.Row
        for table in TABLES:
            if table not in OWNERS:
                copy.execute("DELETE FROM {} WHERE revision > ?".format(table), (revision,))
        for table, owner in OWNERS.items():
            if owner:
                copy.execute("DELETE FROM {0} WHERE {1} NOT IN (SELECT {1} FROM {2})".format(table, *owner))
        links.set_replaced_apart(copy)
        yield copy


class Records:
    """Describe the records of one revision for the exported files."""

    def __init__(self, connection, library, revision):
        self.connection, self.library, self.revision = connection, library, revision
        self.names = {row["record_id"]: row["name"] for row in connection.execute("SELECT * FROM named_records")}

    def finding(self, finding):
        shown = links.describe(self.connection, self.library, self.revision, finding)
        passage = search.describe_passage(self.connection, finding)
        behind = links.studies_of(self.connection, [finding])
        dependence, _ = links.basis_of(self.connection, behind)[finding]
        return {**shown, "text": passage["text"], "anchor": passage["anchor"], "dependence": dependence,
                "studies": sorted(self.names[study] for study in behind[finding])}

    def show(self, finding):
        item = self.finding(finding)
        marks = [item["kind"], *(["words " + item["quote_check"]] if item["quote_check"] else []),
                 *(["replaced by a later reading"] if item.get("replaced") else []),
                 *(["superseded by " + codes(item["superseded_by"])] if "superseded_by" in item else [])]
        study = "study {} ({} dependence)".format(", ".join(item["studies"]), item["dependence"]) if item["studies"] \
            else "no study named"
        return ["- `{}` ({}). {}. {}.".format(finding, ", ".join(marks), flat(item["locator"]), study), "",
                *("  > " + line for line in item["text"].splitlines()), "",
                *("  {}: {}".format(label, flat(item[name])) + "\n" for label, name in (
                    ("Conditions", "conditions"), ("Limits", "limits")) if item[name])]

    def show_all(self, findings):
        return [line for finding in findings for line in self.show(finding)]

    def check_quotes(self, findings):
        """Compare each cited quotation with the saved passage again, so an export never repeats altered words."""
        for finding in findings:
            item = search.describe_passage(self.connection, finding)
            source, = rows(self.connection, "source_revisions", "source_revision_id", item["source_revision_id"])
            try:
                intake.check_quote(self.connection, source, item, finding)
            except Refusal as refusal:
                raise Refusal(6, "the saved records changed after they were accepted. {}".format(refusal)) from refusal


def flat(text):
    return " ".join(text.split())


def hang(text):
    return "\n  ".join(text.strip().splitlines())


def codes(records):
    return ", ".join("`{}`".format(record) for record in records)


def notice(library, report):
    """Open every exported file with the mark that keeps it from being cited as evidence later."""
    return intake.EXPORT_NOTICE.format(library.library_id, report["revision"], report["cutoff"])


def render_report(records, report):
    connection, goal = records.connection, report["goal"]
    lines = [notice(records.library, report), "", "# " + flat(report["title"]), "",
             "Report `{}` version {} (`{}`) by {}. Status when published: {}.".format(
                 report["name"], report["version"], report["report_id"], flat(report["author"]), report["status"]), "",
             "The steps, conclusions, and reasoning are recommendations by the author. The quoted blocks are findings "
             "that a reader saved from a source. This file is not evidence. To reopen a finding, run "
             "`synth.py open --library {} <ID>`.".format(records.library.library_id), "",
             "## Goal", "", "`{}` version {}: {}".format(goal["name"], goal["version"], goal["objective"]), "",
             *("- " + hang(text) for text in goal["constraints"]), ""]
    missing = [item for item in report["inputs"] if item["missing"]]
    if missing:
        lines += ["## Missing inputs", "", *("- **{}**: {} {} Blocks: {}.".format(
            item["name"], hang(item["text"]), hang(item["missing"]), codes(
                step["name"] for step in report["steps"] if item["name"] in step["missing"])) for item in missing), ""]
    lines += ["## Workflow", ""]
    for number, step in enumerate(report["steps"], 1):
        lines += render_step(number, step)
    lines += ["## Arguments", ""]
    for argument in report["arguments"]:
        lines += render_argument(records, argument)
    lines += ["## Prior experience", ""]
    for point in report["experience"]:
        lines += render_point(records, point)
    lines += ["None was recorded.", ""] * (not report["experience"])
    lines += ["## Evidence by question", ""]
    claims = {point["claim_id"] for argument in report["arguments"] for point in argument["premise"]}
    for question in connection.execute("SELECT * FROM questions ORDER BY rowid").fetchall():
        answers = rows(connection, "claims", "question_id", question["question_id"])
        if claims.intersection(claim["claim_id"] for claim in answers):
            lines += ["### " + flat(question["text"]), ""]
            for claim in answers:
                lines += render_comparison(records, claim)
    return lines + ["## Search", "", report["searched"], "",
                    "The search ended on {}. See coverage.md for what was not read.".format(report["cutoff"])]


def render_step(number, step):
    lines = ["### {}. {} ({})".format(number, step["name"], step["basis"]), ""]
    if step["blocked"]:
        lines += ["**Blocked.** {}".format(" ".join(
            ["Missing: {}.".format(", ".join(step["missing"]))] * bool(step["missing"])
            + ["Waits for: {}.".format(codes(step["waits_for"]))] * bool(step["waits_for"]))), ""]
    lines += [step["action"].strip(), ""]
    lines += ["- Needs {}: {}".format(item["name"], hang(item["provided"] or "missing. " + item["missing"]))
              for item in step["inputs"]]
    lines += ["- After: " + codes(item["name"] for item in step["after"])] * bool(step["after"])
    for argument in step["arguments"]:
        evidence = dict.fromkeys(finding for point in argument["premise"] for finding in point["evidence"])
        lines.append("- Because (`{}`): {} Evidence: {}.".format(
            argument["name"], hang(argument["conclusion"]), codes(evidence)))
    lines += ["- No saved evidence supports this step."] * (not step["arguments"])
    lines += ["- Check: " + hang(step["validation"]), "- If the check fails: " + hang(step["fallback"])]
    lines += ["- Cheapest test to settle it: " + hang(step["experiment"])] if step["experiment"] else []
    return [*lines, ""]


def render_point(records, point):
    return ["- " + hang(point["text"]) + ("" if point["evidence"] else " (No saved passage is cited.)"), "",
            *records.show_all(point["evidence"])]


def render_argument(records, argument):
    lines = ["### " + argument["name"], "", argument["conclusion"].strip(), "", argument["reasoning"].strip(), "",
             "#### Reviewed premises", ""]
    for point in argument["premise"]:
        claim, = rows(records.connection, "claims", "claim_id", point["claim_id"])
        lines += ["**{}** Scope: {}. Claim `{}`. Evidence:".format(
            flat(claim["text"]), flat(claim["scope"]).rstrip("."), claim["name"]), "",
            *records.show_all(point["evidence"]),
            *("- Reviewed by {} at revision {}: {}".format(
                flat(review["reviewer"]), review["reviewed_revision"], hang(review["reason"]))
              for review in point["reviews"]), ""]
    for title, role in (("Strongest rival", "rival"), ("Open objections", "objection")):
        lines += ["#### " + title, "", *(line for point in argument[role] for line in render_point(records, point)),
                  *["None was recorded.", ""] * (not argument[role])]
    against = dissent(records.connection, argument)
    lines += ["#### Dissent recorded in the library", ""]
    for entry in against:
        lines += ["- `{}` {} `{}`, says {}: {}{}".format(
            entry["record"], entry["kind"], entry["against"], flat(entry["author"]), hang(entry["reason"]),
            ANSWERED[entry["answered"]]), "",
            *(records.show(entry["record"]) if entry["record"].startswith("fnd") else
              ["  > " + line for line in rows(records.connection, "claims", "claim_id", entry["record"])[0][
                  "text"].splitlines()]), ""]
    lines += [] if against else [links.NO_OPPOSITION.capitalize() + ".", ""]
    return [*lines, "#### What would reverse this", "", *("- " + hang(point["text"]) for point in argument["reversal"]),
            ""]


def render_comparison(records, claim):
    weighed, _ = links.weigh(records.connection, records.library, records.revision, claim, intake.LARGEST_NUMBER)
    lines = ["**{}** Scope: {}. Claim `{}`. Independent studies in support: {}. Of unknown dependence: {}.{}".format(
        flat(claim["text"]), flat(claim["scope"]).rstrip("."), claim["name"], weighed["independent_studies"],
        weighed["unknown_dependence"],
        " Superseded by {}.".format(codes(weighed["superseded_by"])) if weighed["superseded_by"] else ""), ""]
    for kind in links.BEARS_ON:
        for group in weighed[kind]:
            names = ", ".join(study["study"] for study in group["studies"]) or "no study named"
            for item in group["evidence"]:
                lines.append("- {} `{}` ({}, {}): {}".format(kind.capitalize(), item["id"], names, group["dependence"],
                                                             " ".join(flat(link["reason"]) for link in item["links"])))
            if group["evidence_not_listed"]:
                lines.append("- {} more from {} are in library.json.".format(group["evidence_not_listed"], names))
    counts = weighed["opposition"]
    if "set_aside" in counts:
        lines.append("- Set aside with replaced findings: {challenges} challenges and {qualifies} qualifications."
                     .format(**counts["set_aside"]))
    return [*lines, ""]


def render_sources(records, report):
    connection = records.connection
    lines = [notice(records.library, report), "", "# Sources", "", "## Bibliography", ""]
    answers, notes = [], []
    past = search.replaced(connection)
    for source in connection.execute("SELECT source_id FROM sources ORDER BY rowid").fetchall():
        source_id = source["source_id"]
        revisions = rows(connection, "source_revisions", "source_id", source_id)
        entry = ["- `{}` {}".format(source_id, "; ".join(
            flat(row["locator"]) for row in rows(connection, "locators", "source_id", source_id)))]
        for row in revisions:
            facts = [("title", "title"), ("author", "author"), ("published", "published"), ("version", "label"),
                     ("chosen", "origin"), ("access", "access"), ("sha256", "content_sha256")]
            entry.append("  - `{}`. {}".format(row["source_revision_id"], " ".join(
                "{}: {}.".format(label, flat(row[name]).rstrip(".")) for label, name in facts if row[name])
                + ("" if row["stored_file"] else " The original is not kept.")))
        for row in links.links_at(connection, "from_id", [source_id], links.DEPENDS_ON):
            entry.append("  - {} {}: {}".format(
                row["kind"].capitalize(), codes([records.names.get(row["to_id"], row["to_id"])]), flat(row["reason"])))
        only_answers = all(row["role"] == "synthesis" for row in revisions)
        (answers if only_answers else lines).extend(entry)
        for row in [] if only_answers else revisions:
            notes += ["### `{}` {}".format(row["source_revision_id"], flat(row["title"] or row["file_name"] or "")), ""]
            packets = rows(connection, "packets", "source_revision_id", row["source_revision_id"])
            for packet in packets:
                reader = json.loads(packet["packet"]).get("reader")
                notes += ["Packet `{}`{}{}.".format(
                    packet["packet_id"], ", read by " + flat(reader) if reader else "",
                    ", replaced by a later reading" if packet["packet_id"] in past else ""), "",
                    *records.show_all(found["finding_id"] for found in rows(
                        connection, "findings", "packet_id", packet["packet_id"]))]
            notes += ["No packet was saved.", ""] * (not packets)
    lines += ["", "## Studies", ""]
    for study in connection.execute("SELECT * FROM studies ORDER BY rowid"):
        lines.append("- {}: {}{}".format(study["name"], flat(study["text"]), " Unknown dependence: {}".format(
            flat(study["unknown_dependence"])) if study["unknown_dependence"] else ""))
    lines += ["", "## Source notes", "", *notes]
    return lines + (["## Earlier answers", "", "These were written from this library. They are not evidence.", "",
                     *answers] if answers else [])


def span_text(span):
    return "{} {} to {}".format(span["channel"], span["first"], "the end" if span["last"] is None else span["last"])


def render_coverage(records, report, survey):
    counts = search.count_states(survey)
    lines = [notice(records.library, report), "", "# Coverage", "",
             "The latest revision of each source, compared with what the saved packets say was read. "
             + ", ".join("{}: {}".format(state, counts[state]) for state in search.STATES) + ".", "",
             "Search: {}".format(hang(report["searched"])), "", "## Not fully read", ""]
    finished = []
    for entry in survey:
        source = search.describe_source(records.connection, records.library, entry["source_revision_id"])
        name = "`{}` {}".format(entry["source_revision_id"], flat(source["title"] or source["locator"]))
        if entry["state"] in ("read", "synthesis"):
            finished.append("- {}: {}".format(name, entry["state"]))
            continue
        lines += ["- {}: {}. Not read: {}.".format(
            name, entry["state"], ", ".join(map(span_text, entry["unread"])) or "the extent is not known"),
            *("  - Gap at {}: {}{}".format(span_text(gap), flat(gap["reason"]), " It could change: {}".format(
                flat(gap["affects"])) if gap["affects"] else "") for gap in entry["gaps"])]
    lines += ["None."] * (len(finished) == len(survey))
    lines += ["", "## Finished", "", *(finished or ["None."]), "", "## Excluded", ""]
    excluded = ["- `{}` for `{}`, by {}: {}".format(row["record_id"], records.names[row["question_id"]],
                                                    flat(row["author"]), flat(row["reason"]))
                for row in records.connection.execute("SELECT * FROM exclusions ORDER BY rowid")]
    held = ["- `{}` for assignment {}: {}".format(row["held_id"], flat(row["assignment"]), flat(row["why"] or ""))
            for row in records.connection.execute("SELECT * FROM open_holds ORDER BY held_id")]
    return lines + (excluded or ["None."]) + ["", "## Held packets", "", *(held or ["None."])]


def describe_resume(records, report, survey):
    unread = [{name: entry[name] for name in ("source_revision_id", "state", "unread", "gaps")} for entry in survey
              if entry["state"] in search.STATES[:3]]
    about = summary(report)
    actions = ["Supply {!r} for: {}. Then publish the next version.".format(
        item["input"], ", ".join(step["step"] for step in about["blocked"] if item["input"] in step["missing"]))
        for item in about["missing"]]
    if about["usable"]:
        actions.append("Follow the usable steps: {}.".format(", ".join(about["usable"])))
    if unread:
        actions.append("Read the unread ranges, and check whether they change a step.")
    return {"notice": notice(records.library, report), "format": FORMAT,
            "library_id": records.library.library_id, "revision": records.revision,
            "cutoff": report["cutoff"], **about, "unread": unread, "next_actions": actions}


def dump_library(records, report):
    return {"notice": notice(records.library, report), "format": FORMAT,
            "library_id": records.library.library_id, "revision": records.revision, "tables": {
        table: [dict(row) for row in records.connection.execute("SELECT * FROM {} ORDER BY rowid".format(table))]
        for table in TABLES}}


def render(connection, library, report_id):
    report = load(connection, report_id)
    records = Records(connection, library, report["revision"])
    records.check_quotes(dict.fromkeys(finding for argument in report["arguments"] for role in (
        "premise", "rival", "objection") for point in argument[role] for finding in point["evidence"]))
    records.check_quotes(dict.fromkeys(finding for point in report["experience"] for finding in point["evidence"]))
    survey = search.survey(connection, search.LATEST)
    pages = {"report.md": render_report(records, report), "coverage.md": render_coverage(records, report, survey),
             "sources.md": render_sources(records, report)}
    data = {"resume.json": describe_resume(records, report, survey), "library.json": dump_library(records, report)}
    files = {name: re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip() for name, lines in pages.items()}
    files.update((name, json.dumps(value, ensure_ascii=False, indent=1)) for name, value in data.items())
    return {name: (text + "\n").encode() for name, text in files.items()}


def require_same(folder, files):
    """Refuse a folder that holds anything but this very export."""
    found = {path.name: path.read_bytes() if path.is_file() else None for path in folder.iterdir()} \
        if folder.is_dir() else None
    if found != files:
        raise Refusal(5, "{} already holds other content, and an export never replaces anything. Name a new "
                         "folder".format(folder))


def write_export(folder, files):
    """Put all the files in place at once. Return False when this very export is there already."""
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        require_same(folder, files)
        return False
    folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staged = Path(tempfile.mkdtemp(prefix=".partial-export-", dir=folder.parent))
    try:
        for name, content in files.items():
            (staged / name).write_bytes(content)
        os.rename(staged, folder)
    except BaseException as error:
        shutil.rmtree(staged, ignore_errors=True)
        if isinstance(error, OSError) and error.errno in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR):
            require_same(folder, files)
            return False
        raise
    return True


def run_export(arguments):
    if (arguments.folder is None) != (arguments.revision is None):
        raise Refusal(2, "name a folder and a --revision, or neither to list the reports")
    library = root.find(arguments.library)
    folder = arguments.folder and arguments.folder.resolve()
    private = root.data_root().resolve()
    if folder and (folder == private or private in folder.parents):
        raise Refusal(2, "{} is inside {}, which holds the libraries. Export to another place".format(folder, private))
    with store.reading(library) as (connection, revision):
        saved = connection.execute("SELECT * FROM reports ORDER BY revision").fetchall()
        reports = [load(connection, row["report_id"]) for row in saved]
        entries = [{**{name: value for name, value in summary(report).items() if name in (
            "report", "report_id", "version", "title", "published_revision", "goal")},
            "cutoff": report["cutoff"], **current_state(connection, report)} for report in reports]
        if folder is None:
            return {**library.describe(revision), "reports": entries}
        chosen = next((entry for entry in entries if entry["published_revision"] == arguments.revision), None)
        if chosen is None:
            raise Refusal(3, "no report was published at revision {} of {}".format(arguments.revision, library.name),
                          reports=entries)
        with as_of(connection, arguments.revision) as copy:
            files = render(copy, library, chosen["report_id"])
    written = write_export(folder, files)
    return {**library.describe(revision), **chosen, "saved": "added" if written else "unchanged",
            "folder": str(folder), "files": list(files)}


def register(commands):
    publish = commands.add_parser("publish", help="save a workflow with its reviewed evidence and its gaps",
                                  description=(
        "The file holds one JSON object: {report, title, author, cutoff, searched, goal: {name, version, objective, "
        "constraints: []}, inputs: [{name, text, provided or missing}], arguments: [{name, conclusion, reasoning, "
        "premises: [{claim, evidence: [finding IDs], reviews: [{reviewer, revision, verdict, reason}]}], rival: {text, "
        "evidence}, objections: [{text, evidence}], reversal: []}], experience: [{text, evidence}], steps: [{name, "
        "action, basis, arguments, inputs, after, check, fallback, experiment}]}. The basis is one of: "
        + ", ".join(BASES) + ". The first two need an argument, and an open choice needs an experiment. The verdict is "
        "'supports' or 'does not support', and the revision is the one that the reviewer read. The reviewer is neither "
        "the author of the report nor of the link that ties the finding to the claim. A step names in after the "
        "earlier steps that it depends on. The status is report, or partial when an input is missing. A missing input "
        "blocks the steps that need it and the steps after those. A changed goal takes the next version. Exit 5 with "
        "the status stale means that the library, the goal, or the evidence moved on, and nothing was saved. The "
        "exception is an exact retry, which names the revision that holds the report. In the output, answered says "
        "whether a rival or an objection cites an opposing finding. It is null for an opposing claim."))
    publish.add_argument("file", type=Path)
    root.library_option(publish)
    publish.add_argument("--expect-revision", type=int, metavar="N", required=True,
                         help="the library revision that the report was written from")
    publish.set_defaults(run=run_publish)

    export = commands.add_parser("export", help="write a published report as files, or list the reports", description=(
        "Writes report.md, coverage.md, sources.md, resume.json, and library.json, all from the revision at which the "
        "report was published. The same revision always gives the same bytes. The library never reads these files "
        "back, and an export never replaces a file. Without a folder and a revision, it lists the reports, and marks "
        "each one that is stale."))
    export.add_argument("folder", type=Path, nargs="?", help="a new or empty folder")
    root.library_option(export)
    export.add_argument("--revision", type=root.count, metavar="N", help="the revision of a published report")
    export.set_defaults(run=run_export)
