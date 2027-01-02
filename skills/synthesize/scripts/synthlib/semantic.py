"""Keep optional vectors of the passages beside one library, and rank passages by meaning. A local program that the user
names makes every vector. The vector file is disposable, and no other command reads it."""

import argparse
from array import array
from collections import Counter
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
import hashlib
import heapq
import json
import math
from operator import mul
import os
import signal
import sqlite3
import subprocess

from . import Refusal, root, store

FORMAT = 1
TEXT_CHARS = 8000
PREPROCESSING = "1: heading, newline, searchable text; single spaces; first {} characters".format(TEXT_CHARS)
BATCH_PASSAGES, BATCH_SECONDS, QUERY_SECONDS, LOCK_SECONDS = 64, 120, 3, 1
FLOAT32_ROUNDOFF, RESCORE_BATCH = 2 ** -24, 500
SCHEMA = (
    "DROP TABLE IF EXISTS identity",
    "DROP TABLE IF EXISTS vectors",
    """CREATE TABLE identity (library_id TEXT NOT NULL, preprocessing TEXT NOT NULL, model TEXT NOT NULL,
        model_revision TEXT NOT NULL, dimension INTEGER NOT NULL)""",
    "CREATE TABLE vectors (passage_no INTEGER PRIMARY KEY, passage_sha256 BLOB NOT NULL, vector BLOB NOT NULL)",
    "PRAGMA user_version = {}".format(FORMAT),
)


class Unusable(Exception):
    """The vectors or the program cannot serve now. A search falls back to words, and a build stops."""

    def __init__(self, reason, **details):
        super().__init__(reason)
        self.details = details


@dataclass(frozen=True)
class Model:
    model: str
    model_revision: str
    dimension: int


def vectors_path(library):
    return library.path.with_name("vectors.sqlite")


def prepare(text):
    return " ".join(text.split())[:TEXT_CHARS]


def passages(connection, condition="", values=()):
    """Yield the number, source, digest, and prepared text of each passage that has text, in order of number."""
    for row in connection.execute(
            """SELECT passage_no, source_id, coalesce(searchable.heading, '') || char(10) || body AS whole
               FROM searchable JOIN passages USING (passage_no) JOIN source_revisions USING (source_revision_id)
               WHERE true{} ORDER BY passage_no""".format(condition), values):
        if not row["whole"].isspace():
            yield (row["passage_no"], row["source_id"], hashlib.sha256(row["whole"].encode()).digest(), row["whole"])


def ask(program, texts, seconds):
    """Run the program once on a batch of texts. Return its model and one vector of length 1 for each text."""
    try:
        process = subprocess.Popen([program], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as error:
        raise Unusable("the program {} cannot start: {}".format(program, error.strerror)) from error
    with process:
        try:
            output, _ = process.communicate(json.dumps(texts, ensure_ascii=False).encode(), timeout=seconds)
        except BaseException as error:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
            if isinstance(error, subprocess.TimeoutExpired):
                raise Unusable("the program did not answer in {} seconds".format(seconds)) from error
            raise
    if process.returncode:
        raise Unusable("the program ended with code {}".format(process.returncode))
    return read_reply(output, len(texts))


def read_reply(output, count):
    try:
        reply = json.loads(output.decode())
        model, vectors = Model(reply["model"], reply["revision"], reply["dimension"]), reply["vectors"]
        if not all(isinstance(name, str) and name.strip() for name in (model.model, model.model_revision)):
            raise ValueError("the model and the revision need text")
        (model.model + model.model_revision).encode()
        if type(model.dimension) is not int or model.dimension < 1:
            raise ValueError("the dimension needs a whole number over 0")
        if not isinstance(vectors, list) or len(vectors) != count:
            raise ValueError("{} texts need {} vectors".format(count, count))
        return model, [unit(vector, model.dimension) for vector in vectors]
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError) as error:
        raise Unusable("the program did not print one JSON object with a model, a revision, a dimension, and a vector "
                       "for each text ({}: {})".format(type(error).__name__, error)) from error


def unit(vector, dimension):
    """Scale by the largest number first, so that no square overflows or vanishes."""
    if not isinstance(vector, list) or len(vector) != dimension or \
            not all(type(number) in (int, float) and math.isfinite(number) for number in vector):
        raise ValueError("a vector needs {} finite numbers".format(dimension))
    largest = max(map(abs, vector))
    if not largest:
        raise ValueError("a vector needs a number that is not 0")
    scaled = [number / largest for number in vector]
    length = math.sqrt(sum(map(mul, scaled, scaled)))
    return array("f", [number / length for number in scaled])


@contextmanager
def vector_faults():
    """Wrap only reads of the vector file, so that a fault of the library stays an error."""
    try:
        yield
    except sqlite3.DatabaseError as error:
        raise Unusable("the vectors cannot be read: {}".format(error)) from error


def read_model(vectors, library):
    """Return the model of the stored vectors, or None when no build of this library and preprocessing made them."""
    if vectors.execute("PRAGMA user_version").fetchone()[0] != FORMAT:
        return None
    row = vectors.execute("SELECT * FROM identity").fetchone()
    if row is None or (row["library_id"], row["preprocessing"]) != (library.library_id, PREPROCESSING):
        return None
    return Model(row["model"], row["model_revision"], row["dimension"])


def load_extension(vectors, path):
    """Let this connection run the native code in one file that the user trusts, and no other. When SQLite cannot open
    that file, it tries the same name with a suffix, so a file with such a name is refused."""
    if not os.path.isfile(path):
        raise Unusable("the sqlite-vec extension {!r} is not a file".format(path))
    for other in (path + ".dylib", path + ".so"):
        if os.path.lexists(other):
            raise Unusable("SQLite could load {!r} instead of the sqlite-vec extension that was named".format(other))
    try:
        try:
            vectors.enable_load_extension(True)
            vectors.load_extension(path)
        finally:
            vectors.enable_load_extension(False)
        one = array("f", [1]).tobytes()
        vectors.execute("SELECT vec_distance_cosine(?, ?)", (one, one)).fetchone()
    except AttributeError as error:
        raise Unusable("this Python cannot load the sqlite-vec extension, because its sqlite3 module was built without "
                       "extension loading") from error
    except (sqlite3.Error, UnicodeError) as error:
        raise Unusable("the sqlite-vec extension {!r} cannot be used: {}".format(path, error)) from error


def stored(vectors, wanted, native):
    """Yield the vectors in order of number. Native code adds each distance, or null for a vector of another size."""
    columns, values = "*", ()
    if native:
        columns = """passage_no, passage_sha256,
            CASE WHEN length(vector) = ? THEN vec_distance_cosine(vector, ?) END AS distance"""
        values = (len(wanted) * wanted.itemsize, wanted.tobytes())
    with vector_faults():
        yield from vectors.execute("SELECT {} FROM vectors ORDER BY passage_no".format(columns), values)


def distance_margin(dimension):
    """Upper bound on how much float32 cosine distance can shift two normalized float32 vectors relative to their
    float64 dot products."""
    span = 2 * dimension * FLOAT32_ROUNDOFF
    if span >= 0.25:
        return math.inf
    return 2 * (span / (1 - span) + 16 * FLOAT32_ROUNDOFF)


def nearest(connection, library, program, extension, query, condition, values, limit=None):
    """Return the numbers of the passages that the condition selects, and a report. The most similar passage comes
    first. Sources take turns, so the best passage of each source comes before the second best of any source. Without a
    current vector for every one of those passages there are no numbers, and the report gives the reason."""
    try:
        model, numbers, total = rank(connection, library, program, extension, query, condition, values, limit)
    except Unusable as error:
        return [], {"status": "fallback", "reason": "{}. These are the word matches only.".format(error),
                    **error.details}
    return numbers, {"status": "used", **vars(model), "passages": total, "current": total}


def rank(connection, library, program, extension, query, condition, values, limit=None):
    path = vectors_path(library)
    if not path.exists():
        raise Unusable("this library has no vectors. The embed command builds them")
    with vector_faults():
        vectors = store.connect(path, "rw", LOCK_SECONDS)
    with closing(vectors):
        with vector_faults():
            vectors.execute("BEGIN")
            model = read_model(vectors, library)
        if model is None:
            raise Unusable("the vectors are from another library or another version of the skill")
        if extension:
            load_extension(vectors, extension)
        asked, (wanted,) = ask(program, [prepare(query)], QUERY_SECONDS)
        if asked != model:
            raise Unusable("the vectors are from another model than the program uses", built_with=vars(model),
                           program=vars(asked))
        with closing(stored(vectors, wanted, extension)) as held:
            found, total = compare(passages(connection, condition, values), held, wanted, extension)
        if extension:
            picked = select_candidates(found, total, limit, distance_margin(len(wanted)))
            found = rescore(vectors, picked, wanted)
    return model, rotate(found, limit if extension else None), total


def compare(wanted_passages, held, wanted, native):
    """Walk the passages and their vectors together, both in order of number, so that neither is all in memory."""
    found, total, current, entry = ({} if native else []), 0, 0, next(held, None)
    for number, source, digest, _ in wanted_passages:
        total += 1
        while entry and entry["passage_no"] < number:
            entry = next(held, None)
        if entry and entry["passage_no"] == number and entry["passage_sha256"] == digest and \
                (entry["distance"] is not None if native else len(entry["vector"]) == len(wanted) * wanted.itemsize):
            current += 1
            if current == total:
                if native:
                    found.setdefault(source, []).append((entry["distance"], number))
                else:
                    vector = array("f")
                    vector.frombytes(entry["vector"])
                    found.append((-sum(map(mul, wanted, vector)), number, source))
    if current < total:
        raise Unusable("the vectors are stale. The embed command adds the missing ones", passages=total,
                       current=current)
    return found, total


def select_candidates(by_source, total, limit, margin):
    """Return every passage that can still affect the first `limit` rotated hits once float32 cosine distances are
    replaced by float64 dot products within `margin`."""
    keep = total if limit is None else min(limit, total)
    if keep <= 0:
        return []
    if keep == total or math.isinf(margin):
        return [(number, source) for source, items in by_source.items() for _, number in items]
    by_size = Counter(len(items) for items in by_source.values())
    turn, left, active = 0, keep, len(by_source)
    while left > active:
        left -= active
        turn += 1
        active -= by_size[turn]
    top_by_source = {
        source: heapq.nsmallest(turn + 1, (distance for distance, _ in items))
        for source, items in by_source.items() if len(items) > turn
    }
    cutoff = heapq.nsmallest(left, (top[-1] for top in top_by_source.values()))[-1]
    candidates = []
    for source, items in by_source.items():
        if len(items) <= turn:
            candidates.extend((number, source) for _, number in items)
            continue
        top = top_by_source[source]
        bound = min(cutoff, top[-1])
        if turn:
            bound = max(top[-2], bound)
        threshold = bound + margin
        candidates.extend((number, source) for distance, number in items if distance <= threshold)
    return candidates


def rescore(vectors, candidates, wanted):
    """Score only the boundary candidates with the original float64 dot product on stored float32 vectors."""
    sources = dict(candidates)
    numbers = sorted(sources)
    found = []
    with vector_faults():
        for start in range(0, len(numbers), RESCORE_BATCH):
            batch = numbers[start:start + RESCORE_BATCH]
            rows = vectors.execute(
                "SELECT passage_no, vector FROM vectors WHERE passage_no IN ({})".format(
                    ", ".join("?" * len(batch))),
                batch)
            for row in rows:
                vector = array("f")
                vector.frombytes(row["vector"])
                number = row["passage_no"]
                found.append((-sum(map(mul, wanted, vector)), number, sources[number]))
    return found


def rotate(found, limit=None):
    found.sort()
    turns, placed = Counter(), []
    for _, number, source in found:
        placed.append((turns[source], number))
        turns[source] += 1
    placed.sort(key=lambda place: place[0])
    numbers = [number for _, number in placed]
    return numbers if limit is None else numbers[:limit]


def open_to_build(path):
    """A file that is not a database holds nothing to keep. Any other fault, such as a lock, stays an error."""
    vectors = store.connect(path, "rwc")
    try:
        vectors.execute("PRAGMA user_version").fetchone()
    except sqlite3.OperationalError:
        vectors.close()
        raise
    except sqlite3.DatabaseError:
        vectors.close()
        path.unlink()
        return store.connect(path, "rwc")
    return vectors


def start_build(vectors, library, model):
    """Keep the vectors that this model made for this library, and drop all others."""
    with store.transaction(vectors):
        if read_model(vectors, library) != model:
            for statement in SCHEMA:
                vectors.execute(statement)
            vectors.execute("INSERT INTO identity VALUES (?, ?, ?, ?, ?)", (
                library.library_id, PREPROCESSING, model.model, model.model_revision, model.dimension))


def save_batch(vectors, library, program, model, numbers):
    """The program runs while no transaction is open, so a slow one never holds up a reader or a writer."""
    with store.reading(library) as (connection, _):
        batch = list(passages(connection, " AND passage_no IN ({})".format(", ".join("?" * len(numbers))), numbers))
    asked, made = ask(program, [prepare(text) for *_, text in batch], BATCH_SECONDS)
    if asked != model:
        raise Unusable("the program changed its model during the build")
    with store.transaction(vectors):
        if read_model(vectors, library) != model:
            raise Unusable("the program of another build uses another model")
        vectors.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)", [
            (number, digest, vector.tobytes()) for (number, _, digest, _), vector in zip(batch, made)])


def run_embed(arguments):
    library, done = root.find(arguments.library), 0
    path = vectors_path(library)
    with store.reading(library) as (connection, revision):
        every = [(number, digest) for number, _, digest, _ in passages(connection)]
        first = next(passages(connection), None)
    report = {**library.describe(revision), "passages": len(every)}
    if first is None:
        return {**report, "embedded": 0}
    try:
        model, _ = ask(arguments.program, [prepare(first[-1])], BATCH_SECONDS)
        with store.storage_errors(path), closing(open_to_build(path)) as vectors:
            start_build(vectors, library, model)
            held = {row["passage_no"]: row["passage_sha256"]
                    for row in vectors.execute("SELECT passage_no, passage_sha256 FROM vectors")}
            left = [number for number, digest in every if held.get(number) != digest]
            for start in range(0, len(left), BATCH_PASSAGES):
                numbers = left[start:start + BATCH_PASSAGES]
                save_batch(vectors, library, arguments.program, model, numbers)
                done += len(numbers)
    except Unusable as error:
        raise Refusal(6, "{}. The finished batches are kept, and the same command continues after them.".format(error),
                      **report, embedded=done) from error
    return {**report, "embedded": done, **vars(model), "preprocessing": PREPROCESSING, "path": str(path)}


def absolute_path(text):
    if not os.path.isabs(text):
        raise argparse.ArgumentTypeError("an absolute path is needed")
    return text


CONTRACT = ("The program runs without arguments and without a shell. It reads one JSON array of texts from standard "
            "input. It prints one JSON object: {model, revision, dimension, vectors}, with one vector for each text in "
            "the same order.")


def register(commands):
    embedding = commands.add_parser("embed", help="build vectors with a local program, for search --semantic",
                                    description=(
        "Experimental. Sends the text of each passage that has no current vector to a local program that you name, and "
        "keeps the vectors beside the library. " + CONTRACT + " It gets at most {} texts of at most {} characters, and "
        "{} seconds, for each batch. A build that stops keeps its finished batches. A program with another model or "
        "revision replaces every vector. Backups leave the vectors out. To start over, delete vectors.sqlite."
        .format(BATCH_PASSAGES, TEXT_CHARS, BATCH_SECONDS)))
    root.library_option(embedding)
    embedding.add_argument("--program", type=absolute_path, required=True, metavar="PATH",
                           help="absolute path of the local program")
    embedding.set_defaults(run=run_embed)
