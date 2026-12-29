"""Hand unread ranges to readers, one owner per range, and report where the reading stands."""

from argparse import Namespace
from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re

from . import Refusal, root, search, store

SIZES, OTHER_SIZE = {"line": 400, "page": 10, "second": 600}, 100
PLAIN = ("reader", 1, "1")
ASSIGNMENT_ID = re.compile(r"asg-[0-9a-f]{12}")
LISTED = ("held", "assigned", "failed", "accepted")
OPEN = ("assigned", "failed", "held")
RECEIPT = """coalesce(
    (SELECT packet_id FROM assignment_steps AS chosen WHERE chosen.assignment = {0} AND chosen.packet_id IS NOT NULL
     ORDER BY chosen.version DESC LIMIT 1),
    (SELECT packet_id FROM packets WHERE packets.assignment = {0} ORDER BY packets.rowid DESC LIMIT 1))"""
CURRENT = """SELECT assignments.*, step.version, step.state, step.attempt, step.due, extents.unit,
    source_revisions.source_id,
    (SELECT source_revision_id FROM source_revisions AS later WHERE later.source_id = source_revisions.source_id
     AND later.revision > source_revisions.revision ORDER BY later.revision DESC LIMIT 1) AS later_revision,
    (SELECT recipe FROM assignments AS other WHERE other.source_revision_id = assignments.source_revision_id
     AND other.channel = assignments.channel AND other.role = assignments.role
     AND other.replicate = assignments.replicate AND other.recipe != assignments.recipe
     AND other.revision > assignments.revision AND other.first <= coalesce(assignments.last, other.first)
     AND assignments.first <= coalesce(other.last, assignments.first)
     ORDER BY other.revision DESC LIMIT 1) AS later_recipe,
    (SELECT count(*) FROM open_holds WHERE open_holds.assignment = assignment_id) AS held,
    """ + RECEIPT.format("assignment_id") + """ AS receipt_id,
    (SELECT reason FROM assignment_steps AS failure WHERE failure.assignment = assignment_id
     AND failure.action = 'fail' ORDER BY failure.version DESC LIMIT 1) AS failure
  FROM assignments JOIN assignment_states AS step ON step.assignment = assignment_id
  JOIN source_revisions USING (source_revision_id) JOIN extents USING (source_revision_id, channel)
  WHERE {} ORDER BY assignments.rowid"""


@dataclass(frozen=True)
class Review:
    """What a reviewer gives to settle held packets: why, and the assignment version that they looked at."""

    reason: str
    version: int
    reviewer: str | None


def current(connection, condition="true", *values):
    """Return each assignment with its newest step and what replaced or contests it."""
    return connection.execute(CURRENT.format(condition), values).fetchall()


def owner(connection, library, assignment):
    """Return the assignment that this library handed out under the name, or None for a reader's own label."""
    rows = current(connection, "assignment_id = ?", assignment) if assignment else []
    if not rows and assignment and ASSIGNMENT_ID.fullmatch(assignment):
        raise Refusal(3, "{} has no assignment {}".format(library.name, assignment))
    return rows[0] if rows else None


def shown_state(row):
    if row["held"]:
        return "held"
    if row["state"] != "accepted" and (row["later_revision"] or row["later_recipe"]):
        return "replaced"
    return row["state"]


def describe(connection, library, row):
    source = search.describe_source(connection, library, row["source_revision_id"])
    entry = {"assignment": row["assignment_id"], "assignment_version": row["version"], "state": shown_state(row),
             "source_id": row["source_id"], "source_revision_id": row["source_revision_id"],
             "title": source["title"], "locator": source["locator"],
             **{name: row[name] for name in ("channel", "unit", "first", "last")},
             "context": {"first": row["context_first"], "last": row["context_last"]},
             **{name: row[name] for name in ("role", "replicate", "recipe", "attempt")}}
    if row["state"] == "assigned":
        entry.update(due=row["due"], expired=row["due"] <= store.now())
    if row["state"] == "failed":
        entry["reason"] = row["failure"]
    if row["receipt_id"]:
        entry["receipt_id"] = row["receipt_id"]
    if row["later_revision"] or row["later_recipe"]:
        entry["replaced_by"] = row["later_revision"] or "recipe {}".format(row["later_recipe"])
    return entry


def version_of(connection, assignment):
    return connection.execute("SELECT coalesce(max(version), 0) FROM assignment_steps WHERE assignment = ?",
                              (assignment,)).fetchone()[0]


def record(change, assignment, action, state=None, **fields):
    """Add one step to the history of an assignment, and return the version that the step gives it."""
    last = change.connection.execute("SELECT * FROM assignment_states WHERE assignment = ?", (assignment,)).fetchone()
    version = last["version"] + 1 if last else 1
    values = {"state": state or (last["state"] if last else "accepted"), "attempt": last["attempt"] if last else 0,
              "due": last and last["due"], **fields}
    change.insert("assignment_steps", step_id=store.new_id("stp"), assignment=assignment, version=version,
                  action=action, **values, revision=change.revision, created_at=store.now())
    return version


def accepted(change, row, packet_id):
    record(change, row["assignment_id"], "accept", "accepted", packet_id=packet_id)


def standing(connection, assignment):
    """Return the receipt that an assignment stands on: the packet that its newest accept or review chose. A
    reader's own label has no accept step, so its one packet stands until a review chooses another."""
    return connection.execute("SELECT " + RECEIPT.format("?"), (assignment, assignment)).fetchone()[0]


def conflicts(connection, assignment, row):
    """Say why a sound packet cannot be saved without a review. An empty list means that it can."""
    found, receipt_id = [], assignment and standing(connection, assignment)
    if receipt_id:
        found.append("assignment {!r} already has receipt {} with other content".format(assignment, receipt_id))
    if row and row["later_revision"]:
        found.append("the source has the later revision {}".format(row["later_revision"]))
    if row and row["later_recipe"]:
        found.append("recipe {!r} replaced recipe {!r} for this range".format(row["later_recipe"], row["recipe"]))
    return found


def hold(change, name, packet, digest, reasons):
    change.begin("hold")
    held_id = store.new_id("hld")
    change.insert("held_packets", held_id=held_id, assignment=packet["assignment"],
                  source_revision_id=packet["source_revision"], packet_sha256=digest,
                  packet=json.dumps(packet, ensure_ascii=False), file_name=name, revision=change.revision)
    record(change, packet["assignment"], "hold", held_id=held_id, reason="; ".join(reasons))
    return held_receipt(change.connection, digest)


def held_receipt(connection, digest):
    """Return what became of a packet that was held, or None when none with this content was."""
    row = connection.execute("SELECT * FROM held_packets WHERE packet_sha256 = ?", (digest,)).fetchone()
    if row is None:
        return None
    saved = connection.execute("SELECT packet_id FROM packets WHERE packet_sha256 = ?", (digest,)).fetchone()
    held = connection.execute("SELECT * FROM assignment_steps WHERE held_id = ? AND action = 'hold'",
                              (row["held_id"],)).fetchone()
    settled = connection.execute(
        """SELECT reason FROM assignment_steps WHERE assignment = ? AND action = 'settle' AND version > ?
           ORDER BY version LIMIT 1""", (row["assignment"], held["version"])).fetchone()
    entry = {"status": "accepted" if saved else "dismissed" if settled else "held", "held_id": row["held_id"],
             "assignment": row["assignment"], "assignment_version": version_of(connection, row["assignment"]),
             "why": why(told(connection, row["assignment"], held["version"])),
             "receipt_id": saved["packet_id"] if saved else standing(connection, row["assignment"])}
    if settled:
        entry["reason"] = settled["reason"]
    return entry


def told(connection, assignment, version):
    """Return the reason of each hold step of an assignment from one step on, until a review settled them. A hold
    step without a packet is a review that met a conflict which no held packet named."""
    reasons = []
    for step in connection.execute(
            "SELECT action, reason FROM assignment_steps WHERE assignment = ? AND version >= ? ORDER BY version",
            (assignment, version)):
        if step["action"] == "settle":
            break
        if step["action"] == "hold":
            reasons.append(step["reason"])
    return reasons


def why(reasons):
    """Name each conflict once."""
    parts = []
    for reason in reasons:
        parts += [part for part in reason.split("; ") if part not in parts]
    return "; ".join(parts)


def open_holds(connection, assignment):
    """Return the held packets that no review settled. Each says why it is held now, which includes the conflicts
    that later steps name, so a reviewer who reads one held packet sees them all."""
    rows = connection.execute("SELECT * FROM open_holds WHERE assignment = ? ORDER BY held_at_version",
                              (assignment,)).fetchall()
    return [{**dict(row), "why": why(told(connection, assignment, row["held_at_version"]))} for row in rows]


def unseen(connection, assignment, found):
    """Return the conflicts that arose after the held packets of an assignment last named their reasons. The
    reviewer was never shown these, so their version says nothing about them."""
    shown = told(connection, assignment, open_holds(connection, assignment)[0]["held_at_version"])
    return [reason for reason in found if not any(reason in text for text in shown)]


def review_again(change, assignment, news):
    """Record the conflicts that a review met and did not know. The step gives the assignment a new version, so
    the next review is one of all the conflicts."""
    change.begin("hold")
    return {"status": "stale", "assignment": assignment, "changed": news,
            "assignment_version": record(change, assignment, "hold", reason="; ".join(news))}


def check_review(connection, assignment, review):
    """A reviewer settles what they saw. Refuse when nothing is held, or when a step was added since they looked."""
    version = version_of(connection, assignment)
    if not open_holds(connection, assignment):
        raise Refusal(5, "assignment {!r} holds no packet to settle".format(assignment), assignment=assignment,
                      assignment_version=version)
    if version != review.version:
        raise Refusal(5, "assignment {!r} is at version {}, not {}. Read its held packets again, then retry.".format(
            assignment, version, review.version), assignment=assignment, assignment_version=version)


def settle(change, assignment, review, packet_id=None, held_id=None, overrode=()):
    """Close every held packet of the assignment with the reviewer's reason. `packet_id` is the one that was saved."""
    check_review(change.connection, assignment, review)
    held = open_holds(change.connection, assignment)
    change.begin("settle")
    version = record(change, assignment, "settle", "accepted" if packet_id else None, packet_id=packet_id,
                     held_id=held_id, reason=review.reason, reviewer=review.reviewer,
                     overrode=json.dumps(overrode, ensure_ascii=False) if overrode else None)
    return {"assignment": assignment, "assignment_version": version, "overrode": list(overrode), "settled": [
        {"held_id": row["held_id"], "outcome": "accepted" if row["held_id"] == held_id else "dismissed"}
        for row in held]}


def remainder(whole, spans):
    """Return the parts of one range that no span holds. A span without an end holds everything after its start."""
    left, position, end = [], whole["first"], whole["last"]
    for span in sorted((span for span in spans if span["channel"] == whole["channel"]), key=lambda span: span["first"]):
        if position is None or end is not None and position > end:
            break
        if span["first"] > position:
            last = span["first"] - 1 if end is None else min(span["first"] - 1, end)
            left.append({"channel": whole["channel"], "first": position, "last": last})
        position = None if span["last"] is None else max(position, span["last"] + 1)
    if position is not None and (end is None or position <= end):
        left.append({"channel": whole["channel"], "first": position, "last": end})
    return left


def common(one, other):
    """Return the part that two ranges of one channel share, or None."""
    first = max(one["first"], other["first"])
    last = min((span["last"] for span in (one, other) if span["last"] is not None), default=None)
    return {"channel": one["channel"], "first": first, "last": last} if last is None or first <= last else None


def taken(connection, source_revision_id, track, named):
    """Return what readers own or have read in a source revision. A named kind of reader counts only its own
    work, and reading without an assignment counts as the plain kind. With no kind named, every reader counts, so
    a plain assign hands out only what nobody read and nobody is to read."""
    if named:
        owned = connection.execute(
            """SELECT channel, first, last FROM assignments JOIN assignment_states ON assignment = assignment_id
               WHERE source_revision_id = ? AND role = ? AND replicate = ? AND recipe = ? AND state != 'accepted'""",
            (source_revision_id, *track)).fetchall()
    else:
        owned = [row for row in current(connection, "assignments.source_revision_id = ?", source_revision_id)
                 if shown_state(row) in OPEN]
    read = connection.execute(
        """SELECT coverage.channel, coverage.first, coverage.last, role, replicate, recipe
           FROM coverage JOIN packets USING (packet_id) LEFT JOIN assignments ON assignment_id = packets.assignment
           WHERE coverage.source_revision_id = ? AND gap_reason IS NULL""", (source_revision_id,))
    return [{name: row[name] for name in ("channel", "first", "last")} for row in (*owned, *(
        row for row in read if not named or (row["role"], row["replicate"], row["recipe"]) == track
        or row["role"] is None and track == PLAIN))]


def kind(connection, options):
    """Return the kind of reader that the options ask for, and whether they name one. An omitted recipe is the
    newest one that the role and replicate were handed, so only --recipe changes the recipe in use."""
    role, replicate = options.role or PLAIN[0], options.replicate or PLAIN[1]
    newest = connection.execute(
        "SELECT recipe FROM assignments WHERE role = ? AND replicate = ? ORDER BY rowid DESC LIMIT 1",
        (role, replicate)).fetchone()
    return (role, replicate, options.recipe or (newest["recipe"] if newest else PLAIN[2])), any(
        value is not None for value in (options.role, options.replicate, options.recipe))


def cut(piece, size, starts):
    """Divide a range into runs of at most `size` units. A run ends where a segment ends when one does inside it."""
    if piece["last"] is None:
        return [piece]
    runs, first = [], piece["first"]
    while first <= piece["last"]:
        last = min(piece["last"], first + size - 1)
        found = bisect_right(starts, last + 1)
        if last < piece["last"] and found and starts[found - 1] > first:
            last = starts[found - 1] - 1
        runs.append({**piece, "first": first, "last": last})
        first = last + 1
    return runs


def read_range(text):
    match = re.fullmatch(r"([a-z][a-z -]*):(\d{1,12})-(\d{1,12})", text)
    if match is None or int(match[3]) < int(match[2]):
        raise Refusal(2, "--range takes CHANNEL:FIRST-LAST, such as text:120-180")
    return {"channel": match[1], "first": int(match[2]), "last": int(match[3])}


def plan(connection, options):
    """Return the ranges to hand out, cut to size, in reading order. For a named kind of reader, they are what no
    reader of that kind owns or has read. For a plain assign, they are what no reader at all does. Nothing is
    stored. A range whose only earlier packet left it as a gap comes back under its old key, and is skipped."""
    (track, named), window = kind(connection, options), options.range
    chosen = connection.execute(
        """SELECT source_revision_id FROM source_revisions
           WHERE role = 'source' AND source_id = coalesce(?, source_id) AND {} ORDER BY revision, rowid""".format(
            search.LATEST), (options.source,)).fetchall()
    runs = []
    for row in chosen:
        owned = taken(connection, row["source_revision_id"], track, named)
        for extent in search.extents_of(connection, row["source_revision_id"]):
            if window and window["channel"] != extent["channel"]:
                continue
            size = options.size or SIZES.get(extent["unit"], OTHER_SIZE)
            margin = max(1, size // 20) if options.overlap is None else options.overlap
            starts = [found["first"] for found in connection.execute(
                """SELECT first FROM passages WHERE source_revision_id = ? AND channel = ? AND NOT EXISTS (
                     SELECT 1 FROM findings WHERE finding_id = passage_id) ORDER BY first""",
                (row["source_revision_id"], extent["channel"]))]
            free = remainder(extent, owned)
            if window:
                free = [part for part in (common(piece, window) for piece in free) if part]
            for run in (run for piece in free for run in cut(piece, size, starts)):
                after = None if run["last"] is None else run["last"] + margin
                run.update(source_revision_id=row["source_revision_id"], role=track[0], replicate=track[1],
                           recipe=track[2], context_first=max(extent["first"], run["first"] - margin),
                           context_last=after if None in (after, extent["last"]) else min(after, extent["last"]))
                run["assignment_id"] = "asg-" + hashlib.sha256(json.dumps([run[name] for name in (
                    "source_revision_id", "channel", "first", "last", "role", "replicate", "recipe")]).encode()
                ).hexdigest()[:12]
                if connection.execute("SELECT 1 FROM assignments WHERE assignment_id = ?",
                                      (run["assignment_id"],)).fetchone() is None:
                    runs.append(run)
    return runs


def due_in(minutes):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def hand_out(change, library, options):
    connection = change.connection
    if options.source:
        search.require(connection, library, "sources", "source_id", options.source)
    if options.range and connection.execute(
            """SELECT 1 FROM extents JOIN source_revisions USING (source_revision_id)
               WHERE source_id = ? AND channel = ?""", (options.source, options.range["channel"])).fetchone() is None:
        raise Refusal(2, "{} has no channel {!r}".format(options.source, options.range["channel"]))
    runs = plan(connection, options)
    fresh = runs[:max(0, options.readers - len(handed_out(connection)))]
    for run in fresh:
        change.begin("assign")
        change.insert("assignments", **run, revision=change.revision)
        record(change, run["assignment_id"], "assign", "assigned", attempt=1, due=due_in(options.minutes))
    new, entries = {run["assignment_id"] for run in fresh}, {True: [], False: []}
    for row in handed_out(connection):
        entry = describe(connection, library, row)
        entries[row["assignment_id"] in new].append(with_packet(entry) if row["assignment_id"] in new else entry)
    return {"assigned": entries[True], "already_assigned": entries[False], "waiting": len(runs) - len(fresh)}


def handed_out(connection):
    return [row for row in current(connection, "step.state = 'assigned'") if shown_state(row) == "assigned"]


def with_packet(entry):
    """Add the packet that a reader of the whole owned range starts from."""
    span = {name: entry[name] for name in ("channel", "first", "last")}
    return {**entry, "packet": {"source_revision": entry["source_revision_id"], "assignment": entry["assignment"],
                                "covered": [] if span["last"] is None else [span]}}


def named(connection, library, names):
    rows = [row for name in dict.fromkeys(names) for row in current(connection, "assignment_id = ?", name)]
    missing = sorted(set(names) - {row["assignment_id"] for row in rows})
    if missing:
        raise Refusal(3, "{} has no assignment {}".format(library.name, ", ".join(missing)))
    return rows


def retry(change, library, options):
    """Start the next attempt at open or failed work. Work that may still have a reader needs a reason."""
    rows, now = named(change.connection, library, options.retry), store.now()
    for row in rows:
        name = row["assignment_id"]
        if row["state"] == "accepted":
            raise Refusal(5, "{} already has receipt {}".format(name, row["receipt_id"]), receipt_id=row["receipt_id"])
        if row["later_revision"] or row["later_recipe"]:
            raise Refusal(5, "{} was replaced. Run assign again to hand out what is unread now.".format(name))
        if row["state"] == "assigned" and row["due"] > now and not options.reason:
            raise Refusal(5, "{} is handed out until {}. Check that its reader is gone, then give --reason.".format(
                name, row["due"]))
        if row["attempt"] >= options.attempts:
            raise Refusal(5, "{} used {} of {} attempts. Record it with --fail, or raise --attempts.".format(
                name, row["attempt"], options.attempts))
    for row in rows:
        change.begin("assign")
        record(change, row["assignment_id"], "assign", "assigned", attempt=row["attempt"] + 1,
               due=due_in(options.minutes), reason=options.reason)
    return {"assigned": [with_packet(describe(change.connection, library, row))
                         for row in named(change.connection, library, options.retry)]}


def fail(change, library, options):
    """Record that nobody will read these ranges now. A packet that still arrives is accepted."""
    if not (options.reason or "").strip():
        raise Refusal(2, "--fail needs --reason")
    rows = named(change.connection, library, options.fail)
    for row in rows:
        if row["state"] == "accepted":
            raise Refusal(5, "{} already has receipt {}".format(row["assignment_id"], row["receipt_id"]),
                          receipt_id=row["receipt_id"])
    for row in rows:
        if row["state"] != "failed" or row["failure"] != options.reason:
            change.begin("fail")
            record(change, row["assignment_id"], "fail", "failed", reason=options.reason)
    return {"failed": [describe(change.connection, library, row)
                       for row in named(change.connection, library, options.fail)]}


def run_assign(arguments):
    arguments.range = arguments.range and read_range(arguments.range)
    if arguments.range and not arguments.source:
        raise Refusal(2, "--range needs --source")
    library = root.find(arguments.library)
    with store.writing(library, arguments.expect_revision) as change:
        action = retry if arguments.retry else fail if arguments.fail else hand_out
        output = action(change, library, arguments)
    return {**library.describe(change.revision), **output}


def held_entries(connection, library, rows, source_id):
    """List every assignment that holds a packet, whether the library handed it out or a reader named it."""
    known = {row["assignment_id"]: row for row in rows}
    names = connection.execute(
        """SELECT assignment FROM open_holds JOIN source_revisions USING (source_revision_id)
           WHERE source_id = coalesce(?, source_id) ORDER BY open_holds.revision, held_at_version""",
        (source_id,)).fetchall()
    entries = []
    for name in dict.fromkeys(row["assignment"] for row in names):
        entry = describe(connection, library, known[name]) if name in known else {
            "assignment": name, "assignment_version": version_of(connection, name), "state": "held",
            "receipt_id": standing(connection, name)}
        entries.append({**entry, "held": [{"held_id": row["held_id"], "file": row["file_name"], "why": row["why"]}
                                          for row in open_holds(connection, name)]})
    return entries


def unread_ranges(connection, rows, source_id):
    """List each range of a current source revision that no packet covers, cut where its owner changes. A range
    has the assignment that is to read it, or none, and the reasons that readers gave for leaving it."""
    entries = search.survey(connection, search.LATEST + " AND source_id = coalesce(?, source_id)", source_id)
    owners = {}
    for row in rows:
        if shown_state(row) in OPEN:
            owners.setdefault(row["source_revision_id"], []).append(row)
    ranges = []
    for entry in entries:
        for span in entry["unread"]:
            mine = [row for row in owners.get(entry["source_revision_id"], ()) if search.overlaps(span, row)]
            pieces = [(common(span, row), row["assignment_id"]) for row in mine] + [
                (piece, None) for piece in remainder(span, mine)]
            for piece, name in sorted(pieces, key=lambda pair: pair[0]["first"]):
                ranges.append({"source_revision_id": entry["source_revision_id"], **piece, "assignment": name,
                               "gaps": [gap["reason"] for gap in entry["gaps"] if search.overlaps(gap, piece)]})
    return entries, ranges


def next_steps(library, counts, expired, waiting, parked, unknown):
    """Say what a session that knows only the library name does now, the most urgent step first."""
    helper, steps = 'synth.py {{}} --library "{}"'.format(library.name), []
    if counts["held"]:
        steps.append("Settle the {} held assignments first. Run `{}` on each held_id and on the receipt_id beside it. "
                     "Then run `{} --held <held_id>` to save that packet, or `{} --dismiss <assignment>` to save none. "
                     "Give both --reason and --assignment-version.".format(
                         counts["held"], helper.format("open <id>"), helper.format("accept"), helper.format("accept")))
    if counts["assigned"]:
        steps.append("{} assignments are handed out, and {} of them are past their time. First run `{}` on the folder "
                     "of staged packets, because an accepted packet closes its assignment. Then read an open "
                     "assignment yourself, or check that its reader is gone and run `{} --retry <assignment>`.".format(
                         counts["assigned"], expired, helper.format("accept <folder>"), helper.format("assign")))
    if counts["failed"]:
        steps.append("{} assignments failed. Run `{} --retry <assignment>` to try one again, or tell the user that "
                     "its range is unread and why.".format(counts["failed"], helper.format("assign")))
    if waiting:
        steps.append("{} unread ranges have no reader. Run `{}` to hand them out.".format(
            waiting, helper.format("assign")))
    if parked:
        steps.append("{} ranges stay unread because a reader recorded each one as a gap. Name each range and its "
                     "reason in the answer.".format(parked))
    if unknown:
        steps.append("{} sources have no known extent, so nobody can say that they are read in full.".format(unknown))
    return steps or ["Every range of every source is read. Answer from the library."]


def run_status(arguments):
    library = root.find(arguments.library)
    with store.reading(library) as (connection, revision):
        if arguments.source:
            search.require(connection, library, "sources", "source_id", arguments.source)
        rows = current(connection, "source_revisions.source_id = coalesce(?, source_revisions.source_id)",
                       arguments.source)
        groups = {state: [row for row in rows if shown_state(row) == state] for state in (*LISTED, "replaced")}
        groups["assigned"].sort(key=lambda row: row["due"])
        groups["accepted"].reverse()
        lists = {state: [describe(connection, library, row) for row in groups[state][:arguments.limit]]
                 for state in LISTED}
        lists["held"] = held_entries(connection, library, rows, arguments.source)
        entries, ranges = unread_ranges(connection, rows, arguments.source)
        for item in ranges[:arguments.limit]:
            source = search.describe_source(connection, library, item["source_revision_id"])
            item.update({name: source[name] for name in ("source_id", "title", "locator")})
        waiting = len(plan(connection, Namespace(role=None, replicate=None, recipe=None, range=None,
                                                 source=arguments.source, size=None, overlap=None)))
        counts = {**{state: len(groups[state]) for state in ("assigned", "accepted")}, "held": len(lists["held"]),
                  **{state: len(groups[state]) for state in ("failed", "replaced")}, "unread": len(ranges)}
        lists.update(held=lists["held"][:arguments.limit], unread=ranges[:arguments.limit])
        return {**library.describe(revision), "counts": counts, **lists,
                "not_listed": {name: counts[name] - len(lists[name]) for name in lists},
                "next": next_steps(
                    library, counts, sum(row["due"] <= store.now() for row in groups["assigned"]), waiting,
                    0 if waiting else sum(not item["assignment"] for item in ranges),
                    search.count_states(entries)["unknown extent"])}


def open_assignment(connection, library, row):
    steps = connection.execute("SELECT * FROM assignment_steps WHERE assignment = ? ORDER BY version",
                               (row["assignment_id"],))
    return {**describe(connection, library, current(connection, "assignment_id = ?", row["assignment_id"])[0]),
            "held": [held["held_id"] for held in open_holds(connection, row["assignment_id"])],
            "steps": [{name: step[name] for name in ("version", "action", "state", "attempt", "due", "packet_id",
                                                     "held_id", "reason", "reviewer", "revision", "created_at")}
                      for step in steps]}


def open_held(connection, library, row):
    return {**(held_receipt(connection, row["packet_sha256"]) or {}), "file": row["file_name"],
            "packet": json.loads(row["packet"])}


search.RECORDS.update(asg=("assignments", "assignment_id", open_assignment),
                      hld=("held_packets", "held_id", open_held))


def whole(text):
    value = int(text)
    if value < 0:
        raise ValueError
    return value


def label(text):
    if not text.strip():
        raise ValueError
    return text.strip()


def register(commands):
    assign = commands.add_parser("assign", help="hand unread ranges to readers, one owner per range", description=(
        "Each new assignment owns one range of one source revision and shows some context on both sides. A reader "
        "covers and quotes only what the assignment owns, and names the assignment in its packet. Run assign again "
        "after packets are accepted, and it hands out the next ranges. Without --role, --replicate, and --recipe, "
        "it hands out only what no reader of any kind read or is to read. With one of them, that kind of reader "
        "gets its own reading. With --retry or --fail, it changes assignments that exist."))
    root.library_option(assign)
    root.revision_option(assign)
    assign.add_argument("--source", metavar="ID", help="hand out one source only")
    assign.add_argument("--range", metavar="CHANNEL:FIRST-LAST", help="hand out only this part of --source")
    assign.add_argument("--size", type=root.count, metavar="N",
                        help="the most units that one reader owns. The default is 400 lines, 10 pages, or 600 seconds")
    assign.add_argument("--overlap", type=whole, metavar="N",
                        help="units of context on each side. The default is one twentieth of the size")
    assign.add_argument("--readers", type=root.count, default=4, metavar="N",
                        help="the most assignments that are handed out at one time")
    assign.add_argument("--role", type=label, help="the kind of reading, such as critic. The default is reader")
    assign.add_argument("--replicate", type=root.count, metavar="N",
                        help="2 or more for another independent reading of the same range")
    assign.add_argument("--recipe", type=label, metavar="VERSION",
                        help="the version of the reading instructions. A new one hands every range out again. "
                             "The default is the newest one in use for the role and replicate, or 1")
    assign.add_argument("--minutes", type=whole, default=30, metavar="N",
                        help="how long a reader has before status calls the work expired")
    change = assign.add_mutually_exclusive_group()
    change.add_argument("--retry", nargs="+", metavar="ASSIGNMENT",
                        help="start the next attempt at open or failed work")
    change.add_argument("--fail", nargs="+", metavar="ASSIGNMENT", help="record that nobody will read these now")
    assign.add_argument("--reason", help="why the work failed, or how you know that a reader in time is gone")
    assign.add_argument("--attempts", type=root.count, default=3, metavar="N",
                        help="the most attempts that --retry allows for one assignment")
    assign.set_defaults(run=run_assign)

    status = commands.add_parser("status", help="list assigned, accepted, held, failed, and unread ranges",
                                 description=("The next part says what to do now, the most urgent step first. A "
                                              "session that knows only the library name starts here."))
    root.library_option(status)
    status.add_argument("--source", metavar="ID", help="report one source only")
    status.add_argument("--limit", type=root.count, default=20, help="how many entries each list shows")
    status.set_defaults(run=run_status)
