"""Find libraries. The catalog maps names and projects to libraries, and each library keeps its own file."""

from contextlib import closing, contextmanager
import os
from pathlib import Path
import re
import subprocess
import unicodedata

from . import Refusal, store

LIBRARY_ID = re.compile(r"lib-[0-9a-f]{12}")
CATALOG = (
    """CREATE TABLE IF NOT EXISTS libraries (
        library_id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS names (
        key TEXT PRIMARY KEY, name TEXT NOT NULL, library_id TEXT NOT NULL REFERENCES libraries)""",
    """CREATE TABLE IF NOT EXISTS projects (
        key TEXT PRIMARY KEY, library_id TEXT NOT NULL REFERENCES libraries)""",
)


def data_root():
    configured = os.environ.get("XDG_DATA_HOME", "")
    base = Path(configured) if os.path.isabs(configured) else Path.home() / ".local/share"
    return base / "astack/synthesize"


@contextmanager
def catalog_to_write():
    """The tables are committed first, so a write that fails or dies leaves a catalog that can still be read."""
    store.private_folder(data_root())
    path = data_root() / "catalog.sqlite"
    with store.storage_errors(path), closing(store.connect(path, "rwc")) as catalog:
        with store.transaction(catalog):
            for statement in CATALOG:
                catalog.execute(statement)
        with store.transaction(catalog):
            yield catalog


@contextmanager
def catalog_to_read():
    path = data_root() / "catalog.sqlite"
    if path.exists():
        with store.storage_errors(path), closing(store.connect_to_read(path)) as catalog:
            if has_libraries(catalog):
                yield catalog
                return
    raise Refusal(3, "there are no libraries in {}".format(data_root()), libraries=[])


def has_libraries(catalog):
    """No tables is a new root only while no library folder exists. After that, the catalog is damaged."""
    if catalog.execute("SELECT 1 FROM sqlite_master").fetchone() is None and not (data_root() / "libraries").exists():
        return False
    return catalog.execute("SELECT 1 FROM libraries").fetchone() is not None


def clean_name(text):
    name = " ".join(unicodedata.normalize("NFC", text).split())
    if not name or len(name) > 100 or not name.isprintable() or LIBRARY_ID.fullmatch(name.casefold()):
        raise Refusal(2, "a library name needs 1 to 100 printable characters and cannot look like a library ID")
    return name


def name_key(name):
    return unicodedata.normalize("NFKC", name).casefold()


def library_from(row):
    root = data_root().resolve()
    path = (root / row["path"]).resolve()
    if root not in path.parents:
        raise Refusal(6, "{} is outside {}".format(path, root))
    return store.Library(row["library_id"], row["name"], path)


def lookup(catalog, name):
    row = catalog.execute(
        "SELECT * FROM libraries WHERE library_id = ? OR library_id = (SELECT library_id FROM names WHERE key = ?)",
        (name.strip(), name_key(" ".join(name.split())))).fetchone()
    if row is None:
        names = [row["name"] for row in catalog.execute("SELECT name FROM libraries ORDER BY name")]
        raise Refusal(3, "no library is named {!r}. These exist: {}".format(name, ", ".join(names) or "none"),
                      libraries=names)
    return library_from(row)


def find(name):
    with catalog_to_read() as catalog:
        return lookup(catalog, name)


def claim_name(catalog, name, library_id):
    owner = catalog.execute("SELECT * FROM names WHERE key = ?", (name_key(name),)).fetchone()
    if owner is None:
        catalog.execute("INSERT INTO names VALUES (?, ?, ?)", (name_key(name), name, library_id))
    elif owner["library_id"] != library_id:
        raise Refusal(5, "the name {!r} already belongs to {}".format(owner["name"], owner["library_id"]),
                      library_id=owner["library_id"])


def git(folder, *arguments):
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    try:
        result = subprocess.run(["git", "-C", str(folder), *arguments], env=environment, capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def remote_key(url):
    """The host and path of a Git remote. The sign-in, port, and query stay out."""
    match = re.fullmatch(r"[a-z][a-z0-9+.-]*://(?:[^/@]*@)?([^/:]+)(?::\d+)?/+([^?#]+).*", url, re.IGNORECASE) or \
        re.fullmatch(r"(?:[^/@:]+@)?([^/:@]{2,}):/*([^?#]+).*", url)
    if match is None:
        return None
    return "remote:{}/{}".format(match[1].lower(), match[2].rstrip("/").removesuffix(".git"))


def project_keys(folder):
    common = git(folder, "rev-parse", "--git-common-dir")
    if common is None:
        raise Refusal(2, "{} is not in a Git repository. Name the library instead.".format(folder))
    remote = remote_key(git(folder, "remote", "get-url", "origin") or "")
    return [key for key in (remote, "folder:" + os.path.realpath(Path(folder) / common)) if key]


def bound(catalog, folder):
    for key in project_keys(folder):
        row = catalog.execute("SELECT libraries.* FROM projects JOIN libraries USING (library_id) WHERE key = ?",
                              (key,)).fetchone()
        if row:
            return library_from(row)
    raise Refusal(3, "no library is bound to the project in {}".format(folder))


def run_create(arguments):
    name = clean_name(arguments.name)
    with catalog_to_write() as catalog:
        library_id = store.new_id("lib")
        path = Path("libraries") / library_id / "library.sqlite"
        catalog.execute("INSERT INTO libraries VALUES (?, ?, ?, ?)", (library_id, name, str(path), store.now()))
        claim_name(catalog, name, library_id)
        library = store.Library(library_id, name, data_root().resolve() / path)
        store.private_folder(library.path.parent.parent)
        store.create(library)
    return {**library.describe(0), "path": str(library.path)}


def run_list(arguments):
    with catalog_to_read() as catalog:
        rows = catalog.execute("SELECT * FROM libraries ORDER BY name").fetchall()
        return {"root": str(data_root()), "libraries": [
            {"library": row["name"], "library_id": row["library_id"], "aliases": aliases(catalog, row)}
            for row in rows]}


def aliases(catalog, row):
    found = catalog.execute("SELECT name FROM names WHERE library_id = ? AND key != ? ORDER BY name",
                            (row["library_id"], name_key(row["name"])))
    return [alias["name"] for alias in found]


def run_show(arguments):
    with catalog_to_read() as catalog:
        library = lookup(catalog, arguments.name) if arguments.name else bound(catalog, arguments.project)
    with store.reading(library) as (connection, revision):
        counts = {table: connection.execute("SELECT count(*) FROM " + table).fetchone()[0]
                  for table in ("sources", "source_revisions", "packets", "passages", "findings")}
    return {**library.describe(revision), "path": str(library.path), "counts": counts}


def run_alias(arguments):
    alias = clean_name(arguments.alias)
    with catalog_to_write() as catalog:
        library = lookup(catalog, arguments.name)
        claim_name(catalog, alias, library.library_id)
    return {"library": library.name, "library_id": library.library_id, "alias": alias}


def run_bind(arguments):
    keys = project_keys(arguments.project)
    with catalog_to_write() as catalog:
        library = lookup(catalog, arguments.name)
        catalog.executemany("INSERT OR REPLACE INTO projects VALUES (?, ?)",
                            [(key, library.library_id) for key in keys])
    return {"library": library.name, "library_id": library.library_id, "project": keys}


def count(text):
    value = int(text)
    if value < 1:
        raise ValueError
    return value


def library_option(parser):
    parser.add_argument("--library", required=True, metavar="NAME", help="library name, alias, or ID")


def revision_option(parser):
    parser.add_argument("--expect-revision", type=int, metavar="N",
                        help="store nothing and exit 5 unless the library is at this revision")


def register(commands):
    actions = commands.add_parser("library", help="create, list, show, name, or bind a library").add_subparsers(
        dest="action", required=True, metavar="action")
    create = actions.add_parser("create", help="create an empty private library")
    create.add_argument("name")
    create.set_defaults(run=run_create)
    actions.add_parser("list", help="list every library").set_defaults(run=run_list)
    show = actions.add_parser("show", help="show one library, or the one bound to this project")
    show.add_argument("name", nargs="?")
    show.set_defaults(run=run_show)
    alias = actions.add_parser("alias", help="add another name for a library")
    alias.add_argument("name")
    alias.add_argument("alias")
    alias.set_defaults(run=run_alias)
    bind = actions.add_parser("bind", help="remember a library as the suggestion for this Git project")
    bind.add_argument("name")
    bind.set_defaults(run=run_bind)
    for parser in (show, bind):
        parser.add_argument("--project", type=Path, default=Path("."), help="folder in the project")
