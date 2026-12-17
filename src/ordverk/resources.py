"""Indexed, attributed terminology and translation memories; private dictionary builds."""
from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import sqlite3
import subprocess
import urllib.error
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import polib
from lxml import etree as ET

from . import __version__
from .catalog import XML_LANG, atomic_write, digest, localname, parse_xml, text_content
from .importers import check_cancel, download
from .settings import data_dir

REVISIONS = {
    "swedish-tm": "591ede0b3ad51735c2a7decff77efe55dd76f3e4",
    "swedish-foss-terminology": "063c2d9bcb8581ca26ace192e72730950218d143",
    "hunspell-sv": "e59c1cd177c870e4bfa830cd24efdbd5f88ee87d",
    "aspell-sv": "2323276d793061f77ad36efd5ecedc48be3cbfb9",
}
ECOSYSTEMS = ("gnome", "kde", "mozilla", "ubuntu", "fedora", "libreoffice", "xfce", "tp",
              "transifex", "weblate", "blender", "inkscape", "stellarium", "qgis", "scummvm")


@dataclass(frozen=True)
class Suggestion:
    source: str
    target: str
    origin: str
    score: float | None
    context: str = ""
    kind: str = "tm"


class ResourceStore:
    def __init__(self, directory=None):
        self.directory = (Path(directory) if directory else data_dir()).expanduser().absolute()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = self.directory / "resources.sqlite3"
        self.versions_path = self.directory / "versions.json"
        self.versions = json.loads(self.versions_path.read_text()) if self.versions_path.exists() else {}
        with self.connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS memory (
                    id INTEGER PRIMARY KEY, source TEXT, target TEXT, origin TEXT, context TEXT,
                    UNIQUE(source, target, origin, context));
                CREATE INDEX IF NOT EXISTS memory_source ON memory(source);
                CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(source, content=memory, content_rowid=id);
                CREATE TRIGGER IF NOT EXISTS memory_insert AFTER INSERT ON memory BEGIN
                    INSERT INTO memory_fts(rowid, source) VALUES(new.id, new.source);
                END;
                CREATE TRIGGER IF NOT EXISTS memory_delete AFTER DELETE ON memory BEGIN
                    INSERT INTO memory_fts(memory_fts, rowid, source) VALUES('delete', old.id, old.source);
                END;
                CREATE TABLE IF NOT EXISTS imports (identity TEXT PRIMARY KEY, digest TEXT, count INTEGER);
            """)

            # Older caches merged project-specific senses. Preserve their entries
            # and force the next import to reread the source metadata.
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(terms)")}
            migrate = columns and "context" not in columns
            if migrate:
                db.execute("ALTER TABLE terms RENAME TO old_terms")
            db.execute("""CREATE TABLE IF NOT EXISTS terms (
                normalized TEXT, source TEXT, target TEXT, confidence REAL, origin TEXT,
                context TEXT NOT NULL DEFAULT '', entry_id TEXT NOT NULL DEFAULT '',
                PRIMARY KEY(normalized, source, target, origin, context, entry_id))""")
            if migrate:
                db.execute("""INSERT INTO terms(normalized, source, target, confidence, origin)
                              SELECT normalized, source, target, confidence, origin FROM old_terms""")
                db.execute("DELETE FROM imports WHERE identity IN (SELECT DISTINCT origin FROM old_terms)")
                db.execute("DROP TABLE old_terms")
            db.execute("CREATE INDEX IF NOT EXISTS terms_source ON terms(source)")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def counts(self):
        with self.connect() as db:
            return {name: db.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in ("memory", "terms")}

    def import_memory(self, path, origin=None, cancel=None):
        path = Path(path)
        if path.suffix.lower() != ".tmx":
            return self.import_po(path, origin, cancel)
        identity = origin or str(path.absolute())
        with path.open("rb") as stream, self.connect() as db:
            check_cancel(cancel)
            # Parsing changes can alter contexts even for byte-identical input.
            sha = "tmx-v2:" + hashlib.file_digest(stream, "sha256").hexdigest()
            stream.seek(0)
            old = db.execute("SELECT digest,count FROM imports WHERE identity=?", (identity,)).fetchone()
            if old and old["digest"] == sha:
                return old["count"]
            db.execute("DELETE FROM memory WHERE origin=?", (identity,))
            count = 0
            try:
                for source, target, context in tmx_rows(stream, cancel):
                    count += db.execute(
                        "INSERT OR IGNORE INTO memory(source,target,origin,context) VALUES(?,?,?,?)",
                        (source, target, identity, context)).rowcount
            except ET.XMLSyntaxError as exc:
                raise ValueError(f"Ogiltig TMX-fil: {exc}") from exc
            if not count:
                raise ValueError("TMX-filen saknar användbara engelska och svenska segmentpar.")
            db.execute("INSERT OR REPLACE INTO imports VALUES(?,?,?)", (identity, sha, count))
            return count

    def import_po(self, path, origin=None, cancel=None):
        path = Path(path)
        identity = origin or str(path.absolute())
        sha = digest(path.read_bytes())
        with self.connect() as db:
            old = db.execute("SELECT digest, count FROM imports WHERE identity=?", (identity,)).fetchone()
            if old and old["digest"] == sha:
                return old["count"]
        po = polib.pofile(str(path))
        language = po.metadata.get("Language", "").lower()
        if language and not language.startswith("sv"):
            raise ValueError("Översättningsminnet måste ha svenska som målspråk.")
        count = 0
        with self.connect() as db:
            db.execute("DELETE FROM memory WHERE origin=?", (identity,))
            for entry in po:
                check_cancel(cancel)
                if entry.obsolete or "fuzzy" in entry.flags or not entry.msgid or not entry.msgstr:
                    continue
                context = entry.msgctxt or entry.comment or ", ".join(p for p, _ in entry.occurrences)
                db.execute("INSERT OR IGNORE INTO memory(source,target,origin,context) VALUES(?,?,?,?)",
                           (entry.msgid, entry.msgstr, identity, context))
                count += 1
            db.execute("INSERT OR REPLACE INTO imports VALUES(?,?,?)", (identity, sha, count))
        return count

    def import_terms(self, path, origin=None, cancel=None):
        path = Path(path)
        identity = origin or str(path.absolute())
        sha = digest(path.read_bytes())
        with self.connect() as db:
            old = db.execute("SELECT digest, count FROM imports WHERE identity=?", (identity,)).fetchone()
            if old and old["digest"] == sha:
                return old["count"]
            count = 0
            db.execute("DELETE FROM terms WHERE origin=?", (identity,))
            for row in term_rows(path):
                check_cancel(cancel)
                confidence = float(row["confidence"]) if row["confidence"] is not None else None
                if confidence is not None and not 0 <= confidence <= 1:
                    raise ValueError("Termens konsensus ska vara mellan 0 och 1.")
                if not (row["source"] or "").strip() or not (row["canonical"] or "").strip():
                    raise ValueError("Termfilen innehåller en tom källtext eller översättning.")
                db.execute("INSERT OR REPLACE INTO terms VALUES(?,?,?,?,?,?,?)",
                           (row["source"].casefold(), row["source"], row["canonical"], confidence,
                            identity, row.get("context") or row.get("project") or "", row.get("id") or ""))
                count += 1
            db.execute("INSERT OR REPLACE INTO imports VALUES(?,?,?)", (identity, sha, count))
        return count

    def remember(self, source, target, context="", origin="Egen granskning"):
        if not source or not target:
            return
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO memory(source,target,origin,context) VALUES(?,?,?,?)",
                       (source, target, origin, context))

    def memory(self, source, context="", limit=8, alternate_sources=()):
        # Include alternate source text (for example the current translation) in
        # candidate retrieval, but score every result against the original.
        search_sources = list(dict.fromkeys((source, *alternate_sources)))
        with self.connect() as db:
            rows = []
            for search_source in search_sources:
                rows.extend(db.execute(
                    "SELECT * FROM memory WHERE source=? ORDER BY (context=?) DESC, id LIMIT 60",
                    (search_source, context),
                ))
                tokens = list(dict.fromkeys(re.findall(r"\w+", search_source.casefold())))[:12]
                if tokens:
                    query = " OR ".join('"' + token + '"' for token in tokens)
                    rows.extend(db.execute("""SELECT memory.* FROM memory_fts JOIN memory ON memory.id=memory_fts.rowid
                        WHERE memory_fts MATCH ? ORDER BY bm25(memory_fts) LIMIT 80""", (query,)))
        # Keep the requested sense when otherwise identical hits share an origin.
        if context:
            rows.sort(key=lambda row: row["context"] != context)
        results, seen = [], set()
        for row in rows:
            identity = (row["source"], row["target"], row["origin"])
            if identity in seen:
                continue
            seen.add(identity)
            score = SequenceMatcher(None, source, row["source"], autojunk=False).ratio()
            if score >= 0.55:
                results.append(Suggestion(row["source"], row["target"], row["origin"], score, row["context"]))
        results.sort(key=lambda r: (r.score, bool(context and r.context == context),
                                    r.origin == "Egen granskning"), reverse=True)
        return results[:limit]

    def exact_translation(self, source, context=""):
        """Resolve the complete candidate set, never a truncated display list."""
        with self.connect() as db:
            rows = list(db.execute("SELECT target, origin, context FROM memory WHERE source=?", (source,)))
            contextual = [r for r in rows if context and r["context"] == context]
            rows = contextual or rows
            targets = {r["target"] for r in rows}
            if len(targets) == 1:
                return next(iter(targets)), rows[0]["origin"]
            if targets:
                return None  # Ambiguous memories need human judgment or AI context.
            rows = list(db.execute("SELECT target, origin, context FROM terms WHERE source=?", (source,)))
            rows = [r for r in rows if context and r["context"] == context] or rows
            targets = {r["target"] for r in rows}
            if len(targets) == 1:
                return next(iter(targets)), "Terminologi · " + rows[0]["origin"]
        return None

    def terminology(self, source, limit=12):
        words = list(re.finditer(r"[\w-]+", source))
        keys = {source.casefold()}
        # Extract source substrings so hyphens, punctuation and case retain their meaning.
        for start in range(len(words)):
            for end in range(start, min(start + 6, len(words))):
                keys.add(source[words[start].start():words[end].end()].casefold())
        keys = sorted(keys, key=len, reverse=True)[:300]
        if not keys:
            return []
        with self.connect() as db:
            rows = db.execute("SELECT * FROM terms WHERE normalized IN (" + ",".join("?" for _ in keys)
                              + ") ORDER BY length(source) DESC, confidence DESC LIMIT ?", (*keys, limit))
            return [Suggestion(r["source"], r["target"], r["origin"], r["confidence"], r["context"], kind="term") for r in rows]

    def fetch(self, repo, filename, cancel=None):
        destination = self.directory / "upstream" / repo / filename
        destination.parent.mkdir(parents=True, exist_ok=True)
        version = self.versions.get(repo, {})
        revision = version.get("revision", REVISIONS[repo])
        blob = version.get("blobs", {}).get(filename)
        url = f"https://raw.githubusercontent.com/yeager/{repo}/{revision}/{filename}"
        manifest_path = self.directory / "provenance.json"
        manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
        saved = manifest.get(f"{repo}/{filename}", {})
        same = saved.get("url") == url or bool(blob and saved.get("blob") == blob)
        if destination.exists() and same and saved.get("sha256") == digest(destination.read_bytes()):
            return destination
        data = download(url, limit=(104 if repo == "swedish-tm" else 96) * 1024 * 1024, cancel=cancel)
        atomic_write(destination, data)
        manifest[f"{repo}/{filename}"] = {"url": url, "sha256": digest(data), "revision": revision, "blob": blob}
        atomic_write(manifest_path, json.dumps(manifest, indent=2).encode())
        return destination

    def update(self, components, *, progress=lambda message, current=None, total=None: None, cancel=None):
        """Check mutable refs once per launch; pin downloads to the observed tree, retain offline cache."""
        errors = []
        repos = {"tm": "swedish-tm", "tm-small": "swedish-tm", "terms": "swedish-foss-terminology",
                 "hunspell": "hunspell-sv", "aspell": "aspell-sv"}
        checked = set()
        for index, component in enumerate(components):
            check_cancel(cancel)
            repo = repos[component]
            if repo not in checked:
                checked.add(repo)
                progress(f"Söker uppdateringar: {repo}", index, len(components))
                branch = "master" if repo == "aspell-sv" else "main"
                url = f"https://api.github.com/repos/yeager/{repo}/git/trees/{branch}?recursive=1"
                headers = {"User-Agent": f"Ordverk/{__version__}", "Accept": "application/vnd.github+json"}
                old = self.versions.get(repo, {})
                if old.get("etag"):
                    headers["If-None-Match"] = old["etag"]
                try:
                    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
                        data = json.loads(response.read(8 * 1024 * 1024))
                        if data.get("truncated"):
                            raise ValueError("Ofullständig resurslista från GitHub.")
                        self.versions[repo] = {"revision": data["sha"], "etag": response.headers.get("ETag", ""),
                                               "blobs": {e["path"]: e["sha"] for e in data["tree"] if e["type"] == "blob"}}
                    atomic_write(self.versions_path, json.dumps(self.versions, indent=2).encode())
                except urllib.error.HTTPError as exc:
                    if exc.code != 304:
                        errors.append(f"{repo}: HTTP {exc.code}; använder tillgänglig cache.")
                        continue
                except (OSError, ValueError) as exc:
                    errors.append(f"{repo}: {exc}; använder tillgänglig cache.")
                    continue
            try:
                self.install(component, progress=lambda text: progress(text, index, len(components)), cancel=cancel)
                progress(f"Resurs klar: {repo}", index + 1, len(components))
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                errors.append(f"{component}: {exc}")
        return errors

    def install(self, component, *, progress=lambda message: None, cancel=None):
        if component in {"tm", "tm-small"}:
            for ecosystem in (ECOSYSTEMS if component == "tm" else ("xfce",)):
                progress(f"Hämtar och indexerar swedish-tm: {ecosystem}")
                blobs = self.versions.get("swedish-tm", {}).get("blobs", {})
                filename = "sv-transifex-reviewed.tmx" if ecosystem == "transifex" else f"sv-{ecosystem}.tmx"
                if filename not in blobs:
                    filename = f"sv-{ecosystem}.po"
                path = self.fetch("swedish-tm", filename, cancel)
                self.import_memory(path, f"swedish-tm/{ecosystem} · CC BY 4.0", cancel)
        elif component == "terms":
            progress("Hämtar och indexerar Swedish FOSS Terminology")
            path = self.fetch("swedish-foss-terminology", "termbank-flat.csv", cancel)
            self.import_terms(path, "Swedish FOSS Terminology · CC BY 4.0", cancel)
        elif component == "hunspell":
            self.preserve_dictionary("hunspell")
            for name in ("sv_SE.aff", "sv_SE.dic", "LICENSE"):
                progress(f"Hämtar hunspell-sv: {name}")
                self.fetch("hunspell-sv", name, cancel)
            folder = self.directory / "upstream/hunspell-sv"
            lines = (folder / "sv_SE.dic").read_bytes().splitlines()
            if not lines or not lines[0].strip().isdigit() or b"SET " not in (folder / "sv_SE.aff").read_bytes():
                raise ValueError("Hunspell-filerna har inte ett giltigt ordlisteformat. Föregående version används.")
            if shutil.which("hunspell"):
                result = subprocess.run(["hunspell", "-l", "-d", str(folder / "sv_SE")], input="ord\n",
                                        encoding="utf-8", capture_output=True, timeout=20)
                if result.returncode:
                    raise ValueError("Hunspell kunde inte läsa den nya ordlistan. Föregående version används.")
            check_cancel(cancel)
            self.activate_dictionary("hunspell", folder)
        elif component == "aspell":
            self.preserve_dictionary("aspell")
            if not shutil.which("aspell"):
                raise ValueError("Installera Aspell från din Linux-distribution först.")
            for name in ("sv.wl", "sv.dat", "sv.multi", "sv_phonet.dat", "COPYING", "COPYING.LESSER",
                         "COPYING.GPL2", "COPYING.aspell", "Copyright.aspell", "LICENSE.hunspell"):
                progress(f"Hämtar aspell-sv: {name}")
                self.fetch("aspell-sv", f"swedish/{name}", cancel)
            folder = self.directory / "upstream/aspell-sv/swedish"
            build_hash = digest(b"".join((folder / name).read_bytes() for name in ("sv.wl", "sv.dat", "sv_phonet.dat")))
            stamp = folder / "build.sha256"
            if (folder / "sv.rws").exists() and stamp.exists() and stamp.read_text() == build_hash:
                self.activate_dictionary("aspell", folder)
                return self.counts()
            progress("Bygger Aspells svenska ordlista för den här datorn")
            temporary = folder / "sv.build.rws"
            try:
                with (folder / "sv.wl").open("rb") as stream:
                    result = subprocess.run(["aspell", "--lang=sv", "--encoding=utf-8",
                                             f"--local-data-dir={folder}", f"--dict-dir={folder}",
                                             "create", "master", str(temporary)], stdin=stream,
                                            capture_output=True, timeout=120)
                if result.returncode:
                    raise ValueError("Aspell kunde inte bygga ordlistan: " + result.stderr.decode(errors="replace")[:500])
                check_cancel(cancel)
                temporary.replace(folder / "sv.rws")
                atomic_write(stamp, build_hash.encode())
                self.activate_dictionary("aspell", folder)
            finally:
                temporary.unlink(missing_ok=True)
        else:
            raise ValueError(f"Okänd resurs: {component}")
        return self.counts()

    def export_memory(self, path):
        po = polib.POFile()
        po.metadata = {"Language": "sv", "Content-Type": "text/plain; charset=UTF-8",
                       "Plural-Forms": "nplurals=2; plural=(n != 1);"}
        seen = set()
        with self.connect() as db:
            for row in db.execute("SELECT * FROM memory WHERE origin='Egen granskning' ORDER BY id DESC"):
                identity = (row["source"], row["context"])
                if identity in seen:
                    continue
                seen.add(identity)
                po.append(polib.POEntry(msgid=row["source"], msgstr=row["target"], msgctxt=row["context"] or None))
        atomic_write(Path(path), str(po).encode(), 0o644)

    def dictionary_paths(self):
        active = self.active_dictionaries()
        return (self.directory / active.get("hunspell", "upstream/hunspell-sv") / "sv_SE",
                self.directory / active.get("aspell", "upstream/aspell-sv/swedish"))

    def active_dictionaries(self):
        try:
            return json.loads((self.directory / "dictionaries.json").read_text())
        except (OSError, ValueError):
            return {}

    def preserve_dictionary(self, engine):
        if engine in self.active_dictionaries():
            return
        hunspell, aspell = self.dictionary_paths()
        folder = hunspell.parent if engine == "hunspell" else aspell
        required = ("sv_SE.aff", "sv_SE.dic") if engine == "hunspell" else ("sv.rws", "sv.dat")
        if all((folder / name).is_file() for name in required):
            self.activate_dictionary(engine, folder)

    def activate_dictionary(self, engine, folder):
        """Switch a whole immutable dictionary generation in one atomic pointer update."""
        names = ("sv_SE.aff", "sv_SE.dic", "LICENSE") if engine == "hunspell" else (
            "sv.rws", "sv.dat", "sv.multi", "sv_phonet.dat", "COPYING", "COPYING.LESSER",
            "COPYING.GPL2", "COPYING.aspell", "Copyright.aspell", "LICENSE.hunspell")
        files = [(name, (folder / name).read_bytes()) for name in names if (folder / name).exists()]
        identity = digest(b"".join(name.encode() + b"\0" + data for name, data in files))
        generation = self.directory / "dictionaries" / engine / identity
        generation.mkdir(parents=True, exist_ok=True)
        for name, data in files:
            if not (generation / name).exists():
                atomic_write(generation / name, data)
        active = self.active_dictionaries()
        active[engine] = str(generation.relative_to(self.directory))
        atomic_write(self.directory / "dictionaries.json", json.dumps(active).encode())


def term_rows(path):
    if Path(path).suffix.lower() == ".tbx":
        tree = parse_xml(Path(path).read_bytes())
        for entry in tree.getroot().iter():
            if localname(entry) not in {"termEntry", "conceptEntry"}:
                continue
            terms, confidence = {}, None
            for language in entry:
                code = language.get(XML_LANG, "").split("-")[0]
                values = [text_content(e) for e in language.iter() if localname(e) == "term"]
                if values:
                    terms[code] = values[0]
                for note in language.iter():
                    match = re.search(r"Konfidensgrad:\s*([\d.]+)%", text_content(note)) if localname(note) == "note" else None
                    if match:
                        confidence = float(match.group(1)) / 100
            if "en" in terms and "sv" in terms:
                row = {"source": terms["en"], "canonical": terms["sv"], "confidence": confidence}
                for note in entry:
                    if localname(note) != "note" or not text_content(note).lstrip().startswith("{"):
                        continue
                    try:
                        meta = json.loads(text_content(note))
                    except ValueError:
                        continue
                    if isinstance(meta, dict):
                        for field in ("context", "project", "id"):
                            if isinstance(meta.get(field), str):
                                row[field] = meta[field]
                yield row
    else:
        with Path(path).open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not {"source", "canonical"}.issubset(reader.fieldnames or []):
                raise ValueError("Termfilen ska ha kolumnerna source och canonical.")
            for row in reader:
                row["confidence"] = row.get("confidence") or None
                yield row


def tmx_rows(stream, cancel):
    """Stream plain segments. Never guess how to pair plural or inline variants."""
    events = ET.iterparse(stream, events=("start", "end"), resolve_entities=False, no_network=True)
    _, root = next(events)
    if localname(root) != "tmx" or root.getroottree().docinfo.internalDTD:
        raise ValueError("En TMX-fil utan DTD krävs.")
    # Some exporters split one and other across separate units. An unpaired
    # "other" is also used for ordinary strings, so require a matching "one".
    singular_ids = set()
    pending_other = []
    for event, unit in events:
        if event != "end" or localname(unit) != "tu":
            continue
        check_cancel(cancel)
        parent = unit.getparent()
        # Some legacy exports append complete units after </body>.
        if parent is not root and (parent.getparent() is not root or localname(parent) != "body"):
            raise ValueError("Felaktig struktur i TMX-filen.")
        forms = {text_content(child).strip() for child in unit
                 if localname(child) == "prop" and child.get("type") == "plural-form"}
        variants = {"en": [], "sv": []}
        context = []
        for child in unit:
            if localname(child) == "prop" and child.get("type") in {
                    "project", "context", "x-context", "x-msgctxt", "component"}:
                context.append(text_content(child))
            if localname(child) != "tuv":
                continue
            code = re.split("[-_]", child.get(XML_LANG, child.get("lang", "")).lower())[0]
            if code in variants:
                segments = [seg for seg in child if localname(seg) == "seg"]
                value = segments[0].text if len(segments) == 1 and not len(segments[0]) else None
                variants[code].append((child.get("type", ""), value))
        source, target = variants["en"], variants["sv"]
        if len(source) == len(target) == 1:
            left, right = source[0], target[0]
            if left[0] == right[0] and (left[1] or "").strip() and (right[1] or "").strip():
                form = next(iter(forms), "")
                identity = re.sub(r"(?:#|:plural[:-])(?:one|other)$", "", unit.get("tuid", ""))
                if len(forms) > 1 or (form and left[0] and form != left[0]):
                    pass  # Conflicting metadata is not a usable translation.
                elif form == "one":
                    if identity:
                        singular_ids.add(identity)
                    yield left[1], right[1], " · ".join([*context, "singular"])
                elif form == "other" and identity:
                    pending_other.append((identity, left[1], right[1], context))
                elif not form or form == "other":
                    yield left[1], right[1], " · ".join(context)
        elif len(source) == len(target) == 2 and not forms:
            # Transifex marks some plurals explicitly. Their order can differ.
            en, sv = dict(source), dict(target)
            if en.keys() == sv.keys() == {"one", "other"} and all(
                    (value or "").strip() for value in (*en.values(), *sv.values())):
                for form, label in (("one", "singular"), ("other", "plural")):
                    yield en[form], sv[form], " · ".join([*context, label])
        unit.clear()
        while unit.getprevious() is not None:
            del parent[0]
    for identity, source, target, context in pending_other:
        check_cancel(cancel)
        if identity in singular_ids:
            context.append("plural")
        yield source, target, " · ".join(context)
