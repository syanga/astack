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
CANNOT_WRITE = ("attempt to write a readonly database", "unable to open database file", "database is locked",
                "database or disk is full")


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


def connect(path, mode, wait=LOCK_SECONDS):
    connection = sqlite3.connect("{}?mode={}".format(path.as_uri(), mode), uri=True, timeout=wait,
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
    """The write lock is held, so any leftover partial file belongs to a run that did not finish. Remove it before
    backing up, and leave no part behind if the copy fails."""
    folder = path.parent / "copies"
    private_folder(folder)
    partial = folder / ".partial"
    parts = (partial, *(partial.with_name(partial.name + suffix) for suffix in ("-journal", "-wal", "-shm")))
    for part in parts:
        part.unlink(missing_ok=True)
    try:
        os.close(os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with closing(connect(path, "ro")) as source, closing(sqlite3.connect(partial)) as copy:
            source.backup(copy)
        saved = folder / "{:%Y%m%dT%H%M%S%f}-before-{}.sqlite".format(datetime.now(timezone.utc), before)
        os.replace(partial, saved)
    except BaseException:
        for part in parts:
            part.unlink(missing_ok=True)
        raise
    return saved


def upgrade(path, wait=LOCK_SECONDS):
    """Apply the migrations that the library lacks, after a copy is saved. `wait` is how long another writer may
    hold this one off. With the write lock, the upgrade is as patient as any writer. The file and its folder are
    checked first, so storage that denies writes costs no copy. A failed upgrade keeps none."""
    saved = []
    with closing(connect(path, "rw", wait)) as connection:
        try:
            with transaction(connection):
                connection.execute("PRAGMA busy_timeout = {}".format(LOCK_SECONDS * 1000))
                pending = pending_migrations(connection, path)
                if not pending:
                    return
                for needed in (path, path.parent):
                    if not os.access(needed, os.W_OK):
                        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(needed))
                saved.append(save_copy(path, pending[0].stem))
                apply_migrations(connection, pending)
        except BaseException:
            for copy in saved:
                copy.unlink()
            raise


def cannot_write_now(error):
    """Storage that refuses a write, has no room for it, or has another writer at work is a state to read in. Any
    other failed upgrade is a fault to report."""
    if isinstance(error, OSError):
        return error.errno in (errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOSPC, errno.EDQUOT)
    return isinstance(error, sqlite3.OperationalError) and str(error) in CANNOT_WRITE


def preview_migrations(connection, path, files):
    """Give one connection the tables of the migrations that the library lacks. They are temporary and start
    empty, as they would after the upgrade, and the library file stays as it is."""
    if files:
        connection.execute("PRAGMA temp_store = MEMORY")
    try:
        for file in files:
            for statement in statements(file.read_text(encoding="utf-8")):
                created = CREATES.match(statement)
                connection.execute(statement[:created.end()] + "temp." + statement[created.end():] if created
                                   else statement)
    except sqlite3.Error as error:
        raise Refusal(6, "{} has an older format, and the upgrade that this version needs to read it cannot be "
                         "written now: {}".format(path, error)) from error


def create(library):
    private_folder(library.path.parent)
    private_folder(library.sources)
    with storage_errors(library.path), closing(connect(library.path, "rwc")) as connection, transaction(connection):
        apply_migrations(connection, sorted(MIGRATIONS.glob("[0-9]*.sql")))
        connection.execute("INSERT INTO library VALUES (?, ?)", (library.library_id, now()))
        connection.execute("INSERT INTO revisions VALUES (0, 'create', ?)", (now(),))


def check_identity(connection, library):
    found = connection.execute("SELECT library_id FROM library").fetchone()
    if found is None or found["library_id"] != library.library_id:
        raise Refusal(6, "{} holds another library than {}".format(library.path, library.library_id))


def current_revision(connection):
    return connection.execute("SELECT max(revision) FROM revisions").fetchone()[0]


@contextmanager
def reading(library):
    """Yield a connection and the library revision. Every query inside sees that one revision, and the format is
    checked at that revision too. A read upgrades an older library only when it can do so at once. If the storage
    cannot take the write now, the read shows the new tables as a preview, so what another process upgrades in
    the meantime is never hidden."""
    path = library.path
    with storage_errors(path), closing(connect_to_read(path)) as connection:
        if pending_migrations(connection, path):
            try:
                upgrade(path, wait=0)
            except (OSError, sqlite3.OperationalError) as error:
                if not cannot_write_now(error):
                    raise
        with transaction(connection, "DEFERRED"):
            preview_migrations(connection, path, pending_migrations(connection, path))
            check_identity(connection, library)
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
    """A write needs the current format, so it upgrades an older library first and fails when it cannot."""
    path = library.path
    with storage_errors(path), closing(connect(path, "rw")) as connection:
        if pending_migrations(connection, path):
            upgrade(path)
        with transaction(connection):
            check_identity(connection, library)
            yield Change(connection, library, expected)


def file_digest(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while block := file.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()
