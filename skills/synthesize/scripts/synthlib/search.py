"""Search the passages of one library, open any record by its ID, and report what is still unread."""

from functools import cached_property
import itertools
import json
import math
import re
import sqlite3
import unicodedata

from . import Refusal, links, root, semantic, store

TEXT_LIMIT, GAP_LIMIT, NEARBY, CANDIDATE_INLINE = 1500, 10, 150, 5000
STATES = ("unread", "partial", "unknown extent", "read", "synthesis")
LATEST = """NOT EXISTS (SELECT 1 FROM source_revisions AS later WHERE later.source_id = source_revisions.source_id
    AND later.revision > source_revisions.revision)"""


def index_new_passages(connection):
    """A Python without FTS5 leaves the index behind. The next writer that has FTS5 catches it up. An index that this
    call creates takes every passage, because the counter can outlast a lost index."""
    try:
        created = not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'passage_index'").fetchone()
        connection.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS passage_index
            USING fts5(heading, body, content='searchable', content_rowid='passage_no')""")
        connection.execute("""INSERT INTO passage_index (rowid, heading, body) SELECT passage_no, heading, body
            FROM searchable WHERE passage_no > CASE WHEN ? THEN 0 ELSE (SELECT indexed_through FROM text_index) END""",
            (created,))
    except sqlite3.OperationalError as error:
        if "no such module" not in str(error):
            raise
        return
    connection.execute("UPDATE text_index SET indexed_through = (SELECT coalesce(max(passage_no), 0) FROM passages)")


def require(connection, library, table, column, value):
    row = connection.execute("SELECT * FROM {} WHERE {} = ?".format(table, column), (value,)).fetchone()
    if row is None:
        raise Refusal(3, "{} has no record {}".format(library.name, value))
    return row


def passage_text(connection, source_revision_id, anchor):
    """Return the text of every segment the anchor touches, cut to its lines where possible, and the part of that text
    that is surely inside the anchor. Both are None when text is missing."""
    units = {extent["channel"]: extent["unit"] for extent in extents_of(connection, source_revision_id)}
    around, inside = [], []
    for row in overlapping_segments(connection, source_revision_id, anchor):
        if row["text"] is None:
            return None, None
        lines = row["text"].split("\n")
        if row["first"] < anchor["first"] or row["last"] > anchor["last"]:
            if units[anchor["channel"]] != "line" or len(lines) != row["last"] - row["first"] + 1:
                around += lines
                continue
            lines = lines[max(0, anchor["first"] - row["first"]):anchor["last"] - row["first"] + 1]
        around += lines
        inside += lines
    return ("\n".join(around), "\n".join(inside)) if around else (None, None)


def overlapping_segments(connection, source_revision_id, anchor):
    return connection.execute(
        """SELECT * FROM passages WHERE source_revision_id = ? AND channel = ? AND first <= ? AND last >= ?
           AND NOT EXISTS (SELECT 1 FROM findings WHERE finding_id = passage_id) ORDER BY first""",
        (source_revision_id, anchor["channel"], anchor["last"], anchor["first"])).fetchall()


def describe_source(connection, library, source_revision_id):
    row = connection.execute(
        """SELECT source_id, source_revision_id, label AS source_revision, title, author, published, role, origin,
             access,
             (SELECT locator FROM locators WHERE locators.source_id = this.source_id ORDER BY rowid LIMIT 1) AS locator,
             (SELECT source_revision_id FROM source_revisions AS later WHERE later.source_id = this.source_id
              AND later.revision > this.revision ORDER BY later.revision DESC LIMIT 1) AS later_revision
           FROM source_revisions AS this WHERE source_revision_id = ?""", (source_revision_id,)).fetchone()
    return dict(row)


def describe_original(library, revision):
    if revision["stored_file"] is None:
        return {"state": "not kept"}
    path = library.sources / revision["stored_file"]
    if not path.is_file():
        return {"state": "missing", "path": str(path)}
    same = store.file_digest(path) == revision["content_sha256"]
    return {"state": "kept" if same else "changed", "path": str(path)}


def describe_passage(connection, passage_id):
    row = connection.execute(
        """SELECT passage_id AS id, passages.source_revision_id, channel, unit, passages.first, passages.last, region,
             heading, text, kind, conditions, limits, quote_check, packet_id AS receipt_id,
             passages.revision AS added_in_revision
           FROM passages JOIN extents USING (source_revision_id, channel) LEFT JOIN findings ON finding_id = passage_id
           WHERE passage_id = ?""", (passage_id,)).fetchone()
    passage = {name: row[name] for name in row.keys() if name not in ("channel", "unit", "first", "last", "region")}
    passage["type"] = "finding" if row["kind"] else "segment"
    passage["anchor"] = {name: row[name] for name in ("channel", "unit", "first", "last", "region")}
    if not row["kind"]:
        for name in ("kind", "conditions", "limits", "quote_check", "receipt_id"):
            del passage[name]
    return passage


def outline(row):
    return {"id": row["passage_id"], **{name: row[name] for name in ("channel", "first", "last", "heading")}}


def open_passage(connection, library, row):
    passage = describe_passage(connection, row["passage_id"])
    revision = require(connection, library, "source_revisions", "source_revision_id", row["source_revision_id"])
    around = {**passage["anchor"], "first": row["first"] - 1, "last": row["last"] + 1}
    context = [{**outline(part), "text": part["text"]}
               for part in overlapping_segments(connection, row["source_revision_id"], around)
               if part["passage_id"] != row["passage_id"]]
    return {**passage, **history_mark(connection, passage.get("receipt_id")), "passages": context, "source": {
        **describe_source(connection, library, row["source_revision_id"]),
        "original": describe_original(library, revision)}}


def open_source_revision(connection, library, row):
    key = (row["source_revision_id"],)
    segments = connection.execute(
        """SELECT * FROM passages WHERE source_revision_id = ?
           AND NOT EXISTS (SELECT 1 FROM findings WHERE finding_id = passage_id) ORDER BY passage_no""", key)
    receipts = connection.execute("SELECT packet_id FROM packets WHERE source_revision_id = ? ORDER BY rowid", key)
    return {"source": {**describe_source(connection, library, row["source_revision_id"]),
                       "original": describe_original(library, row)},
            "extent": extents_of(connection, row["source_revision_id"]),
            "segments": [outline(part) for part in segments],
            "receipts": [receipt["packet_id"] for receipt in receipts]}


def open_source(connection, library, row):
    key = (row["source_id"],)
    revisions = connection.execute(
        "SELECT source_revision_id FROM source_revisions WHERE source_id = ? ORDER BY revision", key)
    locators = connection.execute("SELECT locator FROM locators WHERE source_id = ? ORDER BY rowid", key)
    return {"locators": [locator["locator"] for locator in locators],
            "revisions": [describe_source(connection, library, row["source_revision_id"]) for row in revisions]}


def open_packet(connection, library, row):
    findings = connection.execute("SELECT finding_id FROM findings WHERE packet_id = ? ORDER BY rowid",
                                  (row["packet_id"],))
    return {**history_mark(connection, row["packet_id"]), "packet": json.loads(row["packet"]),
            "findings": [finding["finding_id"] for finding in findings]}


def words(text):
    """Split text the way the index does, into runs of letters and digits without case or accents."""
    if not text.isascii():
        text = "".join(part for part in unicodedata.normalize("NFD", text) if not unicodedata.combining(part))
    return re.findall(r"[^\W_]+", text.lower())


def read_query(text):
    """Return the phrases that make a match exact, and every word. A query of one word or ID is its own phrase."""
    text = re.sub("[“”]", '"', text)
    quoted = re.findall(r'"([^"]*)"', text) if '"' in text else [text] if len(text.split()) == 1 else []
    every = list(dict.fromkeys(words(text)))
    if not every:
        raise Refusal(2, "the query has no letters or digits to search for")
    return [phrase for phrase in map(words, quoted) if phrase], every


IN_SOURCE = "SELECT passage_no FROM passages JOIN source_revisions USING (source_revision_id) WHERE source_id = ?"


def narrow(column, scopes):
    """Return the condition that keeps the passages that count and that every scope selects, and its values."""
    return (" AND {} NOT IN (SELECT passage_no FROM replaced_findings)".format(column)
            + "".join(" AND {} IN ({})".format(column, sql) for sql, _ in scopes),
            [value for _, values in scopes for value in values])


def fts_tiers(phrases, every, exclude_exact=True):
    """Return the exact and related FTS5 queries, omitting the related tier when every matching passage is exact."""
    exact = " AND ".join('"{}"'.format(" ".join(phrase)) for phrase in phrases) or None
    ranked = " OR ".join('"{}"'.format(word) for word in every)
    if not exact:
        return None, ranked
    if len(every) == 1 and all(len(phrase) == 1 for phrase in phrases):
        return exact, None
    return exact, "({}) NOT ({})".format(ranked, exact) if exclude_exact else ranked


def search_index(connection, phrases, every, scopes, limit):
    """Return the count and the best passages for the exact matches, then for the other matches."""
    condition, scoped = narrow("+rowid", scopes)
    where = "FROM passage_index WHERE passage_index MATCH ?" + condition
    results = []
    for expression in fts_tiers(phrases, every):
        values = (expression, *scoped)
        results.append((0, []) if expression is None else (
            connection.execute("SELECT count(*) " + where, values).fetchone()[0],
            [row["rowid"] for row in connection.execute(
                "SELECT rowid {} ORDER BY bm25(passage_index, 2.0, 1.0), rowid LIMIT ?".format(where),
                (*values, limit))]))
    return results


def best_in_ids(connection, expression, ids):
    counts, _ = narrow("+rowid", [])
    if len(ids) <= CANDIDATE_INLINE:
        row = connection.execute(
            "SELECT rowid FROM passage_index WHERE passage_index MATCH ? AND +rowid IN ({}){} "
            "ORDER BY bm25(passage_index, 2.0, 1.0), rowid LIMIT 1".format(
                ",".join(str(int(number)) for number in ids), counts),
            (expression,)).fetchone()
        return row["rowid"] if row else None
    best = None
    for start in range(0, len(ids), CANDIDATE_INLINE):
        batch = ids[start:start + CANDIDATE_INLINE]
        row = connection.execute(
            "SELECT rowid, bm25(passage_index, 2.0, 1.0) AS score FROM passage_index "
            "WHERE passage_index MATCH ? AND +rowid IN ({}){} ORDER BY score, rowid LIMIT 1".format(
                ",".join(str(int(number)) for number in batch), counts), (expression,)).fetchone()
        if row and (best is None or (row["score"], row["rowid"]) < best):
            best = (row["score"], row["rowid"])
    return best[1] if best else None


def best_candidate_in_index(connection, phrases, every, exact_count, ranked_count, checked, ids):
    """Return the highest-ranked matching passage_no among ids, skipping counts and redundant tiers."""
    if not ids:
        return None
    exact_expr, ranked_expr = fts_tiers(phrases, every, exclude_exact=False)
    if exact_expr and exact_count > checked:
        found = best_in_ids(connection, exact_expr, ids)
        if found is not None:
            return found
    if ranked_count > 0 and ranked_expr is not None:
        return best_in_ids(connection, ranked_expr, ids)
    return None


def matching_numbers(connection, phrases, every, scopes, ranked_count):
    """Return the number of every match in the index, in no useful order. A related match can share any word, so the
    related query finds the exact matches too."""
    exact_expr, ranked_expr = fts_tiers(phrases, every, exclude_exact=False)
    condition, scoped = narrow("+rowid", scopes)
    return (row["rowid"] for row in connection.execute(
        "SELECT rowid FROM passage_index WHERE passage_index MATCH ?" + condition,
        (ranked_expr if ranked_count else exact_expr, *scoped)))


def scan(connection, phrases, every, scopes, limit):
    """Find the same matches as the index by reading every passage. Its order is a simpler ranking."""
    sought, tiers, found_in = set(every), ([], []), dict.fromkeys(every, 0)
    condition, scoped = narrow("passage_no", scopes)
    for row in connection.execute("SELECT * FROM searchable WHERE true" + condition, scoped):
        fields = [words(row["heading"] or ""), words(row["body"])]
        present = sought.intersection(fields[0] + fields[1])
        if not present:
            continue
        for word in present:
            found_in[word] += 1
        spaced = [" {} ".format(" ".join(field)) for field in fields]
        exact = phrases and all(any(" {} ".format(" ".join(phrase)) in field for field in spaced) for phrase in phrases)
        counts = {word: 2 * fields[0].count(word) + fields[1].count(word) for word in present}
        tiers[0 if exact else 1].append((row["passage_no"], counts, len(fields[1])))

    def score(match):
        _, counts, length = match
        return sum(count / (count + 1 + length / 200) / math.log(2 + found_in[word]) for word, count in counts.items())
    return [(len(tier), [match[0] for match in sorted(tier, key=lambda match: (-score(match), match[0]))[:limit]])
            for tier in tiers]


def find_passages(connection, phrases, every, scopes, limit):
    indexed = connection.execute("""SELECT 1 FROM text_index WHERE indexed_through =
        (SELECT coalesce(max(passage_no), 0) FROM passages) AND EXISTS (
          SELECT 1 FROM sqlite_master WHERE name = 'passage_index')""").fetchone()
    if indexed:
        try:
            return "fts5", search_index(connection, phrases, every, scopes, limit)
        except sqlite3.OperationalError as error:
            if "no such module" not in str(error):
                raise
    return "scan", scan(connection, phrases, every, scopes, None)


def describe_hit(connection, library, revision, passage_id, label):
    passage = describe_passage(connection, passage_id)
    source = describe_source(connection, library, passage["source_revision_id"])
    anchor = passage["anchor"]
    place = "{}, {} {}-{}".format(anchor["channel"], anchor["unit"], anchor["first"], anchor["last"])
    if anchor["region"]:
        place += ", " + anchor["region"]
    hit = {"id": passage_id, "label": label, **passage, "library": library.name, "library_id": library.library_id,
           "library_revision": revision, "source_id": source["source_id"], "source_revision": source["source_revision"],
           "locator": "{} ({})".format(source["locator"], place),
           "title": source["title"], "role": source["role"], "later_revision": source["later_revision"]}
    if len(hit["text"]) > TEXT_LIMIT:
        hit.update(text=hit["text"][:TEXT_LIMIT], truncated=True)
    if connection.execute("SELECT 1 FROM replaced_findings WHERE finding_id = ?", (passage_id,)).fetchone():
        hit["replaced"] = True
    return hit


def best_candidate_in_scan(first, rest, ids):
    wanted = set(ids)
    for tier in (first, rest):
        for passage_no in tier:
            if passage_no in wanted:
                return passage_no
    return None


class RemainingMatches:
    """Every match of one query, for when some lie past the nearby ones. `best` takes candidates and the number of
    nearby matches already checked, and returns the best candidate that matches."""

    def __init__(self, best, load_numbers):
        self.best, self.load_numbers = best, load_numbers

    @cached_property
    def numbers(self):
        return frozenset(self.load_numbers())

    def includes_any(self, candidates):
        """Say whether a candidate matches. The matches are read once, when the first candidates come."""
        return bool(candidates) and not self.numbers.isdisjoint(candidates)


def take_turns(labeled, near, limit):
    """Fill the places after the exact matches with the next word match and the next semantic match in turn."""
    shown = {number: label for number, label in labeled if label == "exact"}
    turns = [("ranked", iter([number for number, label in labeled if label == "ranked"])), ("semantic", iter(near))]
    while turns and len(shown) < limit:
        label, numbers = turns.pop(0)
        number = next((number for number in numbers if number not in shown), None)
        if number is not None:
            shown[number] = label
            turns.append((label, numbers))
    return list(shown.items())


def count_wordless(connection, method, phrases, every, rest, near):
    """Count the semantic hits that no word of the query found, which the word counts leave out."""
    if method == "scan":
        return len(near.difference(rest))
    _, ranked_expr = fts_tiers(phrases, every, exclude_exact=False)
    if ranked_expr is None:
        return len(near)
    return len(near) - sum(1 for _ in links.select(
        connection, "SELECT rowid FROM passage_index WHERE +rowid IN ({}) AND passage_index MATCH ?", near,
        (ranked_expr,)))


def run_search(arguments):
    if arguments.sqlite_vec and not arguments.semantic:
        raise Refusal(2, "--sqlite-vec needs --semantic")
    phrases, every = read_query(arguments.query)
    library = root.find(arguments.library)
    added, near, vectors = 0, [], {"status": "not used", "reason": "exact matches fill the list"}
    with store.reading(library) as (connection, revision):
        if arguments.source:
            require(connection, library, "sources", "source_id", arguments.source)
        named = connection.execute(
            "SELECT passage_id FROM passages JOIN source_revisions USING (source_revision_id) "
            "WHERE passage_id = ? AND text IS NOT NULL AND source_id = coalesce(?, source_id)",
            (arguments.query.strip().lower(), arguments.source)).fetchall()
        links.set_replaced_apart(connection, named[0]["passage_id"] if named else None)
        if named:
            method, exact, ranked = "id", 1, 0
            hit_pairs, nearby_nos, remaining = [(named[0]["passage_id"], "exact")], [], None
        else:
            scopes = [(IN_SOURCE, (arguments.source,))] if arguments.source else []
            window = arguments.limit + NEARBY
            method, ((exact, first), (ranked, rest)) = find_passages(connection, phrases, every, scopes, window)
            labeled = ([(number, "exact") for number in first[:window]]
                       + [(number, "ranked") for number in rest[:window]])[:window]
            shown = labeled[:arguments.limit]
            if arguments.semantic and exact < arguments.limit:
                near, vectors = semantic.nearest(
                    connection, library, arguments.semantic, arguments.sqlite_vec, arguments.query,
                    *narrow("passage_no", scopes), arguments.limit)
                if near:
                    shown = take_turns(labeled, near, arguments.limit)
            listed = {number for number, _ in shown}
            top_ids = {row["passage_no"]: row["passage_id"] for row in links.select(
                connection, "SELECT passage_no, passage_id FROM passages WHERE passage_no IN ({})",
                listed)}
            hit_pairs = [(top_ids[number], label) for number, label in shown]
            nearby_nos = [number for number, _ in labeled if number not in listed]
            if exact + ranked > len(labeled):
                if method == "fts5":
                    remaining = RemainingMatches(
                        lambda ids, checked_nearby: best_candidate_in_index(
                            connection, phrases, every, exact, ranked, len(hit_pairs) + checked_nearby, ids),
                        lambda: matching_numbers(connection, phrases, every, scopes, ranked))
                else:
                    remaining = RemainingMatches(lambda ids, _checked: best_candidate_in_scan(first, rest, ids),
                                                 lambda: itertools.chain(first, rest))
            else:
                remaining = None
        hits = [describe_hit(connection, library, revision, passage_id, label)
                for passage_id, label in hit_pairs]
        connected = links.connect_hits(
            connection, library, revision, hits, arguments.limit, arguments.source, nearby_nos, remaining)
        if near:
            kept = {hit["id"] for hit in connected["hits"] if hit["label"] == "semantic"}
            added = count_wordless(connection, method, phrases, every, rest,
                                   {number for number, passage_id in top_ids.items() if passage_id in kept})
            vectors["added"] = added
        unfinished = describe_unfinished(connection, library, arguments.source)
    return {**library.describe(revision), "query": arguments.query, "method": method,
            "counts": {"exact": exact, "ranked": ranked + added},
            **({"vectors": vectors} if arguments.semantic else {}), **connected, "unfinished": unfinished}


def extents_of(connection, source_revision_id):
    return [dict(row) for row in connection.execute(
        "SELECT channel, unit, first, last FROM extents WHERE source_revision_id = ? ORDER BY rowid",
        (source_revision_id,))]


def overlaps(one, other):
    return one["channel"] == other["channel"] and (other["last"] is None or one["first"] <= other["last"]) and \
        (one["last"] is None or other["first"] <= one["last"])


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


def replaced(connection):
    """Return the packets that no longer count. A packet counts until packets that were chosen after it, under the same
    assignment and in the same source revision, account for all of its ranges, as read or as gaps."""
    rows = connection.execute(
        """SELECT packet_id, assignment, source_revision_id, (
             SELECT coalesce(max(version), 0) FROM assignment_steps AS step
             WHERE step.assignment = packets.assignment AND step.packet_id = packets.packet_id) AS turn
           FROM packets WHERE assignment IN (SELECT assignment FROM packets GROUP BY assignment HAVING count(*) > 1)
           ORDER BY turn DESC""").fetchall()
    ranges, later, found = {row["packet_id"]: [] for row in rows}, {}, set()
    if rows:
        for span in connection.execute("SELECT packet_id, channel, first, last FROM coverage"):
            if span["packet_id"] in ranges:
                ranges[span["packet_id"]].append(span)
    for row in rows:
        newer = later.setdefault((row["assignment"], row["source_revision_id"]), [])
        if not any(remainder(span, newer) for span in ranges[row["packet_id"]]):
            found.add(row["packet_id"])
        newer += ranges[row["packet_id"]]
    return found


def history_mark(connection, packet_id):
    """Return the field that marks a record looked up by ID when its packet no longer counts."""
    return {"replaced": True} if packet_id and packet_id in replaced(connection) else {}


def survey(connection, condition, *values):
    """Compare what each chosen source revision holds with what the packets say was read, the least read first."""
    chosen = connection.execute("""SELECT source_revision_id, role FROM source_revisions WHERE {}
        ORDER BY revision""".format(condition), values).fetchall()
    extents, read, gaps = ({row["source_revision_id"]: [] for row in chosen} for _ in range(3))
    for row in connection.execute("SELECT source_revision_id, channel, unit, first, last FROM extents ORDER BY rowid"):
        if row["source_revision_id"] in extents:
            extents[row["source_revision_id"]].append(
                {name: row[name] for name in ("channel", "unit", "first", "last")})
    past = replaced(connection)
    for row in connection.execute("SELECT * FROM coverage ORDER BY first"):
        if row["source_revision_id"] in read and row["packet_id"] not in past:
            span = {name: row[name] for name in ("channel", "first", "last")}
            if row["gap_reason"] is None:
                read[row["source_revision_id"]].append(span)
            else:
                gaps[row["source_revision_id"]].append({**span, "reason": row["gap_reason"], "affects": row["affects"]})
    return sorted((compare(row, extents[row["source_revision_id"]], read[row["source_revision_id"]],
                           gaps[row["source_revision_id"]]) for row in chosen),
                  key=lambda entry: STATES.index(entry["state"]))


def compare(row, extents, read, gaps):
    unread = [span for extent in extents for span in remainder(extent, read)]
    if row["role"] == "synthesis":
        state, unread = "synthesis", []
    elif not extents:
        state = "unknown extent"
    elif not unread:
        state = "read"
    else:
        state = "partial" if read else "unread"
    return {"state": state, "source_revision_id": row["source_revision_id"], "extent": extents, "unread": unread,
            "gaps": [gap for gap in gaps if any(overlaps(gap, span) for span in unread)]}


def count_states(entries):
    return {state: sum(entry["state"] == state for entry in entries) for state in STATES}


def describe_unfinished(connection, library, source_id):
    """A reader who only searches still learns what the library has not seen and which decision that could change."""
    entries = survey(connection, LATEST + " AND source_id = coalesce(?, source_id)", source_id)
    counts = count_states(entries)
    gaps = sorted(((entry["source_revision_id"], gap) for entry in entries for gap in entry["gaps"]),
                  key=lambda pair: pair[1]["affects"] is None)
    listed = []
    for source_revision_id, gap in gaps[:GAP_LIMIT]:
        source = describe_source(connection, library, source_revision_id)
        listed.append({**{name: source[name] for name in ("source_id", "title", "locator")}, **gap})
    return {**{state: counts[state] for state in STATES[:3]}, "gaps": listed,
            "gaps_not_listed": len(gaps) - len(listed)}


def run_coverage(arguments):
    library = root.find(arguments.library)
    with store.reading(library) as (connection, revision):
        if arguments.source:
            require(connection, library, "sources", "source_id", arguments.source)
            entries = survey(connection, "source_id = ?", arguments.source)
        else:
            entries = survey(connection, LATEST)
        listed = [{**describe_source(connection, library, entry["source_revision_id"]), **entry}
                  for entry in entries[:arguments.limit]]
    return {**library.describe(revision), "counts": count_states(entries), "sources": listed,
            "not_listed": len(entries) - len(listed)}


RECORDS = {
    "src": ("sources", "source_id", open_source),
    "rev": ("source_revisions", "source_revision_id", open_source_revision),
    "pkt": ("packets", "packet_id", open_packet),
    "seg": ("passages", "passage_id", open_passage),
    "fnd": ("passages", "passage_id", open_passage),
}


def run_open(arguments):
    library = root.find(arguments.library)
    prefix = arguments.id.partition("-")[0]
    if prefix not in RECORDS:
        raise Refusal(2, "open takes a record ID that starts with one of: {}. For a study, a question, or a claim, "
                         "use trace".format(", ".join(RECORDS)))
    table, column, opener = RECORDS[prefix]
    with store.reading(library) as (connection, revision):
        row = require(connection, library, table, column, arguments.id)
        return {**library.describe(revision), "id": arguments.id, **opener(connection, library, row)}


def register(commands):
    searching = commands.add_parser("search", help="find passages by ID, quoted phrase, or words", description=(
        "Passages that hold a quoted phrase, or a query of one word or ID, come first and are labeled exact. Passages "
        "that share some of the words follow and are labeled ranked. A challenge to what the matches support takes "
        "the last place when it is not among the hits, and is labeled linked. The counts cover every match in the "
        "library. The opposition counts cover the hits. When a match further down leads to a stronger challenge, they "
        "include that one too. A hit is known when at least one of its original studies is, and its unknown_studies "
        "give the reason for each study that is not. "
        "The unfinished part names what nobody has read yet. A search for text leaves out findings that later reviewed "
        "work replaced. A search for the exact ID of such a finding still returns it, with replaced set to true. "
        "With --semantic, word matches and passages with a similar meaning take turns after the exact matches. The "
        "latter are labeled semantic, and a semantic hit can be off topic, because the nearest passage is listed "
        "however far it is. The ranked count then includes the semantic hits that share no word with the query. The "
        "vectors part says whether vectors were used, how many passages have a current one, and why a search fell back "
        "to words."))
    searching.add_argument("query")
    root.library_option(searching)
    searching.add_argument("--source", metavar="ID", help="search one source")
    searching.add_argument("--limit", type=root.count, default=10, help="how many hits to list")
    searching.add_argument("--semantic", type=semantic.absolute_path, metavar="PATH", help=(
        "experimental: also rank by meaning, with the local program at this absolute path that built the vectors. See "
        "embed --help"))
    searching.add_argument("--sqlite-vec", type=semantic.absolute_path, metavar="PATH", help=(
        "experimental: with --semantic, compare vectors with the sqlite-vec extension at this absolute path, such as "
        "vec0.dylib or vec0.so, instead of Python. It is native code that runs with your permissions, so name only a "
        "file that you trust. If it cannot be used, the search falls back to words and the vectors part says why"))
    searching.set_defaults(run=run_search)

    opening = commands.add_parser("open", help="show one record with its source, its passage, and the text around it")
    opening.add_argument("id")
    root.library_option(opening)
    opening.set_defaults(run=run_open)

    coverage = commands.add_parser("coverage", help="count and list what was read and what is still unread")
    root.library_option(coverage)
    coverage.add_argument("--source", metavar="ID", help="show every revision of one source")
    coverage.add_argument("--limit", type=root.count, default=50, help="how many sources to list")
    coverage.set_defaults(run=run_coverage)
