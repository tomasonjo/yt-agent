"""store.py: the machine-written data, kept in one Relate store, data/machine.rl, and nowhere else.

Two kinds of data live in this repository. What people and the agent write (lessons, a Short's plan, spec and meta,
the reviews, the owners' comments, the journal, the topics, the concepts, the facts, the playbook, the briefs) stays
in plain files: people read them, git diffs them, and the graph (tools/catalogue.py) is rebuilt from them. What only
machines write, and nobody reads by hand, lives in one permanent Relate store, in two parts, and has no file copy:

  footage   the footage index and what was seen in which seconds of each clip   (tools/index.py: Clip, Tag, TAGGED)
  stats     our Shorts' YouTube numbers, one reading per video per check date   (tools/yt.py stats: Video, Reading, OF)

The graph tools/catalogue.py builds in .cache/graph is the other, transient store: a copy of the files and of this
one, rebuilt whenever one of them is newer. One permanent store and one transient: the permanent one holds what cannot
be made again from the files, the transient one is made again from everything.

A second copy would only be one more thing to keep in sync. This module is the one way in: index.py and yt.py each
describe their part (a Schema; PARTS below names them, and no two parts share a label) and call read() or update();
everyone else asks them (index.py rows, yt.py views, catalogue.py). Not a command, but for one: `python3 tools/store.py
merge-old` builds data/machine.rl from data/footage.rl and data/stats.rl, the two stores of the versions before.

A write takes an exclusive lock (.cache/machine.lock), reads the whole store, every part of it, changes one part in
memory, writes them all as CSV and builds a new store beside the old one with `relate import`, reads that one back and
compares every row of every part with what it should hold, copies the old store to data/machine-backup.rl (one backup,
replaced before each write; nothing reads it) and only then renames the new one into place. A failed write leaves the
store as it was. Readers share the lock and open the store --read-only, so a reader never sees half a write.

Ask the store anything read-only yourself (the label and property names are in each part's Schema):
  tools/bin/relate -d data/machine.rl --read-only --no-agent-mode "MATCH (c:Clip)-[:TAGGED]->(:Tag {name: 'shark'}) RETURN c.label"
"""
import contextlib
import csv
import fcntl
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELATE = ROOT / "tools" / "bin" / "relate"
PATH = Path(os.environ.get("STORE_DIR") or ROOT / "data") / "machine.rl"
BACKUP = PATH.with_name("machine-backup.rl")
LOCK = ROOT / ".cache" / "machine.lock"
PARTS = (("index", "FOOTAGE"), ("yt", "STATS"))   # (module, Schema): every part of the store, loaded on every write


class StoreError(Exception):
    pass


class Schema:
    """One part of the store: its node tables and its relationship tables (its labels are its own).

    nodes: [(Label, key, [(prop, type), ...])]   the key is a string property, unique within the label
    rels:  [(TYPE, StartLabel, EndLabel, [(prop, type), ...])]   a row has 'start' and 'end' (the two keys)
    type: 'string', 'int', 'float' or 'boolean'. Every table also gets `seq`, its rows' order; read() keeps it.
    """

    def __init__(self, name, nodes, rels=()):
        self.name, self.nodes, self.rels = name, list(nodes), list(rels)
        self.path, self.backup = PATH, BACKUP   # the one store: every part lives in it

    def empty(self):
        return {t[0]: [] for t in self.nodes + self.rels}


def parts():
    """Every part of the store, so that a write of one never drops another."""
    import importlib
    out = [getattr(importlib.import_module(m), name) for m, name in PARTS]
    seen = {}
    for sc in out:
        for lab in [x[0] for x in sc.nodes + sc.rels]:
            if lab in seen:
                raise StoreError(f"two parts of the store use the label {lab}: {seen[lab]} and {sc.name}")
            seen[lab] = sc.name
    return out


# ---------- values ----------
def canon(v, typ):
    """The value as the store gives it back: '' and None are null, numbers are numbers, text has no line breaks."""
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return None
    if typ == "int":
        return int(float(v))
    if typ == "float":
        return round(float(v), 6)
    if typ == "boolean":
        return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes")
    return re.sub(r"[\r\n]+", " ", str(v))


def cell(v, typ):
    v = canon(v, typ)
    if v is None:
        return ""
    if typ == "boolean":
        return "true" if v else "false"
    if typ in ("int", "float"):
        return repr(v)
    return '"' + v.replace('"', '""') + '"'


def columns(schema, name):
    for lab, key, props in schema.nodes:
        if lab == name:
            return [(key, "string")] + props
    for typ, a, b, props in schema.rels:
        if typ == name:
            return [("start", "string"), ("end", "string")] + props
    raise KeyError(name)


def canonical(schema, tables):
    return {name: [tuple(canon(r.get(c), t) for c, t in columns(schema, name)) for r in tables.get(name, [])]
            for name in [x[0] for x in schema.nodes + schema.rels]}


# ---------- relate ----------
def relate(*args):
    if not os.access(RELATE, os.X_OK):
        raise StoreError(f"missing {RELATE.relative_to(ROOT)}: download it from https://github.com/relatedb/relate")
    env = dict(os.environ, DO_NOT_TRACK="1")
    return subprocess.run([str(RELATE), *args], capture_output=True, text=True, env=env)


def query(path, q, **params):
    """One read-only question to a store file; the rows as dicts."""
    args = []
    for k, v in sorted(params.items()):
        args += ["--param", f"{k}={json.dumps(v)}"]
    p = relate("-d", str(path), "--read-only", "--no-agent-mode", "--max-rows", "0", "--mode", "jsonl", *args, q)
    if p.returncode:
        raise StoreError(f"relate failed on {path} (exit {p.returncode}):\n{p.stdout}{p.stderr}")
    return [json.loads(x) for x in p.stdout.splitlines() if x.strip()]


def read_tables(schema, path):
    out = {}
    for lab, key, props in schema.nodes:
        ret = ", ".join(f"n.{c} AS {c}" for c, _ in [(key, "string")] + props)
        out[lab] = query(path, f"MATCH (n:{lab}) RETURN {ret} ORDER BY n.seq")
    for typ, a, b, props in schema.rels:
        ka = next(k for l, k, _ in schema.nodes if l == a)
        kb = next(k for l, k, _ in schema.nodes if l == b)
        ret = ", ".join([f"x.{ka} AS start", f"y.{kb} AS end"] + [f"r.{c} AS {c}" for c, _ in props])
        out[typ] = query(path, f"MATCH (x:{a})-[r:{typ}]->(y:{b}) RETURN {ret} ORDER BY r.seq")
    return out


@contextlib.contextmanager
def locked(schema, mode):
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "a") as f:
        fcntl.flock(f, mode)
        yield


def shown(path):
    """A path as people read it: relative to the repository when inside it."""
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def exists(schema=None):
    return PATH.is_file()


def read(schema):
    """Every table of the store, in the order written ({} tables when there is no store yet)."""
    with locked(schema, fcntl.LOCK_SH):
        return read_tables(schema, schema.path) if exists(schema) else schema.empty()


def ask(schema, q, **params):
    """A read-only question of your own to the store ([] when there is no store yet)."""
    with locked(schema, fcntl.LOCK_SH):
        return query(schema.path, q, **params) if exists(schema) else []


@contextlib.contextmanager
def update(schema):
    """with update(S) as tables: change the lists in place. On a clean exit the store is written (when anything
    changed); on an exception nothing is."""
    with locked(schema, fcntl.LOCK_EX):
        every = {sc.name: sc for sc in parts()}
        every[schema.name] = schema
        held = {n: (read_tables(sc, PATH) if exists() else sc.empty()) for n, sc in every.items()}
        tables = held[schema.name]
        before = canonical(schema, tables)
        yield tables
        if canonical(schema, tables) != before or not exists():
            write_locked(list(every.values()), held)


def write_locked(schemas, held):
    """Write every part (held: {part name: tables}) as one new store, check it, and move it into place."""
    PATH.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".machine-new-", dir=PATH.parent))   # beside the store: the rename is atomic
    try:
        new = work / "machine.rl"
        args = []
        for schema in schemas:
            args += part_csv(work, schema, held[schema.name])
        if args:
            p = relate("import", "-d", str(new), *args, "--json", "--max-rows", "20")
        else:   # nothing to hold: an empty store (opening a new .rl path creates one)
            p = relate("-d", str(new), "--no-agent-mode", "RETURN 1")
        if p.returncode:
            raise StoreError(f"relate import failed, {PATH.name} unchanged:\n{p.stdout}{p.stderr}")
        for schema in schemas:
            want, got = canonical(schema, held[schema.name]), canonical(schema, read_tables(schema, new))
            for name in want:
                if want[name] != got[name]:
                    bad = next((i for i, (x, y) in enumerate(zip(want[name], got[name])) if x != y), min(len(want[name]), len(got[name])))
                    raise StoreError(f"the new {PATH.name} does not read back as written ({schema.name}: {name}: {len(want[name])} "
                                     f"rows written, {len(got[name])} read; first difference at row {bad + 1}); the store is unchanged")
        if exists():
            tmp = BACKUP.with_name(BACKUP.name + ".tmp")
            shutil.copy2(PATH, tmp)
            os.replace(tmp, BACKUP)
        os.replace(new, PATH)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def part_csv(work, schema, tables):
    """One part's tables as CSV files in work; the arguments for `relate import` (a table with no rows is left out)."""
    args = []
    for lab, key, props in schema.nodes:
        f = work / f"{lab}.csv"
        write_csv(f, [f"{key}:ID({lab})"] + [f"{c}:{t}" for c, t in props] + ["seq:int"],
                  [[cell(r.get(key), "string")] + [cell(r.get(c), t) for c, t in props] + [str(i)]
                   for i, r in enumerate(tables.get(lab, []), 1)])
        if tables.get(lab):   # relate import refuses a file with no rows
            args += ["--nodes", f"{lab}={f}"]
    for typ, a, b, props in schema.rels:
        f = work / f"{typ}.csv"
        write_csv(f, [f":START_ID({a})", f":END_ID({b})"] + [f"{c}:{t}" for c, t in props] + ["seq:int"],
                  [[cell(r.get("start"), "string"), cell(r.get("end"), "string")] + [cell(r.get(c), t) for c, t in props]
                   + [str(i)] for i, r in enumerate(tables.get(typ, []), 1)])
        if tables.get(typ):
            args += ["--relationships", f"{typ}={f}"]
    return args


def write_csv(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(",".join(header) + "\n")
        for r in rows:
            f.write(",".join(r) + "\n")


def read_csv(path):
    """A plain CSV with a header (the shipped examples) -> a list of dicts."""
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def tsv(cols, rows):
    """Rows as TSV text with a header, for printing."""
    out = io.StringIO()
    out.write("\t".join(cols) + "\n")
    for r in rows:
        out.write("\t".join("" if r.get(c) is None else re.sub(r"[\t\r\n]+", " ", str(r.get(c))) for c in cols) + "\n")
    return out.getvalue()


def merge_old():
    """One time: data/footage.rl and data/stats.rl (the versions before) -> data/machine.rl, checked row for row."""
    old = {"footage": PATH.with_name("footage.rl"), "stats": PATH.with_name("stats.rl")}
    with locked(None, fcntl.LOCK_EX):
        if exists():
            raise StoreError(f"{shown(PATH)} is there already: nothing to merge")
        every = parts()
        held = {sc.name: (read_tables(sc, old[sc.name]) if old.get(sc.name, Path()).is_file() else sc.empty()) for sc in every}
        write_locked(every, held)
    for sc in every:
        n = sum(len(v) for v in held[sc.name].values())
        print(f"{sc.name}: {n} rows" + (f" from {shown(old[sc.name])}" if old[sc.name].is_file() else " (no old store)"))
    print(f"-> {shown(PATH)}, every row read back and checked. The old stores are not read any more: remove them when you like.")


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(ROOT / "tools"))
    if sys.argv[1:] != ["merge-old"]:
        sys.exit(__doc__.strip() + "\n\nusage: python3 tools/store.py merge-old")
    try:
        merge_old()
    except StoreError as e:
        sys.exit(str(e))
