"""Take in sources and the packets that say what one reader read and found."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata
from urllib.parse import quote, unquote, unquote_plus, urlsplit

from . import Refusal, root, search, store

TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".text"}
KINDS = ("quotation", "reported result", "inference")
PARAGRAPH_BREAK, HARD_BREAK = 600, 2400

LARGEST_NUMBER = 10 ** 12

KEY_VERSION = 1
SECRET = re.compile(r"(access|auth|id|refresh|session|security)?[_-]?token|api[_-]?key|(client[_-]?)?secret|"
                    r"passw(or)?d|pwd|sig|signature|jwt|awsaccesskeyid|x-(amz|goog)-.*")
SECRET_IF_LONG = {"key", "code", "auth", "session", "sessionid", "sid"}
TRACKING = re.compile(r"utm_.*|gclid|fbclid|msclkid|mc_cid|mc_eid|igshid")
SHARING = {"s", "si", "t", "ref", "ref_src", "ref_url", "share", "shared", "source", "src", "feature"}
PUNCTUATION = ".,;:!?)]}>'\"”’»"


@dataclass(frozen=True)
class Locator:
    """`key` equal means the same resource. `loose_key` equal means a person should look."""

    shown: str
    key: str
    loose_key: str
    removed: tuple = ()


def read_locator(text):
    text = " ".join(unicodedata.normalize("NFC", text).split())
    if not text:
        raise Refusal(2, "the locator is empty")
    shown = re.sub(r"(?<=://)[^/?#\s]*@", "", text)
    removed = ["sign-in"] if shown != text else []
    doi = re.fullmatch(r"(?:doi:\s*|https?://(?:dx\.)?doi\.org/)(10\.\d{4,9}/[^\s?#]+)", shown, re.IGNORECASE)
    if doi:
        key = "doi:" + unquote(doi[1]).casefold()
        return Locator(shown, key, key.rstrip(PUNCTUATION), tuple(removed))
    try:
        parts = urlsplit(shown)
        port = parts.port
    except ValueError as error:
        raise Refusal(2, "the locator is not a valid address: {}".format(error)) from error
    if parts.scheme and parts.hostname:
        return read_url(parts, port, removed)
    path = unquote(parts.path) if parts.scheme == "file" else shown
    key = "file:" + os.path.normpath(path) if path.startswith("/") else "text:" + shown
    return Locator(shown, key, key.casefold().rstrip(PUNCTUATION), tuple(removed))


def read_url(parts, port, removed):
    kept = []
    for piece in filter(None, parts.query.split("&")):
        name, _, value = piece.partition("=")
        if is_secret(unquote_plus(name), value):
            removed.append(unquote_plus(name).lower())
        else:
            kept.append(piece)
    fragment = parts.fragment
    if any(is_secret(*piece.partition("=")[::2]) for piece in fragment.split("&")):
        removed.append("fragment")
        fragment = ""
    shown = parts._replace(query="&".join(kept), fragment=fragment)

    host = parts.hostname
    if port and port != {"http": 80, "https": 443}.get(parts.scheme):
        host += ":{}".format(port)
    named = [piece for piece in kept if not TRACKING.fullmatch(unquote_plus(piece.partition("=")[0]).lower())]
    key = "{}://{}{}".format(parts.scheme, host, plain_escapes(parts.path) or "/")
    key += "?" + plain_escapes("&".join(named)) if named else ""
    key += "#" + plain_escapes(fragment) if fragment else ""
    if set(removed) - {"sign-in"}:
        key = "incomplete:" + key

    loose_query = sorted(unquote_plus(piece).rstrip(PUNCTUATION) for piece in named
                         if unquote_plus(piece.partition("=")[0]).lower() not in SHARING)
    loose = "//".join((host.removeprefix("www."), unquote(parts.path).rstrip("/" + PUNCTUATION), *loose_query))
    return Locator(shown.geturl(), key, "url:" + loose.casefold(), tuple(removed))


def is_secret(name, value):
    name = name.lower()
    return bool(value) and bool(SECRET.fullmatch(name) or name in SECRET_IF_LONG and len(value) >= 20)


def plain_escapes(text):
    """Write each character one way: unreserved ones plain, and escaped reserved ones still escaped."""
    def rewrite(match):
        character = chr(int(match[1], 16))
        plain = character.isascii() and (character.isalnum() or character in "-._~")
        return character if plain else match[0].upper()
    return re.sub("%([0-9a-fA-F]{2})", rewrite, quote(text, safe="%/:?#[]@!$&'()*+,;=~"))


def split_text(text):
    """Divide a text into segments that together hold every line once."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").removesuffix("\n").split("\n")
    segments, path, fence = [], [], None
    first, size, has_body = 1, 0, False
    for number, line in enumerate(lines, 1):
        heading = None if fence else re.match(r" {0,3}(#{1,6})\s+(.*?)[\s#]*$", line)
        paragraph = not fence and line.strip() and number > 1 and not lines[number - 2].strip()
        if size and (heading and has_body or paragraph and size >= PARAGRAPH_BREAK or size >= HARD_BREAK):
            segments.append(segment(lines, first, number - 1, path))
            first, size, has_body = number, 0, False
        if heading:
            path = [part for part in path if part[0] < len(heading[1])] + [(len(heading[1]), heading[2])]
        elif line.strip():
            has_body = True
        mark = re.match(r" {0,3}(`{3,}|~{3,})(.*)", line)
        if mark and fence is None:
            fence = mark[1]
        elif mark and mark[1].startswith(fence) and not mark[2].strip():
            fence = None
        size += len(line) + 1
    segments.append(segment(lines, first, len(lines), path))
    return segments, len(lines)


def segment(lines, first, last, path):
    return {"channel": "text", "first": first, "last": last, "heading": " > ".join(name for _, name in path) or None,
            "text": "\n".join(lines[first - 1:last])}


class Shape:
    """Read one JSON object and refuse anything the format does not name."""

    def __init__(self, value, where):
        if not isinstance(value, dict):
            raise Refusal(4, "{} must be a JSON object".format(where))
        self.left, self.where = dict(value), where

    def refuse(self, name, problem):
        raise Refusal(4, "{}: {!r} {}".format(self.where, name, problem))

    def take(self, name, kind, required=False):
        value = self.left.pop(name, None)
        if value is None:
            if required:
                self.refuse(name, "is missing")
        elif type(value) is not kind:
            self.refuse(name, "must be {}".format({str: "text", int: "a whole number", list: "a list",
                                                   dict: "an object"}[kind]))
        return value

    def text(self, name, required=False):
        value = self.take(name, str, required)
        if value is not None and not value.strip():
            self.refuse(name, "is empty")
        return value

    def many(self, name):
        return [Shape(item, "{} {}[{}]".format(self.where, name, number))
                for number, item in enumerate(self.take(name, list) or [])]

    def number(self, name, required):
        value = self.take(name, int, required)
        if value is not None and not 0 <= value <= LARGEST_NUMBER:
            self.refuse(name, "must be from 0 to {}".format(LARGEST_NUMBER))
        return value

    def span(self, open_end=False):
        first = self.number("first", True)
        last = self.number("last", not open_end)
        if last is not None and last < first:
            self.refuse("last", "comes before 'first'")
        return {"channel": self.text("channel", True), "first": first, "last": last}

    def done(self):
        if self.left:
            raise Refusal(4, "{} has unknown fields: {}".format(self.where, ", ".join(sorted(self.left))))


def load_json(path):
    def refuse_constant(name):
        raise ValueError("{} is not JSON".format(name))
    try:
        value = json.loads(path.read_text(encoding="utf-8"), parse_constant=refuse_constant)
        json.dumps(value, ensure_ascii=False).encode()
        return value
    except OSError as error:
        raise Refusal(2, "cannot read {}: {}".format(path, error.strerror)) from error
    except (ValueError, RecursionError) as error:
        raise Refusal(4, "{} is not complete JSON: {}".format(path, error)) from error


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def read_segments(path):
    segments = []
    value = load_json(path)
    if not isinstance(value, list):
        raise Refusal(4, "{} must hold a list of segments".format(path))
    for number, item in enumerate(value):
        shape = Shape(item, "{} [{}]".format(path.name, number))
        segments.append({**shape.span(), "heading": shape.text("heading"), "text": shape.text("text")})
        shape.done()
    return segments


def read_packet(path):
    shape = Shape(load_json(path), path.name)
    packet = {name: shape.text(name, name == "source_revision") for name in ("source_revision", "assignment", "reader")}
    packet["covered"] = [closed(item, item.span()) for item in shape.many("covered")]
    packet["findings"] = [read_finding(item) for item in shape.many("findings")]
    packet["gaps"] = [closed(item, {**item.span(open_end=True), "reason": item.text("reason", True),
                                    "affects": item.text("affects")}) for item in shape.many("gaps")]
    packet["links"] = shape.take("links", list) or []
    shape.done()
    if not packet["covered"] and not packet["gaps"]:
        raise Refusal(4, "{} names no range that was read and no gap".format(path.name))
    for item in packet["findings"]:
        if not any(contains(span, item["anchor"]) for span in packet["covered"]):
            raise Refusal(4, "{}: a finding is anchored outside the covered ranges: {}".format(
                path.name, describe_span(item["anchor"])))
    for gap in packet["gaps"]:
        if any(search.overlaps(span, gap) for span in packet["covered"]):
            raise Refusal(4, "{}: a range is both covered and a gap: {}".format(path.name, describe_span(gap)))
    return packet


def read_finding(shape):
    anchor = Shape(shape.take("anchor", dict, True), shape.where + " anchor")
    kind = shape.text("kind", True)
    if kind not in KINDS:
        shape.refuse("kind", "must be one of: " + ", ".join(KINDS))
    return closed(shape, {
        "anchor": closed(anchor, {**anchor.span(), "region": anchor.text("region")}), "kind": kind,
        "text": shape.text("text", True), "conditions": shape.text("conditions"), "limits": shape.text("limits")})


def closed(shape, value):
    shape.done()
    return value


def describe_span(span):
    return "{} {}-{}".format(span["channel"], span["first"], "end" if span["last"] is None else span["last"])


def contains(outer, inner):
    return outer["channel"] == inner["channel"] and outer["first"] <= inner["first"] and \
        (outer["last"] is None or inner["last"] is not None and inner["last"] <= outer["last"])


def check_inside(extents, span, where):
    if not any(contains(extent, span) for extent in extents):
        raise Refusal(4, "{}: {} is outside the source's extent: {}".format(
            where, describe_span(span), ", ".join(map(describe_span, extents)) or "none recorded"))


def read_extent(text):
    match = re.fullmatch(r"([a-z][a-z -]*):([a-z]+):(\d{1,12})-(\d{0,12})", text)
    if match is None or match[4] and int(match[4]) < int(match[3]):
        raise Refusal(2, "--extent takes CHANNEL:UNIT:FIRST-LAST, such as text:page:1-12, or picture:second:0- when "
                         "the end is unknown")
    return {"channel": match[1], "unit": match[2], "first": int(match[3]), "last": int(match[4]) if match[4] else None}


def read_source_file(arguments):
    """Return the digest, extents, and segments of the file or of the source that has no file."""
    path = arguments.file
    if path is None:
        return None, [read_extent(text) for text in arguments.extent], \
            read_segments(arguments.segments) if arguments.segments else []
    if not path.is_file():
        raise Refusal(2, "{} is not a file".format(path))
    if path.suffix.lower() not in TEXT_SUFFIXES:
        if not arguments.extent:
            raise Refusal(2, "{} is not Markdown or text. Give its --extent, and its --segments if it has text".format(
                path.name))
        return store.file_digest(path), [read_extent(text) for text in arguments.extent], \
            read_segments(arguments.segments) if arguments.segments else []
    if arguments.extent or arguments.segments:
        raise Refusal(2, "Markdown and text files are measured and split here. Drop --extent and --segments")
    content = path.read_bytes()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise Refusal(4, "{} is not UTF-8 text: {}".format(path, error)) from error
    if not text.strip():
        raise Refusal(4, "{} has no text".format(path))
    segments, lines = split_text(text)
    return hashlib.sha256(content).hexdigest(), \
        [{"channel": "text", "unit": "line", "first": 1, "last": lines}], segments


def run_add(arguments):
    if arguments.file is None and arguments.locator is None:
        raise Refusal(2, "name a file, a --locator, or both")
    keep = arguments.file is not None and not arguments.no_keep
    library = root.find(arguments.library)
    locator = read_locator(arguments.locator or str(arguments.file.resolve()))
    digest, extents, segments = read_source_file(arguments)
    if len({extent["channel"] for extent in extents}) < len(extents):
        raise Refusal(2, "give each channel one --extent")
    for item in segments:
        check_inside(extents, item, "segment")
    if not keep:
        if arguments.segments and any(item["text"] for item in segments):
            raise Refusal(4, "a source that is not kept cannot store segment text")
        segments = [{**item, "heading": None, "text": None} for item in segments]

    details = {"label": arguments.source_revision, "title": arguments.title, "author": arguments.author,
               "published": arguments.published, "role": arguments.role, "origin": arguments.origin,
               "access": arguments.access, "content_sha256": digest}
    request = fingerprint([details, keep, extents, segments])
    with store.writing(library, arguments.expect_revision) as change:
        output = save_source(change, arguments.file, locator, details, request, keep, extents, segments)
    return {**library.describe(change.revision), **output, "locator": locator.shown,
            "removed_from_locator": list(locator.removed), "extent": extents, "segments": len(segments)}


def save_source(change, file, locator, details, request, keep, extents, segments):
    connection = change.connection
    source_id = known_source(connection, locator, request)
    candidates = similar_sources(connection, locator, details["content_sha256"], source_id)
    earlier = [] if source_id is None else connection.execute(
        "SELECT * FROM source_revisions WHERE source_id = ? ORDER BY revision", (source_id,)).fetchall()
    for row in earlier:
        if row["request_sha256"] == request:
            status = "locator added" if add_locator(change, source_id, locator) else "unchanged"
            return {"status": status, "source_id": source_id, "source_revision_id": row["source_revision_id"],
                    "candidates": candidates}
        if row["content_sha256"] and row["content_sha256"] == details["content_sha256"]:
            raise Refusal(5, "this content is already saved as {} with other details".format(row["source_revision_id"]),
                          source_id=source_id, source_revision_id=row["source_revision_id"])

    change.begin("add")
    if source_id is None:
        source_id = store.new_id("src")
        change.insert("sources", source_id=source_id, revision=change.revision)
    add_locator(change, source_id, locator)
    stored_file = None
    if keep:
        suffix = file.suffix.lower()
        stored_file = details["content_sha256"] + (suffix if re.fullmatch(r"\.[a-z0-9]{1,8}", suffix) else "")
        change.keep_file(file, details["content_sha256"], stored_file)
    source_revision_id = store.new_id("rev")
    change.insert("source_revisions", source_revision_id=source_revision_id, source_id=source_id, **details,
                  file_name=file and file.name, stored_file=stored_file, request_sha256=request,
                  revision=change.revision)
    for extent in extents:
        change.insert("extents", extent_id=store.new_id("ext"), source_revision_id=source_revision_id, **extent)
    for item in segments:
        change.insert("passages", passage_id=store.new_id("seg"), source_revision_id=source_revision_id, **item,
                      revision=change.revision)
    search.index_new_passages(connection)
    return {"status": "added", "source_id": source_id, "source_revision_id": source_revision_id,
            "earlier_revisions": [row["source_revision_id"] for row in earlier], "candidates": candidates}


def known_source(connection, locator, request):
    """An address that lost a secret may have named another document, so it matches only an identical request."""
    row = connection.execute(
        """SELECT source_id FROM locators WHERE key_version = ? AND key = ? AND (key NOT LIKE 'incomplete:%' OR EXISTS (
             SELECT 1 FROM source_revisions
             WHERE source_revisions.source_id = locators.source_id AND request_sha256 = ?))""",
        (KEY_VERSION, locator.key, request)).fetchone()
    return row and row["source_id"]


def similar_sources(connection, locator, digest, source_id):
    found = {"similar locator": connection.execute(
        "SELECT DISTINCT source_id FROM locators WHERE key_version = ? AND loose_key = ? ORDER BY source_id",
        (KEY_VERSION, locator.loose_key)).fetchall(), "content": connection.execute(
        "SELECT DISTINCT source_id FROM source_revisions WHERE content_sha256 = ? ORDER BY source_id",
        (digest,)).fetchall()}
    return [{"source_id": row["source_id"], "same": same} for same, rows in found.items() for row in rows
            if row["source_id"] != source_id]


def add_locator(change, source_id, locator):
    if change.connection.execute("SELECT 1 FROM locators WHERE source_id = ? AND locator = ?",
                                 (source_id, locator.shown)).fetchone():
        return False
    change.begin("add locator")
    change.insert("locators", locator_id=store.new_id("loc"), source_id=source_id, locator=locator.shown,
                  key_version=KEY_VERSION, key=locator.key, loose_key=locator.loose_key, revision=change.revision)
    return True


def run_accept(arguments):
    packets = [(path.name, read_packet(path)) for path in arguments.packet]
    library = root.find(arguments.library)
    with store.writing(library, arguments.expect_revision) as change:
        receipts = [{"file": name, **save_packet(change, name, packet)} for name, packet in packets]
        search.index_new_passages(change.connection)
    return {**library.describe(change.revision), "receipts": receipts}


def save_packet(change, name, packet):
    connection, source_revision_id, assignment = change.connection, packet["source_revision"], packet["assignment"]
    digest = fingerprint(packet)
    known = connection.execute("SELECT packet_id FROM packets WHERE packet_sha256 = ?", (digest,)).fetchone()
    if known:
        return receipt(connection, known["packet_id"], "unchanged")
    source = connection.execute("SELECT * FROM source_revisions WHERE source_revision_id = ?",
                                (source_revision_id,)).fetchone()
    if source is None:
        raise Refusal(3, "{}: no source revision {} is in {}".format(name, source_revision_id, change.library.name))
    if source["role"] == "synthesis":
        raise Refusal(4, "{}: {} is an answer written from this library, so it cannot hold evidence".format(
            name, source_revision_id))
    taken = assignment and connection.execute("SELECT packet_id FROM packets WHERE assignment = ?",
                                              (assignment,)).fetchone()
    if taken:
        raise Refusal(5, "{}: assignment {!r} already has receipt {} with other content".format(
            name, assignment, taken["packet_id"]), receipt_id=taken["packet_id"])
    extents = search.extents_of(connection, source_revision_id)
    for span in packet["covered"] + packet["gaps"]:
        check_inside(extents, span, name)
    checks = [check_quote(connection, source, item, name) for item in packet["findings"]]

    change.begin("accept")
    packet_id = store.new_id("pkt")
    change.insert("packets", packet_id=packet_id, source_revision_id=source_revision_id, assignment=assignment,
                  packet_sha256=digest, packet=json.dumps(packet, ensure_ascii=False), revision=change.revision)
    for span in packet["covered"] + packet["gaps"]:
        change.insert("coverage", coverage_id=store.new_id("cov"), packet_id=packet_id,
                      source_revision_id=source_revision_id, channel=span["channel"], first=span["first"],
                      last=span["last"], gap_reason=span.get("reason"), affects=span.get("affects"))
    for item, quote_check in zip(packet["findings"], checks):
        anchor, finding_id = item["anchor"], store.new_id("fnd")
        change.insert("passages", passage_id=finding_id, source_revision_id=source_revision_id,
                      channel=anchor["channel"], first=anchor["first"], last=anchor["last"], text=item["text"],
                      revision=change.revision)
        change.insert("findings", finding_id=finding_id, packet_id=packet_id, kind=item["kind"],
                      region=anchor["region"], conditions=item["conditions"], limits=item["limits"],
                      quote_check=quote_check)
    return receipt(connection, packet_id, "accepted")


def receipt(connection, packet_id, status):
    findings = connection.execute("SELECT finding_id FROM findings WHERE packet_id = ? ORDER BY rowid", (packet_id,))
    return {"receipt_id": packet_id, "status": status, "findings": [row["finding_id"] for row in findings]}


def check_quote(connection, source, item, name):
    if item["kind"] != "quotation":
        return None
    if source["stored_file"] is None:
        raise Refusal(4, "{}: this source is not kept, so record an observation in your own words, not a quotation: "
                         "{!r}".format(name, item["text"]))
    anchor = item["anchor"]
    around, inside = search.passage_text(connection, source["source_revision_id"], anchor)
    if around is None:
        return "not checkable"
    quote = " ".join(item["text"].split())
    if quote not in " ".join(around.split()):
        raise Refusal(4, "{}: this quotation is not at {}. Copy it exactly, or fix the anchor: {!r}".format(
            name, describe_span(anchor), item["text"]))
    return "matched" if quote in " ".join(inside.split()) else "not checkable"


def register(commands):
    add = commands.add_parser("add", help="save a source, its revision, its extent, and its segments")
    add.add_argument("file", nargs="?", type=Path, help="the source file, when you have one")
    root.library_option(add)
    root.revision_option(add)
    add.add_argument("--locator", help="where the source came from, such as its URL. The default is the file's path")
    add.add_argument("--source-revision", metavar="LABEL", help="the source's own version or date")
    add.add_argument("--title")
    add.add_argument("--author")
    add.add_argument("--published", metavar="DATE")
    add.add_argument("--role", choices=("source", "synthesis"), default="source",
                     help="synthesis marks an answer written from this library, which is never evidence")
    add.add_argument("--origin", choices=("supplied", "discovered"), help="who chose the source, the user or a search")
    add.add_argument("--access", metavar="NOTE", help="who can reopen the source, or why it is unavailable")
    add.add_argument("--no-keep", action="store_true", help="store no text or file, only the locator and extent")
    add.add_argument("--extent", action="append", default=[], metavar="CHANNEL:UNIT:FIRST-LAST",
                     help="what the whole source holds, once per channel, such as text:page:1-12")
    add.add_argument("--segments", type=Path, metavar="FILE",
                     help="JSON list of {channel, first, last, heading, text} for a file that is not Markdown or text")
    add.set_defaults(run=run_add)

    accept = commands.add_parser("accept", help="save what one reader read and found", description=(
        "Each file holds one JSON packet: {source_revision, assignment, reader, covered: [{channel, first, last}], "
        "findings: [{anchor: {channel, first, last, region}, kind, text, conditions, limits}], "
        "gaps: [{channel, first, last, reason, affects}], links: []}. The kind is one of: " + ", ".join(KINDS) +
        ". A gap's affects names the decision that the missing range could change. Ranges include both ends. "
        "All the packets are saved together, or none."))
    accept.add_argument("packet", nargs="+", type=Path)
    root.library_option(accept)
    root.revision_option(accept)
    accept.set_defaults(run=run_accept)
