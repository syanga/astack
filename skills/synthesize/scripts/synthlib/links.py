"""Say which study a finding comes from, which claims it bears on, and why. Answer questions from those links."""

import bisect
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
import re

from . import Refusal, intake, root, search, store

RECORDS = {
    "fnd": ("finding", "findings", "finding_id"),
    "src": ("source", "sources", "source_id"),
    "std": ("study", "studies", "study_id"),
    "clm": ("claim", "claims", "claim_id"),
    "qst": ("question", "questions", "question_id"),
}
BEARS_ON, DEPENDS_ON = ("supports", "challenges", "qualifies"), ("reports", "derives", "supersedes")
OPPOSES = ("challenges", "qualifies")
DEPENDENCE = ("known", "unknown", "pooled")
SAME_TYPE = {(prefix, prefix) for prefix in ("fnd", "src", "std", "clm")}
ENDS = {
    **dict.fromkeys(BEARS_ON, {(origin, target) for origin in ("fnd", "clm") for target in ("clm", "fnd")}),
    "reports": {(origin, target) for origin in ("src", "fnd") for target in ("std", "src", "fnd")},
    "derives": SAME_TYPE,
    "supersedes": SAME_TYPE,
}
EXCLUDABLE = ("src", "fnd")
PARTS = {
    "studies": ("std", ("name", "text"), ("unknown_dependence",)),
    "questions": ("qst", ("name", "text"), ()),
    "claims": ("clm", ("name", "question", "text", "scope"), ()),
    "links": ("lnk", ("from", "kind", "to", "reason"), ()),
    "exclusions": ("exc", ("question", "record", "reason"), ()),
}
RECORD_ID = re.compile(r"[a-z]{3}-[0-9a-f]{12}")
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
NO_OPPOSITION = "no opposition recorded in this scope"
SET_ASIDE = ("set_aside counts recorded opposition that does not count here now, because a later reading replaced a "
             "finding. The dossier and the trace list the links")
EVIDENCE_LIMIT, UNREAD_LIMIT, ID_BATCH = 5, 20, 500
SPARSE_OPPOSING_CAP, NEARBY_BATCH = 200, 50


def read_file(path):
    shape = intake.Shape(intake.load_json(path), path.name)
    author, parts = shape.text("author", True), {}
    for part, (_, required, optional) in PARTS.items():
        parts[part] = [(item.where, intake.closed(item, {
            **{name: item.text(name, True) for name in required}, **{name: item.text(name) for name in optional}}))
            for item in shape.many(part)]
    shape.done()
    if not any(parts.values()):
        raise Refusal(4, "{} holds nothing to store".format(path.name))
    for part in ("studies", "questions", "claims"):
        for where, item in parts[part]:
            if not NAME.fullmatch(item["name"]) or RECORD_ID.fullmatch(item["name"]):
                raise Refusal(4, "{}: a name takes 1 to 64 lower-case letters, digits, and hyphens, and cannot look "
                                 "like an ID: {!r}".format(where, item["name"]))
    for where, item in parts["links"]:
        if item["kind"] not in ENDS:
            raise Refusal(4, "{}: 'kind' must be one of: {}".format(where, ", ".join(ENDS)))
    return author, parts


def resolve(connection, library, reference, wanted=tuple(RECORDS), where=""):
    """Return the ID of the record that an ID or a name stands for."""
    prefix = reference[:3] if RECORD_ID.fullmatch(reference) else None
    if prefix is None:
        row = connection.execute("SELECT record_id FROM named_records WHERE name = ?", (reference.lower(),)).fetchone()
    elif prefix in RECORDS:
        row = connection.execute("SELECT {1} AS record_id FROM {0} WHERE {1} = ?".format(*RECORDS[prefix][1:]),
                                 (reference,)).fetchone()
    else:
        row = {"record_id": reference}
    if row is None:
        raise Refusal(3, "{}{} has no record {!r}".format(where and where + ": ", library.name, reference))
    if row["record_id"][:3] not in wanted:
        raise Refusal(4, "{}{!r} is not a {}".format(where and where + ": ", reference, " or a ".join(
            "{} ({}-)".format(RECORDS[prefix][0], prefix) for prefix in wanted)))
    return row["record_id"]


def run_link(arguments):
    author, parts = read_file(arguments.file)
    library = root.find(arguments.library)
    with store.writing(library, arguments.expect_revision) as change:
        saved = {part: [save(change, part, where, author, item) for where, item in items]
                 for part, items in parts.items()}
        name_replaced_ends(change.connection, saved["links"])
    return {**library.describe(change.revision), **saved}


def name_replaced_ends(connection, saved):
    """Add to each saved link the findings at its ends that a later reading replaced."""
    past = search.replaced(connection)
    for entry in saved if past else ():
        ends = connection.execute("""SELECT finding_id, packet_id FROM links JOIN findings
            ON finding_id IN (from_id, to_id) WHERE link_id = ? ORDER BY finding_id = to_id""", (entry["id"],))
        replaced = [row["finding_id"] for row in ends if row["packet_id"] in past]
        if replaced:
            entry["replaced"] = replaced


def misplaced_end(kind, origin, target):
    """Return the end of a link whose record is of a type that `ENDS` does not allow there, and the types it allows."""
    targets = {allowed for start, allowed in ENDS[kind] if start == origin[:3]}
    return ("to_id", targets) if targets else ("from_id", {start for start, _ in ENDS[kind]})


def save(change, part, where, author, item):
    connection, library = change.connection, change.library
    if part == "links":
        origin, target = (resolve(connection, library, item[end], where=where) for end in ("from", "to"))
        if (origin[:3], target[:3]) not in ENDS[item["kind"]] or origin == target:
            raise Refusal(4, "{}: {!r} cannot go from {} to {}. It takes: {}".format(
                where, item["kind"], origin, target, ", ".join(sorted(
                    "{} to {}".format(RECORDS[one][0], RECORDS[other][0]) for one, other in ENDS[item["kind"]]))))
        return save_once(change, part, {"from_id": origin, "kind": item["kind"], "to_id": target, "author": author,
                                        "reason": item["reason"]})
    if part != "exclusions":
        return save_named(change, part, where, author, item)
    return save_once(change, part, {
        "question_id": resolve(connection, library, item["question"], ("qst",), where),
        "record_id": resolve(connection, library, item["record"], EXCLUDABLE, where),
        "author": author, "reason": item["reason"]})


def save_once(change, part, values):
    column = "link_id" if part == "links" else "exclusion_id"
    known = change.connection.execute("SELECT {} AS id FROM {} WHERE {}".format(
        column, part, " AND ".join(name + " = ?" for name in values)), tuple(values.values())).fetchone()
    return {"id": known["id"], "status": "unchanged"} if known else add(change, part, column, values)


def save_named(change, part, where, author, item):
    connection = change.connection
    values = {name: value for name, value in item.items() if name != "question"}
    if part == "claims":
        values["question_id"] = resolve(connection, change.library, item["question"], ("qst",), where)
    prefix = PARTS[part][0]
    column = RECORDS[prefix][2]
    known = connection.execute("SELECT record_id FROM named_records WHERE name = ?", (item["name"],)).fetchone()
    if known is None:
        return {"name": item["name"], **add(change, part, column, {**values, "author": author})}
    record_id = known["record_id"]
    row = record_id.startswith(prefix) and connection.execute(
        "SELECT * FROM {} WHERE {} = ?".format(part, column), (record_id,)).fetchone()
    if not row or any(row[name] != value for name, value in values.items()):
        raise Refusal(5, "{}: the name {!r} is already used by {} with other content. Choose another name".format(
            where, item["name"], record_id), record_id=record_id)
    return {"name": item["name"], "id": record_id, "status": "unchanged"}


def add(change, part, column, values):
    change.begin("link")
    record_id = store.new_id(PARTS[part][0])
    change.insert(part, **{column: record_id}, **values, revision=change.revision)
    return {"id": record_id, "status": "added"}


def select(connection, sql, ids, extra=()):
    """Run a query that holds a list of IDs, in batches that every SQLite build accepts."""
    ids = sorted(ids)
    for start in range(0, len(ids), ID_BATCH):
        batch = ids[start:start + ID_BATCH]
        yield from connection.execute(sql.format(", ".join("?" * len(batch))), (*batch, *extra))


REPLACED_FINDINGS = """CREATE TEMP TABLE replaced_findings (
  finding_id TEXT PRIMARY KEY, passage_no INTEGER NOT NULL, part INTEGER NOT NULL,
  usual_part INTEGER NOT NULL) WITHOUT ROWID"""
NO_PART, RELIED_UPON, FULL_PART = 0, 1, 2
CURRENT_LINKS = """CREATE TEMP VIEW current_links AS SELECT rowid AS position, * FROM links
  WHERE coalesce((SELECT part FROM replaced_findings WHERE finding_id = from_id), {2}) > (
      kind IN ('challenges', 'qualifies', 'supersedes') OR kind = 'supports' AND substr(to_id, 1, 3) = 'clm')
    AND coalesce((SELECT part FROM replaced_findings WHERE finding_id = to_id), {2}) > {0}""".format(
    NO_PART, RELIED_UPON, FULL_PART)


def set_replaced_apart(connection, looked_up=None):
    """Give this connection the findings of replaced packets, and the links that count without them. A replaced finding
    bears on no claim, and opposes and supersedes nothing. When a record that counts relies on it, its studies and the
    disputes about it still reach that record. A replaced finding that was looked up by ID keeps its own links."""
    connection.execute("PRAGMA temp_store = MEMORY")
    connection.execute(REPLACED_FINDINGS)
    connection.execute(CURRENT_LINKS)
    past = {row["finding_id"]: row["passage_no"] for row in select(
        connection, "SELECT finding_id, passage_no FROM findings JOIN passages ON passage_id = finding_id "
                    "WHERE packet_id IN ({})", search.replaced(connection))}
    relied = relied_upon(connection, past.keys() - {looked_up})
    connection.executemany("INSERT INTO replaced_findings VALUES (?1, ?2, ?3, ?3)", [
        (finding, number, FULL_PART if finding == looked_up else RELIED_UPON if finding in relied else NO_PART)
        for finding, number in past.items()])


def if_nothing_replaced(connection, gather, otherwise):
    """Return what `gather` finds when every link counts, so that an answer can name what replaced findings took out of
    it. Without a replaced finding, that is `otherwise`, which `gather` found before."""
    if connection.execute("SELECT 1 FROM replaced_findings").fetchone() is None:
        return otherwise
    connection.execute("UPDATE replaced_findings SET part = {}".format(FULL_PART))
    try:
        return gather()
    finally:
        connection.execute("UPDATE replaced_findings SET part = usual_part")


def describe_set_aside(connection, found, every, limit):
    """Return the field that lists the opposition, and the other links of replaced findings, that do not count in an
    answer now. Opposition comes first. Both `found` and `every`, which holds what there would be if nothing was
    replaced, are lists of links or steps."""
    now, full = ({row["link_id"] for rows in lists for row in rows} - {None} for lists in (found, every))
    lost = list(select(
        connection, "SELECT rowid AS position, * FROM links WHERE link_id IN ({})", full - now))
    past = {row["finding_id"] for row in select(
        connection, "SELECT finding_id FROM replaced_findings WHERE finding_id IN ({})",
        {row[end] for row in lost for end in ("from_id", "to_id")})}
    entries = [{**outline(row), "replaced": [row[end] for end in ("from_id", "to_id") if row[end] in past]}
               for row in sorted(lost, key=lambda row: (row["kind"] not in OPPOSES, row["position"]))]
    entries = [entry for entry in entries if entry["kind"] in OPPOSES or entry["replaced"]]
    listed = entries[:limit]
    return {"set_aside": {"links": listed, "not_listed": len(entries) - len(listed)}} if entries else {}


def outline(row):
    return {"from": row["from_id"], "kind": row["kind"], "to": row["to_id"], "reason": row["reason"],
            "author": row["author"], "link_id": row["link_id"]}


def relied_upon(connection, past):
    """Return the replaced findings that a record which counts relies on, directly or through other replaced ones."""
    basis, left = {}, []
    for row in (*select(connection, "SELECT to_id AS record, from_id AS basis FROM links WHERE from_id IN ({}) "
                                    "AND kind = 'supports' AND substr(to_id, 1, 3) = 'fnd'", past),
                *select(connection, "SELECT from_id AS record, to_id AS basis FROM links WHERE to_id IN ({}) "
                                    "AND kind IN ('derives', 'reports')", past)):
        if row["record"] in past:
            basis.setdefault(row["record"], set()).add(row["basis"])
        else:
            left.append(row["basis"])
    found = set()
    while left:
        finding = left.pop()
        if finding not in found:
            found.add(finding)
            left += basis.get(finding, ())
    return found


def links_at(connection, end, ids, kinds):
    """Return the links of these kinds whose `end` is one of the records, oldest first."""
    found = select(connection, "SELECT * FROM current_links WHERE {} IN ({{}}) AND kind IN ({})".format(
        end, ", ".join("'{}'".format(kind) for kind in kinds)), ids)
    return sorted(found, key=lambda row: row["position"])


def sources_of(connection, passages):
    return {row["passage_id"]: row["source_id"] for row in select(
        connection, """SELECT passage_id, source_id FROM passages JOIN source_revisions USING (source_revision_id)
            WHERE passage_id IN ({})""", passages)}


def inherited_sources(connection, passages):
    """Return the source of each passage that names no origin of its own."""
    named = {row["from_id"] for row in links_at(connection, "from_id", passages, ("reports", "derives"))}
    return sources_of(connection, set(passages) - named)


def studies_of(connection, passages):
    """Map each passage to every study that its content goes back to."""
    origins, frontier = {}, set(passages)
    while frontier:
        found = {record: set() for record in frontier}
        for row in links_at(connection, "from_id", frontier, ("reports", "derives")):
            found[row["from_id"]].add(row["to_id"])
        for passage, source in inherited_sources(connection, of_type(frontier, "fnd", "seg")).items():
            found[passage].add(source)
        studies = of_type(frontier, "std")
        for row in links_at(connection, "from_id", studies, ("supersedes",)):
            found[row["from_id"]].add(row["to_id"])
        for row in links_at(connection, "to_id", studies, ("supersedes",)):
            found[row["to_id"]].add(row["from_id"])
        origins.update(found)
        frontier = set().union(*found.values()) - set(origins)
    return {passage: of_type(reach(origins, passage), "std") for passage in passages}


def of_type(records, *prefixes):
    return {record for record in records if record[:3] in prefixes}


def reach(edges, start):
    reached, left = {start}, [start]
    while left:
        new = edges[left.pop()] - reached
        reached |= new
        left += new
    return reached


@dataclass
class Group:
    """Findings that share a study. A known group is one independent observation. A pooled one repeats other groups."""

    members: list
    studies: set
    dependence: str = "unknown"

    def absorb(self, other):
        self.members += other.members
        self.studies = self.studies | other.studies


def join_overlapping(behind, passages):
    """Return one group for each set of passages that shared studies connect."""
    groups, by_study = {}, {}
    for passage in passages:
        group = Group([passage], behind[passage])
        for other in {id(other): other for other in map(by_study.get, behind[passage]) if other}.values():
            group.absorb(other)
            del groups[id(other)]
        by_study.update(dict.fromkeys(group.studies, group))
        groups[id(group)] = group
    return list(groups.values())


def basis_of(connection, behind):
    """Map each passage of a `studies_of` map to its own dependence and its number of original studies. The other
    passages do not change them. The dependence is known when at least one original study is."""
    named = set().union(*behind.values())
    unknown = {row["study_id"] for row in select(
        connection, "SELECT study_id FROM studies WHERE unknown_dependence IS NOT NULL AND study_id IN ({})", named)}
    copies = {row["from_id"] for row in links_at(connection, "from_id", named, ("derives",))}
    roots = named - copies - set(replacements(connection, named))
    return {passage: ("known" if studies & roots - unknown else "unknown", len(studies & roots))
            for passage, studies in behind.items()}


def group_by_study(behind, basis):
    """Group the findings of a `studies_of` map. Let those that go back to the fewest original studies claim those
    studies first, so that a review of several trials does not merge them. Overlapping findings that tie are one group,
    so their order does not matter."""
    def rank(passage):
        dependence, breadth = basis[passage]
        return DEPENDENCE.index(dependence), breadth

    groups, owner, pooled = [], {}, {}
    for (place, _), tied in groupby(sorted(behind, key=rank), rank):
        for group in join_overlapping(behind, [found for found in tied if owner.keys().isdisjoint(behind[found])]):
            group.dependence = DEPENDENCE[place]
            owner.update(dict.fromkeys(group.studies, group))
            groups.append(group)
    for passage in behind.keys() - {member for group in groups for member in group.members}:
        repeated = {id(owner[study]): owner[study] for study in behind[passage] if study in owner}
        if len(repeated) == 1:
            next(iter(repeated.values())).absorb(Group([passage], behind[passage]))
        else:
            pooled.setdefault(frozenset(behind[passage]), Group([], behind[passage], "pooled")).members.append(passage)
    order = {passage: place for place, passage in enumerate(behind)}
    for group in [*groups, *pooled.values()]:
        group.members.sort(key=order.get)
    return sorted([*groups, *pooled.values()], key=lambda group: order[group.members[0]])


def replacements(connection, records):
    """Map each superseded record to the ones that supersede it. A finding or a segment also goes with its source."""
    records = set(records)
    sources = sources_of(connection, of_type(records, "fnd", "seg"))
    newer = {}
    for row in links_at(connection, "to_id", records | set(sources.values()), ("supersedes",)):
        newer.setdefault(row["to_id"], []).append(row["from_id"])
    found = {record: newer.get(record, []) + newer.get(sources.get(record), []) for record in records}
    return {record: later for record, later in found.items() if later}


UNLISTABLE = 4
STANDING = """coalesce((SELECT CASE WHEN source_id != coalesce(?, source_id) THEN {0}
      ELSE (links.kind = 'qualifies') + 2 * EXISTS (SELECT 1 FROM current_links AS newer
        WHERE newer.kind = 'supersedes' AND newer.to_id IN (links.from_id, source_id)) END
    FROM passages JOIN source_revisions USING (source_revision_id) WHERE passage_id = links.from_id), {0})""".format(
    UNLISTABLE)
RELIED_ON = """WITH RECURSIVE relied_on (record) AS (
      SELECT * FROM (VALUES {{}}) UNION
      SELECT CASE record WHEN from_id THEN to_id ELSE from_id END FROM relied_on CROSS JOIN current_links AS links
      ON from_id = record AND kind IN ('derives', 'reports') AND substr(to_id, 1, 3) IN ('clm', 'fnd')
        OR to_id = record AND kind = 'supports')
    SELECT links.*, {} AS standing FROM relied_on CROSS JOIN current_links AS links ON to_id = record
    WHERE kind IN ('challenges', 'qualifies')""".format(STANDING)
CONTESTED = """WITH RECURSIVE contested (record) AS (
      {} UNION
      SELECT CASE record WHEN from_id THEN to_id ELSE from_id END FROM contested CROSS JOIN current_links AS links
      ON to_id = record AND kind IN ('derives', 'reports') AND substr(from_id, 1, 3) IN ('clm', 'fnd')
        OR from_id = record AND kind = 'supports')"""
LEADING = CONTESTED + """
    SELECT record AS finding FROM contested WHERE substr(record, 1, 3) = 'fnd'
      AND NOT EXISTS (SELECT 1 FROM replaced_findings WHERE finding_id = record AND part != {full}) UNION
    SELECT from_id FROM contested CROSS JOIN current_links AS links ON to_id = record
    WHERE substr(record, 1, 3) = 'clm' AND substr(from_id, 1, 3) = 'fnd'
      AND kind IN ('supports', 'challenges', 'qualifies')"""
LEADING_FINDINGS = LEADING.format(
    "SELECT to_id FROM current_links AS links WHERE kind IN ('challenges', 'qualifies') AND {} = ?".format(STANDING),
    full=FULL_PART)
LEADING_PASSAGES = """WITH leading AS ({})
    SELECT passage_no FROM leading CROSS JOIN passages ON passage_id = finding UNION
    SELECT other.passage_no FROM leading CROSS JOIN passages AS found ON found.passage_id = finding
    CROSS JOIN passages AS other ON other.source_revision_id = found.source_revision_id
      AND other.channel = found.channel AND other.first <= found.last AND other.last >= found.first
    WHERE NOT EXISTS (SELECT 1 FROM findings WHERE finding_id = other.passage_id)"""
LEADS_TO_OPPOSITION = LEADING_PASSAGES.format(LEADING_FINDINGS)
LEADS_TO_RECORD = LEADING_PASSAGES.format(LEADING.format("VALUES (?)", full=FULL_PART))


def opposition_to(connection, records, source_id=None):
    """Return each challenge and qualification of these records or of anything that they rely on. The standing says how
    much a row should be a hit. A challenge comes before a qualification, and a current one before a replaced one. A row
    that no hit can show, because it comes from a claim or from outside the source, comes last."""
    records, found = list(records), {}
    for start in range(0, len(records), ID_BATCH):
        batch = records[start:start + ID_BATCH]
        for row in connection.execute(RELIED_ON.format(", ".join(["(?)"] * len(batch))), (*batch, source_id)):
            found[row["position"]] = row
    return [found[position] for position in sorted(found)]


def count_opposition(rows, every):
    """Count the opposing records, and those that `every` adds. It holds rows that count if nothing was replaced."""
    now, full = ({kind: {row["from_id"] for row in found if row["kind"] == kind} for kind in OPPOSES}
                 for found in (rows, every))
    counts, aside = {kind: len(now[kind]) for kind in OPPOSES}, {kind: len(full[kind] - now[kind]) for kind in OPPOSES}
    if any(aside.values()):
        return {**counts, "set_aside": aside, "note": SET_ASIDE}
    return counts if any(counts.values()) else {**counts, "note": NO_OPPOSITION}


def describe_studies(connection, studies):
    rows = select(connection, "SELECT rowid, * FROM studies WHERE study_id IN ({})", studies)
    return [{"study_id": row["study_id"], "study": row["name"], "text": row["text"],
             **({"unknown_dependence": row["unknown_dependence"]} if row["unknown_dependence"] else {})}
            for row in sorted(rows, key=lambda row: row["rowid"])]


def describe(connection, library, revision, record):
    """Return what a reader needs to know about one record of any type."""
    kind, table, column = RECORDS[record[:3]]
    if kind == "finding":
        hit = search.describe_hit(connection, library, revision, record, None)
        shown = {name: hit[name] for name in (
            "kind", "text", "conditions", "limits", "quote_check", "locator", "title", "source_id",
            "source_revision_id", "source_revision", "later_revision", "truncated", "replaced") if name in hit}
    elif kind == "source":
        latest = connection.execute(
            "SELECT source_revision_id FROM source_revisions WHERE source_id = ? ORDER BY revision DESC LIMIT 1",
            (record,)).fetchone()
        source = search.describe_source(connection, library, latest["source_revision_id"])
        shown = {name: source[name] for name in ("title", "locator", "source_revision_id")}
    else:
        row = connection.execute("SELECT * FROM {} WHERE {} = ?".format(table, column), (record,)).fetchone()
        shown = {name: row[name] for name in row.keys() if name not in (column, "revision")}
    later = replacements(connection, [record])
    return {"id": record, "type": kind, **shown, **({"superseded_by": later[record]} if later else {})}


def weigh(connection, library, revision, claim, limit):
    """Set out one claim with its evidence by study. Only the support can be cut short."""
    def bearing():
        supports = links_at(connection, "to_id", [claim["claim_id"]], ("supports",))
        return supports, opposition_to(connection, [claim["claim_id"]]), links_at(
            connection, "to_id", {row["from_id"] for row in supports}, ("supersedes",))

    supports, opposing, _ = found = bearing()
    every = if_nothing_replaced(connection, bearing, found)
    replaced = replacements(connection, [row["from_id"] for row in supports])

    def gather(rows):
        origins = list(dict.fromkeys(row["from_id"] for row in rows))
        behind = studies_of(connection, [origin for origin in origins if origin.startswith("fnd")])
        groups = group_by_study(behind, basis_of(connection, behind))
        groups.sort(key=lambda group: DEPENDENCE.index(group.dependence))
        return groups, [origin for origin in origins if origin.startswith("clm")]

    def show(rows, groups, arguments, most=None):
        reasons = {}
        for row in rows:
            against = {} if row["kind"] == "supports" else {"against": row["to_id"]}
            reasons.setdefault(row["from_id"], []).append({
                "link_id": row["link_id"], "reason": row["reason"], "author": row["author"], **against})
        shown = [(describe_studies(connection, group.studies), group.dependence, group.members)
                 for group in groups] + [([], "argument", [argument]) for argument in arguments]
        return [{"studies": studies, "dependence": dependence, "evidence": [
            {**describe(connection, library, revision, member), "links": reasons[member]}
            for member in members[:most]], "evidence_not_listed": len(members) - len(members[:most])}
            for studies, dependence, members in shown]

    groups, arguments = gather(supports)
    counted, _ = gather([row for row in supports if row["from_id"] not in replaced])
    later = replacements(connection, [claim["claim_id"]])
    return {"claim_id": claim["claim_id"], "claim": claim["name"], "text": claim["text"], "scope": claim["scope"],
            "superseded_by": later.get(claim["claim_id"], []),
            "independent_studies": sum(group.dependence == "known" for group in counted),
            "unknown_dependence": sum(group.dependence == "unknown" for group in counted),
            "supports": show(supports, groups[:limit], arguments[:max(0, limit - len(groups))], EVIDENCE_LIMIT),
            "supports_not_listed": max(0, len(groups) + len(arguments) - limit),
            **{kind: show(rows, *gather(rows)) for kind in OPPOSES
               for rows in [[row for row in opposing if row["kind"] == kind]]},
            "opposition": count_opposition(opposing, every[1]),
            **describe_set_aside(connection, found, every, limit)}, {row["from_id"] for row in [*supports, *opposing]}


def describe_unread(connection, library, cited):
    """List the ranges that nobody has read, first those of the sources that the answer rests on."""
    revisions = {row["source_revision_id"] for row in select(
        connection, """SELECT source_revision_id FROM source_revisions WHERE source_id IN (
            SELECT source_id FROM passages JOIN source_revisions USING (source_revision_id)
            WHERE passage_id IN ({}))""", of_type(cited, "fnd"))}
    entries = [entry for entry in search.survey(connection, search.LATEST)
               if entry["unread"] or entry["state"] == "unknown extent"]
    entries.sort(key=lambda entry: entry["source_revision_id"] not in revisions)
    listed = []
    for entry in entries[:UNREAD_LIMIT]:
        source = search.describe_source(connection, library, entry["source_revision_id"])
        listed.append({**{name: source[name] for name in ("source_id", "title", "locator")},
                       "cited": entry["source_revision_id"] in revisions,
                       **{name: entry[name] for name in ("source_revision_id", "state", "unread", "gaps")}})
    return {"sources": listed, "not_listed": len(entries) - len(listed)}


def run_dossier(arguments):
    library = root.find(arguments.library)
    with store.reading(library) as (connection, revision):
        set_replaced_apart(connection)
        questions = connection.execute("""SELECT question_id, name AS question, text, (
            SELECT count(*) FROM claims WHERE claims.question_id = questions.question_id) AS claims
            FROM questions ORDER BY rowid""").fetchall()
        if arguments.question is None:
            return {**library.describe(revision), "questions": [dict(row) for row in questions]}
        chosen = next((row for row in questions if arguments.question.lower() in (
            row["question_id"], row["question"])), None)
        if chosen is None:
            raise Refusal(3, "{} has no question {!r}".format(library.name, arguments.question),
                          questions=[row["question"] for row in questions])
        rows = connection.execute("SELECT * FROM claims WHERE question_id = ? ORDER BY rowid",
                                  (chosen["question_id"],)).fetchall()
        weighed = [weigh(connection, library, revision, row, arguments.limit) for row in rows]
        excluded = connection.execute("SELECT * FROM exclusions WHERE question_id = ? ORDER BY rowid",
                                      (chosen["question_id"],)).fetchall()
        return {**library.describe(revision),
                **{name: chosen[name] for name in ("question_id", "question", "text")},
                "claims": [claim for claim, _ in weighed],
                "exclusions": [{"record": row["record_id"], "reason": row["reason"], "author": row["author"], **{
                    name: value for name, value in describe(connection, library, revision, row["record_id"]).items()
                    if name in ("title", "locator", "text", "replaced")}} for row in excluded],
                "unread": describe_unread(connection, library, set().union(*(cited for _, cited in weighed)))}


def walk(connection, start, toward_basis):
    """Follow every link from the record in one direction. Each link is one step, so a cycle ends."""
    ends = (("from_id", DEPENDS_ON, "to_id"), ("to_id", BEARS_ON, "from_id")) if toward_basis else         (("from_id", BEARS_ON, "to_id"), ("to_id", DEPENDS_ON, "from_id"))
    steps, reached, frontier, depth = {}, {start}, {start}, 0
    while frontier:
        depth, found = depth + 1, set()
        for here, kinds, there in ends:
            for row in links_at(connection, here, frontier, kinds):
                found.add(row[there])
                steps.setdefault(row["link_id"], {
                    "depth": depth, "from": row["from_id"], "kind": row["kind"], "to": row["to_id"],
                    "reason": row["reason"], "author": row["author"], "link_id": row["link_id"],
                    "added_in_revision": row["revision"]})
        for origin, kind, target, reason in belongings(connection, frontier, toward_basis):
            found.add(target if origin in frontier else origin)
            steps.setdefault((origin, target), {"depth": depth, "from": origin, "kind": kind, "to": target,
                                                "reason": reason, "author": None, "link_id": None,
                                                "added_in_revision": None})
        frontier = found - reached
        reached |= found
    return list(steps.values()), reached


def belongings(connection, records, toward_basis):
    """Yield the steps that follow from how records are stored and not from a link."""
    if toward_basis:
        read_in = inherited_sources(connection, of_type(records, "fnd"))
        answers = select(connection, "SELECT claim_id, question_id FROM claims WHERE question_id IN ({})",
                         of_type(records, "qst"))
    else:
        linked = [row["finding_id"] for row in select(
            connection, """SELECT finding_id FROM source_revisions JOIN packets USING (source_revision_id)
                JOIN findings USING (packet_id) WHERE source_id IN ({}) AND (
                  EXISTS (SELECT 1 FROM current_links WHERE from_id = finding_id) OR
                  EXISTS (SELECT 1 FROM current_links WHERE to_id = finding_id))""", of_type(records, "src"))]
        read_in = inherited_sources(connection, linked)
        answers = select(connection, "SELECT claim_id, question_id FROM claims WHERE claim_id IN ({})",
                         of_type(records, "clm"))
    for finding, source in read_in.items():
        yield finding, "read in", source, "The finding was read in this source."
    for row in answers:
        yield row["claim_id"], "answers", row["question_id"], "The claim is an answer to this question."


def run_trace(arguments):
    library = root.find(arguments.library)
    with store.reading(library) as (connection, revision):
        start = resolve(connection, library, arguments.record)
        set_replaced_apart(connection, start)

        def follow():
            (basis, below), (effects, above) = (walk(connection, start, toward) for toward in (True, False))
            return basis, effects, sorted(links_at(connection, "to_id", below | above, OPPOSES),
                                          key=lambda row: OPPOSES.index(row["kind"]))

        basis, effects, opposing = found = follow()
        every = if_nothing_replaced(connection, follow, found)
        listed = {"basis": basis[:arguments.limit], "effects": effects[:arguments.limit]}
        shown = [outline(row) for row in opposing[:arguments.limit]]
        mentioned = dict.fromkeys(step[end] for step in [*listed["basis"], *listed["effects"], *shown]
                                  for end in ("from", "to"))
        return {**library.describe(revision), "record": describe(connection, library, revision, start), **listed,
                "opposition": {**count_opposition(opposing, every[2]), "links": shown},
                **describe_set_aside(connection, found, every, arguments.limit),
                "not_listed": {"basis": len(basis) - len(listed["basis"]),
                               "effects": len(effects) - len(listed["effects"]),
                               "opposition": len(opposing) - len(shown)},
                "records": [describe(connection, library, revision, record) for record in mentioned]}


def borne_on(connection, passages):
    """Return the findings among and inside these passages, then the claims that those findings bear on."""
    inside = [row["finding_id"] for row in select(connection, """SELECT finding_id FROM passages AS segments
        JOIN passages AS other ON other.source_revision_id = segments.source_revision_id
          AND other.channel = segments.channel AND other.first <= segments.last AND other.last >= segments.first
        JOIN findings ON finding_id = other.passage_id WHERE segments.passage_id IN ({})
          AND finding_id NOT IN (SELECT finding_id FROM replaced_findings WHERE part != ?)""",
        of_type(passages, "seg"), (FULL_PART,))]
    touched = dict.fromkeys([passage for passage in passages if passage.startswith("fnd")] + inside)
    touched.update(dict.fromkeys(
        row["to_id"] for row in links_at(connection, "from_id", touched, BEARS_ON) if row["to_id"].startswith("clm")))
    return touched


def find_opposition(connection, passages, source_id):
    """Return what these passages touch, all opposition to it, and the rows of it that can be the linked hit, best
    first. Those rows share the best standing. Rows against the matched findings leave out the rows that only count
    against another finding in a matched segment."""
    touched = borne_on(connection, passages)
    opposing = opposition_to(connection, touched, source_id)
    standing = min((row["standing"] for row in opposing), default=None)
    best, matched = [row for row in opposing if row["standing"] == standing], of_type(passages, "fnd")
    if len(best) > 1 and matched and matched != of_type(touched, "fnd"):
        direct = {row["position"] for row in opposition_to(connection, borne_on(connection, matched), source_id)}
        best = [row for row in best if row["position"] in direct] or best
    place = {record: number for number, record in enumerate(touched)}
    best.sort(key=lambda row: (place.get(row["to_id"], len(place)), row["position"]))
    return touched, opposing, best


def claims_against(connection, row, touched):
    """Return the claims that an opposing row counts against, among those that the matches behind it bear on."""
    contested = {record for record, in connection.execute(
        CONTESTED.format("VALUES (?)") + " SELECT record FROM contested", (row["to_id"],))}.intersection(touched)
    bearing = links_at(connection, "from_id", of_type(contested, "fnd"), BEARS_ON)
    return of_type({row["to_id"]} | contested | {link["to_id"] for link in bearing}, "clm")


def expand_segments(connection, lead_nos, lead_spans):
    """Return sorted finding and overlapping segment passage numbers for one standing."""
    candidates = set(lead_nos)
    for (source_revision_id, channel), spans in lead_spans.items():
        merged = []
        for first, last in sorted(spans):
            if merged and first <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], last))
            else:
                merged.append((first, last))
        starts = [first for first, _ in merged]
        for segment in connection.execute(
                """SELECT passage_no, first, last FROM passages
                   WHERE source_revision_id = ? AND channel = ? AND first <= ? AND last >= ?
                     AND NOT EXISTS (SELECT 1 FROM findings WHERE finding_id = passage_id)""",
                (source_revision_id, channel, merged[-1][1], merged[0][0])):
            index = bisect.bisect_right(starts, segment["last"]) - 1
            if index >= 0 and merged[index][1] >= segment["first"]:
                candidates.add(segment["passage_no"])
    return sorted(candidates)


def find_stronger(connection, best, source_id, nearby_nos, remaining):
    """Return opposition that another match leads to and that is stronger than the best behind the hits, or None. The
    row holds the passages that led to it and the records that they touch. Try the next matches first. For sparse opposition, walk once from the
    recorded opposing links and reuse the candidate set without repeating full-text scans."""
    def behind(passages):
        touched, _, best = find_opposition(connection, passages, source_id)
        return {**best[0], "passages": passages, "touched": touched} if best else None

    def behind_number(passage_no):
        row = connection.execute("SELECT passage_id FROM passages WHERE passage_no = ?", (passage_no,)).fetchone()
        return behind([row["passage_id"]]) if row else None

    bound, stronger = best["standing"] if best else UNLISTABLE + 1, None
    if not bound or not nearby_nos and not remaining:
        return None
    opposing_count = connection.execute(
        "SELECT count(*) FROM (SELECT 1 FROM current_links WHERE kind IN ('challenges', 'qualifies') LIMIT ?)",
        (SPARSE_OPPOSING_CAP + 1,)).fetchone()[0]
    if not opposing_count:
        return None
    if opposing_count <= SPARSE_OPPOSING_CAP:
        recorded = connection.execute("SELECT DISTINCT {} AS standing FROM current_links AS links WHERE kind IN "
                                      "('challenges', 'qualifies') ORDER BY standing".format(STANDING), (source_id,)).fetchall()
        standings = [row["standing"] for row in recorded if row["standing"] < bound]
        if not standings:
            return None
        nearby_cache = {}

        def nearby_rows(chunk):
            missing = [number for number in chunk if number not in nearby_cache]
            if missing:
                for row in select(
                        connection,
                        "SELECT passage_no, passage_id, source_revision_id, channel, first, last "
                        "FROM passages WHERE passage_no IN ({})", missing):
                    nearby_cache[row["passage_no"]] = row
            return nearby_cache

        def matches_standing(row, lead_nos, lead_spans):
            if row["passage_no"] in lead_nos:
                return True
            if not row["passage_id"].startswith("seg"):
                return False
            spans = lead_spans.get((row["source_revision_id"], row["channel"]))
            return bool(spans) and any(first <= row["last"] and last >= row["first"] for first, last in spans)

        for standing in standings:
            findings = [row[0] for row in connection.execute(LEADING_FINDINGS, (source_id, standing))]
            if not findings:
                continue
            if source_id is not None:
                rows = select(
                    connection,
                    "SELECT passage_no, source_revision_id, channel, first, last "
                    "FROM passages JOIN source_revisions USING (source_revision_id) "
                    "WHERE passage_id IN ({}) AND source_id = ?", findings, (source_id,))
            else:
                rows = select(
                    connection,
                    "SELECT passage_no, source_revision_id, channel, first, last "
                    "FROM passages WHERE passage_id IN ({})", findings)
            lead_nos, lead_spans = set(), {}
            for row in rows:
                lead_nos.add(row["passage_no"])
                lead_spans.setdefault((row["source_revision_id"], row["channel"]), []).append(
                    (row["first"], row["last"]))
            if not lead_nos:
                continue
            if nearby_nos:
                first_batch = nearby_nos[:NEARBY_BATCH]
                info = nearby_rows(first_batch)
                matched = [info[number]["passage_id"] for number in first_batch
                           if matches_standing(info[number], lead_nos, lead_spans)]
                if matched:
                    return behind(matched)
                if len(nearby_nos) > NEARBY_BATCH:
                    rest_batch = nearby_nos[NEARBY_BATCH:]
                    info = nearby_rows(rest_batch)
                    for number in rest_batch:
                        if matches_standing(info[number], lead_nos, lead_spans):
                            return behind([info[number]["passage_id"]])
            if remaining:
                found = remaining.best(expand_segments(connection, lead_nos, lead_spans), len(nearby_nos))
                if found is not None:
                    return behind_number(found)
        return None

    first_batch = nearby_nos[:NEARBY_BATCH]
    if first_batch:
        ids = {row["passage_no"]: row["passage_id"] for row in select(
            connection, "SELECT passage_no, passage_id FROM passages WHERE passage_no IN ({})", first_batch)}
        near = behind([ids[number] for number in first_batch])
        if near and near["standing"] < bound:
            bound, stronger = near["standing"], near
    if not bound:
        return stronger
    if not remaining and len(nearby_nos) > NEARBY_BATCH:
        rest_batch = nearby_nos[NEARBY_BATCH:]
        ids = {row["passage_no"]: row["passage_id"] for row in select(
            connection, "SELECT passage_no, passage_id FROM passages WHERE passage_no IN ({})", rest_batch)}
        for number in rest_batch:
            near = behind([ids[number]])
            if near and near["standing"] < bound:
                bound, stronger = near["standing"], near
                if not bound:
                    return stronger
    if remaining and bound:
        recorded = connection.execute("SELECT DISTINCT {} AS standing FROM current_links AS links WHERE kind IN "
                                      "('challenges', 'qualifies') ORDER BY standing".format(STANDING), (source_id,)).fetchall()
        in_source = {row[0] for row in connection.execute(search.IN_SOURCE, (source_id,))} if source_id else None
        for standing in (row["standing"] for row in recorded if row["standing"] < bound):
            candidates = sorted(row[0] for row in connection.execute(LEADS_TO_OPPOSITION, (source_id, standing))
                                if in_source is None or row[0] in in_source)
            found = remaining.best(candidates, len(first_batch))
            if found is not None:
                return behind_number(found)
    return stronger


def lost_opposition(connection, recorded, counted, nearby_nos, remaining):
    """Return the recorded rows of opposing records that oppose nothing now that a match leads to. A record that is not
    among the counted rows, because the search shows only the first of several challenges, is not lost."""
    counted, targets, reached = {(row["from_id"], row["kind"]) for row in counted}, {}, {}
    rows = [row for row in recorded if (row["from_id"], row["kind"]) not in counted]
    for row in links_at(connection, "from_id", {row["from_id"] for row in rows}, OPPOSES):
        targets.setdefault((row["from_id"], row["kind"]), []).append(row["to_id"])

    def is_reached(target):
        if target not in reached:
            leading = {row[0] for row in connection.execute(LEADS_TO_RECORD, (target,))}
            reached[target] = not leading.isdisjoint(nearby_nos) or (
                remaining is not None and remaining.includes_any(leading))
        return reached[target]
    return [row for row in rows if not any(map(is_reached, targets.get((row["from_id"], row["kind"]), ())))]


def connect_hits(connection, library, revision, hits, limit, source_id, nearby_nos, remaining):
    """Say what each hit bears on and which study it is from. Make room for a challenge that is not among the hits."""
    shown = [hit["id"] for hit in hits]

    def find():
        touched, opposing, best = find_opposition(connection, shown, source_id)
        return touched, opposing, best, find_stronger(
            connection, best[0] if best else None, source_id, nearby_nos, remaining)

    def find_recorded():
        """Take all opposition to the passages behind both choices, because old links can change what is chosen."""
        passages = [passage for row in (stronger, find()[3]) if row for passage in row["passages"]]
        return opposition_to(connection, borne_on(connection, shown + passages), source_id)

    touched, opposing, best, stronger = find()
    opposing = opposing + [stronger] if stronger else opposing
    lost = lost_opposition(connection, if_nothing_replaced(connection, find_recorded, []), opposing,
                           nearby_nos, remaining)
    if stronger:
        best = [stronger]
        touched.update(dict.fromkeys(claims_against(connection, stronger, stronger["touched"])))
    if limit > 1 and best and best[0]["standing"] < UNLISTABLE and not any(row["from_id"] in shown for row in best):
        hits = hits[:limit - 1] + [search.describe_hit(connection, library, revision, best[0]["from_id"], "linked")]

    evidence = [hit["id"] for hit in hits if hit["role"] != "synthesis"]
    behind = studies_of(connection, evidence)
    basis = basis_of(connection, behind)
    named = describe_studies(connection, set().union(*behind.values()))
    unknown = {study["study_id"]: {"study": study["study"], "reason": study["unknown_dependence"]}
               for study in named if "unknown_dependence" in study}

    def name_of(ids):
        return ", ".join(study["study"] for study in named if study["study_id"] in ids) or None

    own = {hit: {"study": name_of(behind[hit]), "dependence": basis[hit][0], "unknown_studies": [
        entry for study, entry in unknown.items() if study in behind[hit]]} for hit in evidence}
    studies = []
    for group in group_by_study(behind, basis):
        name = name_of(group.studies)
        if name:
            studies.append({"study": name, "dependence": group.dependence, "hits": group.members})
    without = [hit for hit in evidence if own[hit]["study"] is None]
    if without:
        studies.append({"study": None, "dependence": "unknown", "hits": without})
    relations, later = {}, replacements(connection, [hit["id"] for hit in hits])
    names = {row["record_id"]: row["name"] for row in select(
        connection, "SELECT record_id, name FROM named_records WHERE record_id IN ({})", of_type(touched, "clm"))}
    for row in links_at(connection, "from_id", evidence, BEARS_ON):
        relations.setdefault(row["from_id"], []).append({
            "kind": row["kind"], "to": names.get(row["to_id"], row["to_id"]), "reason": row["reason"]})
    questions = select(connection, """SELECT DISTINCT questions.rowid, questions.name FROM claims
        JOIN questions USING (question_id) WHERE claim_id IN ({})""", of_type(touched, "clm"))
    return {"hits": [{**hit, **own.get(hit["id"], {"study": None, "dependence": None, "unknown_studies": []}),
                      "relations": relations.get(hit["id"], []), "superseded_by": later.get(hit["id"], [])}
                     for hit in hits],
            "studies": studies,
            "opposition": {"questions": list(dict.fromkeys(row["name"] for row in sorted(questions, key=tuple))),
                           **count_opposition(opposing, lost)}}


def register(commands):
    linking = commands.add_parser("link", help="save studies, questions, claims, and the links between records",
                                  description=(
        "The file holds one JSON object: {author, studies: [{name, text, unknown_dependence}], questions: [{name, "
        "text}], claims: [{name, question, text, scope}], links: [{from, kind, to, reason}], exclusions: [{question, "
        "record, reason}]}. Every part but the author is optional. A link and an exclusion name a record by its ID or "
        "its name. Findings and claims support, challenge, or qualify a claim or a finding. A source or a finding "
        "reports a study, a source, or a finding. A record derives from or supersedes another of its own type. A "
        "dispute reaches another finding only over a link between the two findings. Record that one relies on the "
        "other in one of two ways. Let the other support it, which keeps the studies of its source. Or let it derive "
        "from or report the other, which gives it the studies of the other and not those of its source. A finding "
        "that only disputes another needs just the challenge. A source that reports a finding shows where its "
        "studies come from and carries no dispute. Give a study unknown_dependence, with the reason, when nobody can "
        "tell whether it repeats another study. "
        "Everything in the file is saved together, or nothing."))
    linking.add_argument("file", type=Path)
    root.library_option(linking)
    root.revision_option(linking)
    linking.set_defaults(run=run_link)

    weighing = commands.add_parser("dossier", help="set out the evidence for and against the answers to a question",
                                   description=(
        "Without --question, list the questions. With it, show each claim that answers the question: how many "
        "independent studies support it, the evidence by study, every study that challenges or qualifies it or what "
        "it relies on, what was excluded earlier, and what nobody has read yet. A finding with no known study is "
        "listed and never counted. Neither is a finding that pools studies which other findings report on their own."))
    root.library_option(weighing)
    weighing.add_argument("--question", metavar="NAME", help="name or ID of a question")
    weighing.add_argument("--limit", type=root.count, default=20, help="how many supporting studies to list per claim")
    weighing.set_defaults(run=run_dossier)

    tracing = commands.add_parser("trace", help="follow the links from one record both ways, with the reasons",
                                  description=(
        "The basis is what the record rests on, back to the studies. The effects are what rests on the record. The "
        "opposition lists each challenge and qualification of any record on the way. The way goes through sources, so "
        "it can list a dispute that does not count against the record. The dossier shows what counts against a claim."))
    tracing.add_argument("record", help="name of a study, claim, or question, or the ID of any linked record")
    root.library_option(tracing)
    tracing.add_argument("--limit", type=root.count, default=100, help="how many steps to list in each direction")
    tracing.set_defaults(run=run_trace)
