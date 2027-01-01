"""Back up, restore, and check one library. Only the text index is rebuilt, because the records can remake it."""

from contextlib import closing
import errno
import hashlib
from itertools import chain
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile

from . import Refusal, links, root, search, store

MANIFEST, FORMAT = "manifest.json", 1
SEALED = """SELECT type, name, tbl_name, sql FROM sqlite_master
    WHERE tbl_name != 'passage_index' AND tbl_name NOT GLOB 'passage_index_*' ORDER BY type, name"""
NEW_DATA_HOME = ("set XDG_DATA_HOME to the absolute path of a new, empty folder for the restore, and keep that setting "
                 "on every later synth.py command that uses the restored library. Libraries in the current data home "
                 "are not listed there.")
USE_A_BACKUP = "No command repairs that. To restore a backup beside the damaged library, " + NEW_DATA_HOME
USE_ANOTHER = "Nothing was restored. Use another backup."


def frame(row):
    """Write each value with its kind and its length, so that no two rows share one spelling."""
    parts = []
    for value in row:
        data = value if isinstance(value, bytes) else repr(value).encode()
        parts.append((b"b" if isinstance(value, bytes) else b"v") + b"%d:" % len(data) + data)
    return b"".join(parts) + b"\n"


def content_digest(path):
    """Digest every definition and every row except the text index. Two files with one digest hold the same records,
    whatever happened to the index of either."""
    digest = hashlib.sha256()
    with closing(store.connect(path, "ro")) as connection, store.transaction(connection, "DEFERRED"):
        connection.row_factory, connection.text_factory = None, bytes
        entries = connection.execute(SEALED).fetchall()
        for entry in entries:
            digest.update(frame(entry))
        for kind, name, _, _ in entries:
            if kind == b"table" and name != b"text_index":
                digest.update(frame((name,)))
                for row in connection.execute('SELECT rowid, * FROM "{}" ORDER BY rowid'.format(name.decode())):
                    digest.update(frame(row))
    return digest.hexdigest()


def file_faults(connection):
    try:
        return [row[0] for row in connection.execute("PRAGMA integrity_check") if row[0] != "ok"]
    except sqlite3.DatabaseError as error:
        return [str(error)]


def refuse_damage(connection, path, advice):
    """Stop when SQLite finds a fault in the file. A fault that is gone once a copy in memory drops its text index is
    not damage to the records. The index check reports that one, and a rebuild repairs it. The copy is read through
    a second connection, because a connection cannot copy the file while it holds the write lock."""
    faults = file_faults(connection)
    if faults:
        try:
            file = Path(connection.execute("PRAGMA database_list").fetchone()[2])
            with closing(store.connect(file, "ro")) as reader, closing(sqlite3.connect(":memory:")) as scratch:
                reader.backup(scratch)
                scratch.execute("DROP TABLE IF EXISTS passage_index")
                faults = file_faults(scratch)
        except sqlite3.DatabaseError:
            pass
    if faults:
        raise Refusal(6, "{} is damaged: {}. {}".format(path, faults[0], advice), database="damaged", faults=faults)


def has_index(connection):
    return connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'passage_index'").fetchone() is not None


def is_caught_up(connection):
    return connection.execute("""SELECT indexed_through = (SELECT coalesce(max(passage_no), 0) FROM passages)
        FROM text_index""").fetchone()[0] == 1


def examine_index(connection):
    """Name the state of the text index. `connection` must be a copy that may change, because the check first adds the
    passages that the index lacks, as the next writer would, and then has FTS5 compare the index with the records.
    current: it holds every passage. behind: a writer without FTS5 left passages out, and searches read every passage
    until a writer with FTS5 adds them. stale: it lacks or misstates a passage that it claims, so a search can miss
    one."""
    through = connection.execute("SELECT indexed_through FROM text_index").fetchone()[0]
    last = connection.execute("SELECT coalesce(max(passage_no), 0) FROM passages").fetchone()[0]
    indexed = has_index(connection)
    if through > last or through and not indexed:
        return "stale"
    if through < last or not indexed:
        search.index_new_passages(connection)
    if not has_index(connection):
        return "behind" if last else "current"
    try:
        connection.execute("INSERT INTO passage_index (passage_index, rank) VALUES ('integrity-check', 1)")
    except sqlite3.DatabaseError as error:
        return "not checkable" if "no such module" in str(error) else "stale"
    return "current" if through == last else "behind"


def rebuild_index(connection):
    """Replace the text index with one built from every passage, and write nothing else. Return False when this Python
    has no FTS5 and so cannot remove the index that is there."""
    try:
        connection.execute("DROP TABLE IF EXISTS passage_index")
    except sqlite3.OperationalError as error:
        if "no such module" not in str(error):
            raise
        return False
    connection.execute("UPDATE text_index SET indexed_through = 0")
    search.index_new_passages(connection)
    return True


def kept_files(connection):
    """Map each stored file to the digest the library recorded for it and to the source revisions that use it."""
    files = {}
    for row in connection.execute("""SELECT stored_file, content_sha256, source_revision_id FROM source_revisions
            WHERE stored_file IS NOT NULL ORDER BY rowid"""):
        files.setdefault(row[0], (row[1], []))[1].append(row[2])
    return files


def loose_ends(connection):
    """Return the links and exclusions that name a record that is gone, or one of a type that a link file cannot put
    there. Their ends can be records of several types, so the schema cannot declare them as foreign keys, and SQLite
    does not check them."""
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'links'").fetchone():
        return []

    def table_of(record):
        return links.RECORDS.get(record[:3], ("", "unknown"))[1]
    known = " UNION ALL ".join("SELECT {1} AS id FROM {0}".format(table, column)
                               for _, table, column in links.RECORDS.values())
    gone = {(table, row["rowid"], end): {"table": table, "rowid": row["rowid"], "refers_to": table_of(row["id"])}
            for table, end in (("links", "from_id"), ("links", "to_id"), ("exclusions", "record_id"))
            for row in connection.execute(
                "SELECT rowid, {1} AS id FROM {0} WHERE NOT EXISTS (SELECT 1 FROM ({2}) AS known WHERE known.id = {1})"
                .format(table, end, known))}
    legal = [(kind, *pair) for kind, pairs in links.ENDS.items() for pair in pairs]
    misplaced = [("links", row, *links.misplaced_end(row["kind"], row["from_id"], row["to_id"]))
                 for row in connection.execute(
                     "SELECT rowid, * FROM links WHERE (kind, substr(from_id, 1, 3), substr(to_id, 1, 3)) NOT IN "
                     "(VALUES {})".format(", ".join(["(?, ?, ?)"] * len(legal))), list(chain.from_iterable(legal)))]
    misplaced += [("exclusions", row, "record_id", links.EXCLUDABLE) for row in connection.execute(
        "SELECT rowid, * FROM exclusions WHERE substr(record_id, 1, 3) NOT IN ({})".format(
            ", ".join("?" * len(links.EXCLUDABLE))), links.EXCLUDABLE)]
    return [*gone.values(), *(
        {"table": table, "rowid": row["rowid"], "refers_to": table_of(row[end]), "end": end,
         "allowed": sorted(map(table_of, allowed))}
        for table, row, end, allowed in misplaced if (table, row["rowid"], end) not in gone)]


def describe_reference(entry):
    if "allowed" in entry:
        return "the {} of a {} record is a {} record, and only {} can be there".format(
            entry["end"], entry["table"], entry["refers_to"], " or ".join(entry["allowed"]))
    return "a {table} record points at a {refers_to} record that is gone".format(**entry)


def compare_sources(folder, kept, found):
    """Sort the library's files into intact, missing, and changed. `found` maps each file that exists to its digest."""
    def listed(names):
        return [{"file": str(folder / name), "source_revisions": kept[name][1]} for name in sorted(names)]
    missing = [name for name in kept if name not in found]
    changed = [name for name in kept if name in found and found[name] != kept[name][0]]
    return {"kept": len(kept) - len(missing) - len(changed), "missing": listed(missing), "changed": listed(changed)}


def sync_folder(folder):
    descriptor = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def copy_file(source, target):
    """Copy a file to a name that is free, and return the digest of the bytes that reached the disk."""
    digest = hashlib.sha256()
    with open(source, "rb") as original, open(target, "xb") as copy:
        while block := original.read(1 << 20):
            digest.update(block)
            copy.write(block)
        copy.flush()
        os.fsync(copy.fileno())
    return digest.hexdigest()


def refuse_populated(folder):
    raise Refusal(5, "{} already holds files, and a backup never replaces anything. Name a new folder.".format(folder))


def aliases_of(catalog, library):
    return root.aliases(catalog, {"library_id": library.library_id, "name": library.name})


def run_backup(arguments):
    folder = arguments.folder.resolve()
    with root.catalog_to_read() as catalog:
        library = root.lookup(catalog, arguments.library)
        aliases = aliases_of(catalog, library)
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        refuse_populated(folder)
    staged = None
    try:
        with store.reading(library) as (connection, revision):
            refuse_damage(connection, library.path, USE_A_BACKUP)
            kept = kept_files(connection)
            folder.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            staged = Path(tempfile.mkdtemp(prefix=".partial-backup-", dir=folder.parent))
            store.private_folder(staged / "sources")
            with closing(sqlite3.connect(staged / "library.sqlite")) as copy:
                connection.backup(copy)
        with open(staged / "library.sqlite", "r+b") as database:
            os.fsync(database.fileno())
        found = {}
        for name in kept:
            try:
                found[name] = copy_file(library.sources / name, staged / "sources" / name)
            except FileNotFoundError:
                continue
        manifest = {"format": FORMAT, **library.describe(revision), "created_at": store.now(),
                    "content_sha256": content_digest(staged / "library.sqlite"), "sources": found,
                    **({"aliases": aliases} if aliases else {})}
        sync_folder(staged / "sources")
        with open(staged / MANIFEST, "x", encoding="utf-8") as file:
            json.dump(manifest, file, ensure_ascii=False, indent=1, sort_keys=True)
            file.flush()
            os.fsync(file.fileno())
        sync_folder(staged)
        try:
            os.rename(staged, folder)
        except OSError as error:
            if error.errno in (errno.ENOTEMPTY, errno.EEXIST, errno.ENOTDIR):
                refuse_populated(folder)
            raise
        staged = None
        sync_folder(folder.parent)
    except BaseException:
        if staged is not None:
            shutil.rmtree(staged, ignore_errors=True)
        raise
    return {**library.describe(revision), "backup": str(folder), "content_sha256": manifest["content_sha256"],
            "sources": compare_sources(library.sources, kept, found)}


def read_manifest(backup):
    path = backup / MANIFEST
    if not backup.is_dir():
        raise Refusal(2, "{} is not a folder".format(backup))
    if not path.is_file():
        raise Refusal(6, "{} has no {}, so the backup is not complete. {}".format(backup, MANIFEST, USE_ANOTHER))
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        valid = manifest["format"] == FORMAT and root.LIBRARY_ID.fullmatch(manifest["library_id"]) and \
            type(manifest["revision"]) is int and isinstance(manifest["library"], str) and \
            isinstance(manifest["content_sha256"], str) and isinstance(manifest.get("aliases", []), list) and \
            all(isinstance(alias, str) for alias in manifest.get("aliases", [])) and all(
                isinstance(digest, str) and name == Path(name).name and name not in ("", ".", "..")
                for name, digest in manifest["sources"].items())
    except (ValueError, KeyError, TypeError, AttributeError):
        manifest, valid = None, False
    if not valid:
        raise Refusal(6, "{} is not a digest list that this version of the skill can read. {}".format(
            path, USE_ANOTHER))
    return manifest


def refuse_collision(catalog, library_id, name):
    held = catalog.execute("SELECT name FROM libraries WHERE library_id = ?", (library_id,)).fetchone()
    if held:
        raise Refusal(5, "this library is already here as {!r}, and a restore never replaces a library. If the one "
                         "here is damaged, {}".format(held["name"], NEW_DATA_HOME),
                      library=held["name"], library_id=library_id)
    owner = catalog.execute("SELECT * FROM names WHERE key = ?", (root.name_key(name),)).fetchone()
    if owner:
        raise Refusal(5, "the name {!r} already belongs to {}. Give the restored library another --name.".format(
            owner["name"], owner["library_id"]), library_id=owner["library_id"])


def claim_aliases(catalog, library, wanted):
    """Give the library each alias that is free here. Return the aliases it has and the ones it could not get."""
    refused = []
    for alias in wanted:
        try:
            root.claim_name(catalog, root.clean_name(alias), library.library_id)
        except Refusal as refusal:
            refused.append({"alias": alias, "reason": str(refusal), **refusal.details})
    names = {"aliases": aliases_of(catalog, library), "aliases_not_restored": refused}
    return {key: value for key, value in names.items() if value}


def unpack(backup, manifest, library):
    """Copy the backup into the library's new folder and build its text index again. Refuse the backup unless the
    files, and the records after the last write, match its digest list. Return whether the index could be built."""
    store.private_folder(library.sources)
    sealed = backup / "library.sqlite"
    copy_file(sealed, library.path)
    wrong = []
    for name, digest in manifest["sources"].items():
        try:
            if copy_file(backup / "sources" / name, library.sources / name) != digest:
                wrong.append(name)
        except FileNotFoundError:
            wrong.append(name)
    if wrong:
        files = [str(backup / "sources" / name) for name in sorted(wrong)]
        raise Refusal(6, "{} is missing or does not match its digest in {}. {}".format(files[0], MANIFEST, USE_ANOTHER),
                      files=files)
    with store.storage_errors(sealed):
        with closing(store.connect(library.path, "rw")) as connection, store.transaction(connection):
            refuse_damage(connection, sealed, USE_ANOTHER)
            store.pending_migrations(connection, sealed)
            built = rebuild_index(connection)
        if content_digest(library.path) != manifest["content_sha256"]:
            raise Refusal(6, "the records in {} are not the ones that {} seals. {}".format(
                sealed, MANIFEST, USE_ANOTHER))
    sync_folder(library.sources)
    return built


def run_restore(arguments):
    backup = arguments.folder
    manifest = read_manifest(backup)
    name = root.clean_name(arguments.name or manifest["library"])
    with root.catalog_to_write() as catalog:
        refuse_collision(catalog, manifest["library_id"], name)
    folder = root.data_root().resolve() / "libraries"
    store.private_folder(folder)
    staged = Path(tempfile.mkdtemp(prefix=manifest["library_id"] + ".", dir=folder))
    try:
        library = store.Library(manifest["library_id"], name, staged / "library.sqlite")
        built = unpack(backup, manifest, library)
        with store.reading(library) as (connection, revision):
            kept = kept_files(connection)
            index = "not checkable" if not built else "current" if is_caught_up(connection) else "behind"
        if revision != manifest["revision"]:
            raise Refusal(6, "{} is at revision {}, and {} says {}. {}".format(
                backup / "library.sqlite", revision, MANIFEST, manifest["revision"], USE_ANOTHER))
        sync_folder(staged)
        with root.catalog_to_write() as catalog:
            refuse_collision(catalog, library.library_id, name)
            if not (folder / library.library_id).exists():
                os.rename(staged, folder / library.library_id)
                staged = folder / library.library_id
            sync_folder(folder)
            catalog.execute("INSERT INTO libraries VALUES (?, ?, ?, ?)", (
                library.library_id, name, str(Path("libraries") / staged.name / "library.sqlite"), store.now()))
            root.claim_name(catalog, name, library.library_id)
            names = claim_aliases(catalog, library, manifest.get("aliases", []))
            restored, staged = staged, None
    except BaseException:
        if staged is not None:
            shutil.rmtree(staged, ignore_errors=True)
        raise
    return {**library.describe(revision), **names, "path": str(restored / "library.sqlite"), "text_index": index,
            "sources": compare_sources(restored / "sources", kept, manifest["sources"])}


def run_audit(arguments):
    library = root.find(arguments.library)
    with store.storage_errors(library.path), closing(store.connect_to_read(library.path)) as connection, \
            store.transaction(connection, "DEFERRED"):
        refuse_damage(connection, library.path, USE_A_BACKUP)
        store.pending_migrations(connection, library.path)
        held = connection.execute("SELECT library_id FROM library").fetchone()
        if held is None or held["library_id"] != library.library_id:
            raise Refusal(6, "{} holds another library than {}".format(library.path, library.library_id))
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as scratch:
            connection.backup(scratch)
            index = examine_index(scratch)
        revision = store.current_revision(connection)
        references = [{"table": row[0], "rowid": row[1], "refers_to": row[2]}
                      for row in connection.execute("PRAGMA foreign_key_check")] + loose_ends(connection)
        kept = kept_files(connection)
    found = {name: store.file_digest(library.sources / name) for name in kept if (library.sources / name).is_file()}
    sources = compare_sources(library.sources, kept, found)
    problems = [describe_reference(entry) for entry in references]
    problems += ["a source file is missing: " + entry["file"] for entry in sources["missing"]]
    problems += ["a source file changed after it was saved: " + entry["file"] for entry in sources["changed"]]
    if index == "stale":
        problems.append("the text index does not match the saved passages, so a search can miss some. The reindex "
                        "command rebuilds it.")
    report = {**library.describe(revision), "database": "ok", "references": references, "sources": sources,
              "text_index": index, "problems": problems}
    if problems:
        raise Refusal(6, "the audit of {} found {} problem{}. The first: {}".format(
            library.name, len(problems), "s" * (len(problems) > 1), problems[0]), **report)
    return report


def run_reindex(arguments):
    library = root.find(arguments.library)
    with store.writing(library) as change:
        refuse_damage(change.connection, library.path, USE_A_BACKUP)
        if not rebuild_index(change.connection):
            raise Refusal(6, "this Python's SQLite has no FTS5, so it cannot replace the text index. Use a Python "
                             "that has FTS5.")
        index = "current" if has_index(change.connection) else "behind"
        passages = change.connection.execute("SELECT count(*) FROM searchable").fetchone()[0]
    return {**library.describe(change.revision), "text_index": index, "passages": passages}


def register(commands):
    backup = commands.add_parser("backup", help="copy a library and its source files into a new folder", description=(
        "The folder gets library.sqlite, the kept files under sources, and " + MANIFEST + " with a digest of each "
        "file and one digest of the records. The digest list is written last, so a folder without it is not a "
        "complete backup. The output lists every source file that was already missing or changed in the library. The "
        "library's aliases are saved too. Its project bindings are not, because they belong to this machine."))
    backup.add_argument("folder", type=Path, help="a new or empty folder")
    root.library_option(backup)
    backup.set_defaults(run=run_backup)

    restore = commands.add_parser("restore", help="bring a library back from a backup folder", description=(
        "Every source file and every record is checked against the digest list before the library is listed here. "
        "The text index is built again from the records. A restore never replaces a library or takes a name in use. "
        "The output lists each saved alias that could not be used here. Project bindings are not restored, so run "
        "library bind again in each project. To restore beside a damaged copy of the same library, " + NEW_DATA_HOME))
    restore.add_argument("folder", type=Path, help="the backup folder")
    restore.add_argument("--name", help="the library's name here. The default is the name it had")
    restore.set_defaults(run=run_restore)

    audit = commands.add_parser("audit", help="check a library and change nothing", description=(
        "Checks the library file, the references between records, the kept source files, and the text index. "
        "Exit 6 names each problem. A text_index of stale is repaired by reindex. A damaged library file is not."))
    root.library_option(audit)
    audit.set_defaults(run=run_audit)

    reindex = commands.add_parser("reindex", help="rebuild the text index from the saved passages")
    root.library_option(reindex)
    reindex.set_defaults(run=run_reindex)
