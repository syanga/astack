"""One library is one SQLite file with the source files it keeps in a folder beside it."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile

from . import Refusal

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
LOCK_SECONDS = 30
CREATES = re.compile(r"\s*CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX|VIEW|VIRTUAL\s+TABLE|TRIGGER)\s+"
                     r"(?:IF\s+NOT\s+EXISTS\s+)?", re.IGNORECASE)
READ_ONLY = ("attempt to write a readonly database", "unable to open database file")


@dataclass(frozen=True)
class Library:
    library_id: str
    name: str
    path: Path

    @property
    def sources(self):
        return self.path.parent / "sources"

    def describe(self, revision):
        return {"library": self.name, "library_id": self.library_id, "revision": revision}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix):
    return "{}-{}".format(prefix, secrets.token_hex(6))


def private_folder(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_mode & 0o077:
        path.chmod(0o700)


@contextmanager
def storage_errors(path):
    try:
        yield
    except sqlite3.IntegrityError:
        raise
    except sqlite3.DatabaseError as error:
        raise Refusal(6, "cannot use {}: {}".format(path, error)) from error


def connect(path, mode):
    connection = sqlite3.connect("{}?mode={}".format(path.as_uri(), mode), uri=True, timeout=LOCK_SECONDS,
                                 isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def connect_to_read(path):
    """A read-only connection cannot undo the half-written pages of a killed writer, so a writable one does it first."""
    if path.with_name(path.name + "-journal").exists():
        try:
            with closing(connect(path, "rw")) as connection:
                connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlite3.OperationalError:
            pass
    return connect(path, "ro")


@contextmanager
def transaction(connection, kind="IMMEDIATE"):
    connection.execute("BEGIN " + kind)
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def pending_migrations(connection, path):
    if connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'migrations'").fetchone() is None:
        raise Refusal(6, "{} is empty or is not a synthesize library".format(path))
    available = {file.name: file for file in MIGRATIONS.glob("[0-9]*.sql")}
    applied = {row["name"] for row in connection.execute("SELECT name FROM migrations")}
    unknown = sorted(applied - set(available))
    if unknown:
        raise Refusal(6, "{} uses a newer format than this version of the skill. Update astack.".format(path),
                      unknown_migrations=unknown)
    return [available[name] for name in sorted(set(available) - applied)]


def statements(script):
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""


def apply_migrations(connection, files):
    for file in files:
        for statement in statements(file.read_text(encoding="utf-8")):
            connection.execute(statement)
        connection.execute("INSERT INTO migrations VALUES (?, ?)", (file.name, now()))


def save_copy(path, before):
    folder = path.parent / "copies"
    private_folder(folder)
    partial = folder / ".partial"
    with closing(connect(path, "ro")) as source, closing(sqlite3.connect(partial)) as copy:
        source.backup(copy)
    saved = folder / "{:%Y%m%dT%H%M%S%f}-before-{}.sqlite".format(datetime.now(timezone.utc), before)
    os.replace(partial, saved)
    return saved


def upgrade(path):
    """The file and its folder are checked first, so storage that denies writes costs no copy. A failed upgrade
    keeps none."""
    with closing(connect(path, "rw")) as connection, transaction(connection):
        pending = pending_migrations(connection, path)
        if not pending:
            return
        for needed in (path, path.parent):
            if not os.access(needed, os.W_OK):
                raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(needed))
        copy = save_copy(path, pending[0].stem)
        try:
            apply_migrations(connection, pending)
        except BaseException:
            copy.unlink()
            raise


def denies_writes(error):
    """Storage that refuses a write is a state to read in. Any other failed upgrade is a fault to report."""
    if isinstance(error, OSError):
        return error.errno in (errno.EACCES, errno.EPERM, errno.EROFS)
    return isinstance(error, sqlite3.OperationalError) and str(error) in READ_ONLY


def preview_migrations(connection, path, files):
    """Give one connection the tables of the migrations that the storage would not take. They are temporary and
    start empty, as they would after the upgrade, and the library file stays as it is."""
    if files:
        connection.execute("PRAGMA temp_store = MEMORY")
    try:
        for file in files:
            for statement in statements(file.read_text(encoding="utf-8")):
                created = CREATES.match(statement)
                connection.execute(statement[:created.end()] + "temp." + statement[created.end():] if created
                                   else statement)
    except sqlite3.Error as error:
        raise Refusal(6, "{} has an older format, and its storage denies the upgrade that this version needs "
                         "to read it: {}".format(path, error)) from error


def create(library):
    private_folder(library.path.parent)
    private_folder(library.sources)
    with storage_errors(library.path), closing(connect(library.path, "rwc")) as connection, transaction(connection):
        apply_migrations(connection, sorted(MIGRATIONS.glob("[0-9]*.sql")))
        connection.execute("INSERT INTO library VALUES (?, ?)", (library.library_id, now()))
        connection.execute("INSERT INTO revisions VALUES (0, 'create', ?)", (now(),))


def open_checked(library, connector, to_read=False):
    connection = connector(library.path)
    try:
        if pending_migrations(connection, library.path):
            connection.close()
            try:
                upgrade(library.path)
            except (OSError, sqlite3.OperationalError) as error:
                if not to_read or not denies_writes(error):
                    raise
            connection = connector(library.path)
            preview_migrations(connection, library.path, pending_migrations(connection, library.path))
        found = connection.execute("SELECT library_id FROM library").fetchone()
        if found is None or found["library_id"] != library.library_id:
            raise Refusal(6, "{} holds another library than {}".format(library.path, library.library_id))
    except BaseException:
        connection.close()
        raise
    return connection


def current_revision(connection):
    return connection.execute("SELECT max(revision) FROM revisions").fetchone()[0]


@contextmanager
def reading(library):
    """Yield a connection and the library revision. Every query inside sees that one revision."""
    with storage_errors(library.path), closing(open_checked(library, connect_to_read, to_read=True)) as connection, \
            transaction(connection, "DEFERRED"):
        yield connection, current_revision(connection)


class Change:
    """The one write transaction. Nothing counts as a change until `begin` gives it a revision."""

    def __init__(self, connection, library, expected):
        self.connection, self.library, self.expected = connection, library, expected
        self.revision = self.start = current_revision(connection)

    def begin(self, action):
        if self.revision > self.start:
            return
        if self.expected is not None and self.expected != self.revision:
            raise Refusal(5, "the library is at revision {}, not {}. Read what changed, then retry.".format(
                self.revision, self.expected), **self.library.describe(self.revision))
        self.revision += 1
        self.connection.execute("INSERT INTO revisions VALUES (?, ?, ?)", (self.revision, action, now()))

    def insert(self, table, **values):
        self.connection.execute("INSERT INTO {} ({}) VALUES ({})".format(
            table, ", ".join(values), ", ".join("?" * len(values))), tuple(values.values()))

    def keep_file(self, source, digest, name):
        """The write lock is held, so any other partial file here belongs to a writer that died."""
        folder, final = self.library.sources, self.library.sources / name
        for abandoned in folder.glob(".partial-*"):
            abandoned.unlink()
        if final.exists() and file_digest(final) == digest:
            return
        descriptor, partial = tempfile.mkstemp(prefix=".partial-", dir=folder)
        copied = hashlib.sha256()
        with open(descriptor, "wb") as target, open(source, "rb") as original:
            while block := original.read(1 << 20):
                copied.update(block)
                target.write(block)
            target.flush()
            os.fsync(target.fileno())
        if copied.hexdigest() != digest:
            os.unlink(partial)
            raise Refusal(5, "{} changed while it was being saved. Retry.".format(source))
        os.replace(partial, final)
        directory = os.open(folder, os.O_RDONLY)
        os.fsync(directory)
        os.close(directory)


@contextmanager
def writing(library, expected=None):
    with storage_errors(library.path), \
            closing(open_checked(library, lambda path: connect(path, "rw"))) as connection, transaction(connection):
        yield Change(connection, library, expected)


def file_digest(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while block := file.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()
