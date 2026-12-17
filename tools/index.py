"""index.py: index the footage, so the agent can find a clip without watching every file. New footage is scanned
into the footage part of the one permanent store, data/machine.rl (Relate, and the only copy: no file holds the index), the agent looks
at a few frames of each clip and tags what it sees into the same store, and `fresh` finds the clips of an animal or a
scene, the ones no Short has used first (through the graph). Every reader asks this script (`rows`) or the graph.

  python3 tools/index.py init [--force]
                          build data/machine.rl from the example clips in data/examples/ (clips.csv, clip_tags.csv),
                          so the example Shorts have their footage. Refuses when the store exists (--force replaces it;
                          the old one stays in data/machine-backup.rl). Not needed for your own footage: scan creates
                          the store when there is none
  python3 tools/index.py scan <folder> [--place <place>] [--tz <zone>] [--dry-run]
                          every video file under the folder (.mp4 .mov .m4v; links are followed) into the store:
                          label, path, place, date, time, duration_s, width, height, rotation. Duration, creation
                          time, picture size and rotation come from the file's own MP4/QuickTime headers (no ffprobe).
                          The label is MMDD-HHMMSS of the creation time in --tz, the IANA zone where you filmed
                          (default config.timezone; the files store UTC), -2, -3 when two clips share a second.
                          Scanning again is safe: a known path keeps its label, place and tags; only new files are added
  python3 tools/index.py frames <label>|<video file> [--every 2] [--at 1.5,4,9] [--width 480]
                          frames of a clip into .cache/frames/<label>/t<tenths>.jpg (t0045.jpg = 4.5 s) for the agent to
                          Read. Every 2 s by default, 16 frames at most. Uses ffmpeg when it is on PATH, otherwise
                          config.json -> frames_cmd (below). A video file instead of a label (a render:
                          shorts/<date>/short.mp4 --every 0.5) works the same, into .cache/frames/<its path>/
  python3 tools/index.py tag <label> <tag>[,<tag>...] [--at <from>-<to>] [--note "<what you saw>"]
                          what you saw, into the store (label, tag, from_s, to_s, note); without --at, the whole clip.
                          A tag that is a topic or an alias in data/topics.tsv is filed as that topic ("sharks" ->
                          shark, "the two of us" -> people); an animal's own name stays as written ("blacktip reef
                          shark"), and the graph files it under its animal topic
  python3 tools/index.py untag <label> <tag>
                          remove a tag you got wrong
  python3 tools/index.py remove <label>[ <label>...] | --examples
                          take clips out of the index with their tags (a file you deleted; --examples: the example
                          clips of data/examples/clips.csv, once you have tried them)
  python3 tools/index.py fresh <tag> [--place <place>] [--all]
                          the clips with that tag (a topic includes its subtopics and the animals under it): the ones
                          no Short has used first, then the least used, with the seconds already used and the tagged
                          seconds, so you can choose seconds no Short has shown
  python3 tools/index.py list [--place <place>] [--untagged]
                          the clips, one line each; --untagged: the ones nobody has looked at yet
  python3 tools/index.py rows clips|tags [--place <place>] [--label <L>[,<L>]] [--tag <T>[,<T>]]
                          the store as TSV with a header, for any script or person that needs the rows: clips (label,
                          path, place, date, time, duration_s, width, height, rotation, tags) or tags (label, tag,
                          from_s, to_s, note). --tag keeps the clips or lines with one of these tags, as written

config.json -> frames_cmd, when there is no ffmpeg: a shell command template that writes one JPEG per time into a
folder. Placeholders: {file} the video, {times} the seconds, comma-separated (1.5,4,9), {out} the folder, {width}
the largest side in pixels. It must write {out}/t<tenths, 4 digits>.jpg (t0015.jpg, t0040.jpg); or any *.jpg names
in time order, which this script renames. Example: "python3 ~/bin/grab.py {file} {times} {out} {width}".

In the store (tools/store.py writes it: a lock, a new store built aside and read back, one backup in
data/machine-backup.rl, an atomic rename): (:Clip {label, path, place, date, time, duration_s, width, height,
rotation})-[:TAGGED {from_s, to_s, note}]->(:Tag {name}). A whole-clip tag is a TAGGED from 0 to the clip's end. The
graph (tools/catalogue.py) reads it and adds (Tag)-[:IN]->(Topic) and which Shorts used which seconds.
"""
import contextlib
import math
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT / "tools"))

import store   # noqa: E402

FOOTAGE = store.Schema("footage", nodes=[
    ("Clip", "label", [("path", "string"), ("place", "string"), ("date", "string"), ("time", "string"),
                       ("duration_s", "float"), ("width", "int"), ("height", "int"), ("rotation", "int")]),
    ("Tag", "name", []),
], rels=[
    ("TAGGED", "Clip", "Tag", [("from_s", "float"), ("to_s", "float"), ("note", "string")]),
])
CLIP_COLS = ["label", "path", "place", "date", "time", "duration_s", "width", "height", "rotation", "tags"]
TAG_COLS = ["label", "tag", "from_s", "to_s", "note"]
EXAMPLES = Path("data/examples")
VIDEO = {".mp4", ".mov", ".m4v"}
MAX_FRAMES = 16
EPOCH_1904 = datetime(1904, 1, 1, tzinfo=timezone.utc)


def usage(code=1):
    print(__doc__.strip())
    sys.exit(code)


def config():
    import json
    for n in ("config.json", "config.example.json"):
        if Path(n).is_file():
            try:
                return json.loads(Path(n).read_text(encoding="utf-8"))
            except ValueError as e:
                sys.exit(f"bad JSON in {n}: {e}")
    return {}


def take(args, flag, default=None):
    """Remove `--flag value` from args and return the value."""
    if flag in args:
        i = args.index(flag)
        if i + 1 >= len(args):
            sys.exit(f"{flag} needs a value")
        v = args[i + 1]
        del args[i:i + 2]
        return v
    return default


def flag(args, name):
    if name in args:
        args.remove(name)
        return True
    return False


# ---------- the footage part of data/machine.rl (through tools/store.py) ----------
def fail(e):
    sys.exit(f"index.py: {e}")


def tags_of(tables):
    """The TAGGED rows as tag lines: label, tag, from_s, to_s, note."""
    return [{"label": r["start"], "tag": r["end"], "from_s": r.get("from_s"), "to_s": r.get("to_s"), "note": r.get("note") or ""}
            for r in tables["TAGGED"]]


def set_tags(tables, lines):
    """Replace the TAGGED rows (and the Tag nodes) with these tag lines, sorted by clip, second and tag."""
    lines = sorted(lines, key=lambda x: (x["label"], float(x.get("from_s") or 0), x["tag"]))
    tables["TAGGED"] = [{"start": x["label"], "end": x["tag"], "from_s": x.get("from_s"), "to_s": x.get("to_s"),
                         "note": x.get("note") or ""} for x in lines]
    tables["Tag"] = [{"name": n} for n in sorted({x["tag"] for x in lines})]


def load():
    """(clips, tag lines) as in the store; ([], []) when there is no store yet."""
    try:
        t = store.read(FOOTAGE)
    except store.StoreError as e:
        fail(e)
    return t["Clip"], tags_of(t)


@contextlib.contextmanager
def changing():
    """with changing() as t: t["Clip"] and the tag lines t["lines"] change in place; written on a clean exit."""
    try:
        with store.update(FOOTAGE) as tables:
            t = {"Clip": tables["Clip"], "lines": tags_of(tables)}
            yield t
            tables["Clip"] = t["Clip"]
            set_tags(tables, t["lines"])
    except store.StoreError as e:
        fail(e)


def missing():
    return (f"no footage index yet ({store.shown(FOOTAGE.path)}): python3 tools/index.py init (the examples), "
            "or python3 tools/index.py scan <folder>")


def num_text(v):
    return "" if v is None else f"{v:g}" if isinstance(v, float) else str(v)


def clip_rows(place="", labels=None, tags=None):
    """The clips as dicts (CLIP_COLS; tags is the list of the clip's tag names, in order), filtered."""
    cl, lines = load()
    by = {}
    for x in lines:
        by.setdefault(x["label"], [])
        if x["tag"] not in by[x["label"]]:
            by[x["label"]].append(x["tag"])
    out = []
    for r in cl:
        r = dict(r, tags=by.get(r["label"], []))
        if place and (r.get("place") or "").lower() != place.lower():
            continue
        if labels and r["label"] not in labels:
            continue
        if tags and not set(tags) & set(r["tags"]):
            continue
        out.append(r)
    return out


def tag_rows(labels=None, tags=None):
    """The tag lines as dicts (TAG_COLS), filtered."""
    _, lines = load()
    return [x for x in lines if (not labels or x["label"] in labels) and (not tags or x["tag"] in tags)]


def find_clip(label):
    rows = clip_rows()
    for r in rows:
        if r["label"] == label:
            return r
    if not rows and not FOOTAGE.path.is_file():
        sys.exit(missing())
    near = [r["label"] for r in rows if r["label"].startswith(label[:4])][:8]
    sys.exit(f"no clip {label} in the footage index" + (f". Labels like it: {', '.join(near)}" if near else ". Scan the footage first: python3 tools/index.py scan <folder>"))


def clip_path(r):
    p = Path(os.path.expanduser(r["path"]))
    return p if p.is_absolute() else ROOT / p


# ---------- MP4 / QuickTime headers ----------
def boxes(f, start, end):
    """(type, payload start, payload end) of every box between start and end. Reads only the headers."""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        h = f.read(8)
        if len(h) < 8:
            return
        size, typ = struct.unpack(">I4s", h)
        hdr = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            return
        yield typ.decode("latin-1"), pos + hdr, min(pos + size, end)
        pos += size


def probe(path):
    """{'duration_s', 'created' (UTC datetime or None), 'width', 'height', 'rotation'} from the moov box."""
    out = {"duration_s": None, "created": None, "width": None, "height": None, "rotation": 0}
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        moov = next(((a, b) for t, a, b in boxes(f, 0, size) if t == "moov"), None)
        if not moov:
            raise ValueError("no moov box: not an MP4/QuickTime file, or not finished writing")
        for t, a, b in boxes(f, *moov):
            if t == "mvhd":
                f.seek(a)
                v = f.read(4)[0]
                if v == 1:
                    created, _, scale, dur = struct.unpack(">QQIQ", f.read(28))
                else:
                    created, _, scale, dur = struct.unpack(">IIII", f.read(16))
                out["duration_s"] = round(dur / scale, 2) if scale else None
                if created:
                    out["created"] = EPOCH_1904 + timedelta(seconds=created)
            elif t == "trak" and out["width"] is None:
                tk, handler = None, None
                for t2, a2, b2 in boxes(f, a, b):
                    if t2 == "tkhd":
                        tk = (a2, b2)
                    elif t2 == "mdia":
                        for t3, a3, _ in boxes(f, a2, b2):
                            if t3 == "hdlr":
                                f.seek(a3 + 8)
                                handler = f.read(4).decode("latin-1")
                if handler == "vide" and tk:
                    f.seek(tk[0])
                    v = f.read(4)[0]
                    f.seek(tk[0] + 4 + (32 if v == 1 else 20) + 8 + 8)
                    m = struct.unpack(">9i", f.read(36))
                    w, h = struct.unpack(">II", f.read(8))
                    out["width"], out["height"] = w >> 16, h >> 16
                    a_, b_ = m[0] / 65536, m[1] / 65536
                    out["rotation"] = int(round(math.degrees(math.atan2(b_, a_)) % 360)) % 360
    return out


# ---------- scan ----------
def rel(p):
    """The path as stored in the index: relative to the repo when inside it, else absolute (links not resolved)."""
    p = Path(os.path.abspath(p))
    try:
        return str(p.relative_to(ROOT))
    except ValueError:
        return str(p)


def video_files(folder):
    for d, dirs, files in os.walk(folder, followlinks=True):
        dirs[:] = sorted(x for x in dirs if not x.startswith("."))
        for n in sorted(files):
            if n.startswith(".") or Path(n).suffix.lower() not in VIDEO:   # ._name: macOS metadata on exFAT drives
                continue
            yield Path(d) / n


def cmd_scan(args):
    place = take(args, "--place", "")
    dry = flag(args, "--dry-run")
    tzarg = take(args, "--tz")
    if len(args) != 1:
        usage()
    folder = Path(os.path.expanduser(args[0]))
    if not folder.is_dir():
        sys.exit(f"not a folder: {folder}")
    tz = tzarg or config().get("timezone") or ""
    zone = None
    if tz:
        try:
            from zoneinfo import ZoneInfo
            zone = ZoneInfo(tz)
        except Exception:
            sys.exit(f"unknown time zone {tz}: an IANA name such as Pacific/Tahiti")

    class DryRun(Exception):
        pass

    added = updated = failed = 0
    try:
        with changing() as t:
            rows = t["Clip"]
            by_path = {r["path"]: r for r in rows}
            labels = {r["label"] for r in rows}
            for p in video_files(folder):
                key = rel(p)
                try:
                    m = probe(p)
                except (OSError, ValueError, struct.error) as e:
                    print(f"skip  {key}: {e}")
                    failed += 1
                    continue
                when = (m["created"] or datetime.fromtimestamp(os.path.getmtime(p), timezone.utc)).astimezone(zone)
                info = {"date": when.strftime("%Y-%m-%d"), "time": when.strftime("%H:%M:%S"), "duration_s": m["duration_s"],
                        "width": m["width"], "height": m["height"], "rotation": m["rotation"]}
                if key in by_path:
                    r = by_path[key]
                    types = dict(FOOTAGE.nodes[0][2])
                    if any(store.canon(r.get(k), types[k]) != store.canon(v, types[k]) for k, v in info.items() if v is not None):
                        r.update({k: v for k, v in info.items() if v is not None})
                        updated += 1
                    if place and not r.get("place"):
                        r["place"] = place
                    continue
                label = when.strftime("%m%d-%H%M%S")
                base, n = label, 2
                while label in labels:
                    label = f"{base}-{n}"
                    n += 1
                labels.add(label)
                r = {"label": label, "path": key, "place": place, **info}
                rows.append(r)
                by_path[key] = r
                added += 1
                print(f"add   {label}  {m['duration_s']} s  {m['width']}x{m['height']}"
                      + (f" rot {m['rotation']}" if m["rotation"] else "") + f"  {key}")
            rows.sort(key=lambda r: (r.get("date") or "", r.get("time") or "", r["label"]))
            total = len(rows)
            if dry:
                raise DryRun()   # leaves the store as it was
    except DryRun:
        pass
    zone_name = tz or "this computer's zone"
    print(f"times in {zone_name}" + ("" if tzarg else " (the files store UTC; --tz <zone where you filmed>, e.g. Pacific/Tahiti, for local labels)"))
    print(f"{'(dry run) ' if dry else ''}scan: {added} new, {updated} updated, {failed} skipped; {total} clips in {store.shown(FOOTAGE.path)}")
    if added and not place:
        print("warn: no --place given: the new clips have no place (scan again with --place)")
    if added:
        print("Next: look at each new clip (python3 tools/index.py frames <label>) and tag what you see (index.py tag).")


# ---------- frames ----------
def cmd_frames(args):
    every = float(take(args, "--every", "2"))
    at = take(args, "--at")
    width = int(take(args, "--width", "480"))
    if len(args) != 1:
        usage()
    if Path(args[0]).is_file():   # a render (shorts/<date>/short.mp4) or any video, not a clip
        src = Path(args[0])
        r = {"label": re.sub(r"[^\w.-]+", "_", str(src.with_suffix(""))).strip("._"), "place": "", "rotation": ""}
        try:
            r["duration_s"] = probe(src)["duration_s"]
        except (OSError, ValueError, struct.error) as e:
            sys.exit(f"cannot read {src}: {e}")
    else:
        r = find_clip(args[0])
        src = clip_path(r)
    if not src.exists():
        sys.exit(f"{src} is not there: is the drive plugged in?")
    dur = float(r.get("duration_s") or 0)
    if at:
        times = [float(x) for x in at.split(",") if x.strip()]
    else:
        if dur <= 0:
            sys.exit("the clip has no duration in the index: give the seconds with --at")
        n = int(dur // every) + 1
        if n > MAX_FRAMES:
            every = dur / MAX_FRAMES
            n = MAX_FRAMES
            print(f"(a long clip: one frame every {every:.1f} s; --at for exact seconds)")
        times = [round(min(dur - 0.1, 0.5 + i * every), 1) for i in range(n)]
        times = sorted(set(t for t in times if t >= 0))
    out = Path(".cache/frames") / r["label"]
    out.mkdir(parents=True, exist_ok=True)
    want = {t: out / f"t{int(round(t * 10)):04d}.jpg" for t in times}
    for p in want.values():
        p.unlink(missing_ok=True)
    tmpl = config().get("frames_cmd") or ""
    if shutil.which("ffmpeg"):
        for t, p in want.items():
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(t), "-i", str(src), "-frames:v", "1",
                            "-vf", f"scale='if(gt(iw,ih),{width},-2)':'if(gt(iw,ih),-2,{width})'", "-q:v", "4", str(p)])
    elif tmpl:
        tmp = out / ".new"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        cmd = (tmpl.replace("{file}", shlex.quote(os.path.abspath(src))).replace("{times}", ",".join(f"{t:g}" for t in times))
               .replace("{out}", shlex.quote(str(tmp.resolve()))).replace("{width}", str(width)))
        p = subprocess.run(["sh", "-c", cmd], capture_output=True, text=True)
        if p.returncode:
            sys.exit(f"frames_cmd failed (exit {p.returncode}):\n{p.stdout}{p.stderr}")
        got = sorted(tmp.glob("*.jpg"))
        named = {g.name: g for g in got}
        for t, dst in want.items():
            if dst.name in named:
                named.pop(dst.name).replace(dst)
        rest = sorted(named.values(), key=lambda g: [int(x) for x in re.findall(r"\d+", g.name)] or [0])
        for (t, dst), g in zip([(t, d) for t, d in want.items() if not d.exists()], rest):
            g.replace(dst)
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        sys.exit("No way to grab frames: there is no ffmpeg on PATH and config.json has no frames_cmd.\n"
                 "Either install ffmpeg, or set frames_cmd to a command that writes one JPEG per time, e.g.\n"
                 '  "frames_cmd": "python3 /path/to/grab.py {file} {times} {out} {width}"\n'
                 "(placeholders: {file} {times} {out} {width}; python3 tools/index.py with no arguments for the contract)")
    made = [p for p in want.values() if p.is_file()]
    print(f"{len(made)} of {len(want)} frames of {r['label']} ({r.get('place') or 'no place'}, {dur:g} s"
          + (f", rotation {r['rotation']}" if r.get("rotation") else "") + f") in {out}/:")
    for p in made:
        print(f"  {p}")
    if len(made) < len(want):
        print(f"warn: {len(want) - len(made)} frame(s) missing (past the end of the clip, or the command failed)")
    if not Path(args[0]).is_file():
        print(f"Read them, then: python3 tools/index.py tag {r['label']} <what you saw> --at <from>-<to> --note \"...\"")


# ---------- tags ----------
def norm_tag(word):
    """A topic or alias -> the topic; an animal's own name stays as written (lowercase)."""
    import catalogue as cat
    w = re.sub(r"\s+", " ", word.strip().lower())
    topics = cat.load_topics()
    t = cat.resolve_topic(w, topics)
    animals = set(cat.subtree(topics, "animal")) - {"animal"} if "animal" in topics else set()
    words = [x for n in animals for x in (n, *topics[n]["aliases"])]
    if not t:
        for x in words:   # "grey reef sharks" -> "grey reef shark", so the graph files it under shark
            if re.search(rf"\b{re.escape(x)}e?s$", w):
                return re.sub(r"(?<=" + re.escape(x[-1]) + r")e?s$", "", w)
        return w
    if t in animals and w not in (t, t + "s", t + "es"):
        one = re.sub(r"(?<!s)s$", "", w)
        return one if one in words else w   # "stingray", "fur seal": the animal itself, filed under its topic
    return t


def cmd_tag(args):
    at = take(args, "--at")
    note = take(args, "--note", "")
    if len(args) != 2:
        usage()
    r = find_clip(args[0])
    dur = float(r.get("duration_s") or 0)
    a, b = 0.0, dur
    if at:
        m = re.fullmatch(r"\s*([\d.]+)\s*-\s*([\d.]+)\s*", at)
        if not m:
            sys.exit("--at needs <from>-<to> in seconds, e.g. --at 3-8.5")
        a, b = float(m.group(1)), float(m.group(2))
        if not (0 <= a < b) or (dur and a > dur):
            sys.exit(f"--at {at}: it needs 0 <= from < to, inside the clip (0-{dur:g} s)")
        b = min(b, dur) if dur else b
    tags = [norm_tag(t) for t in args[1].split(",") if t.strip()]
    with changing() as tb:
        rows = tb["lines"]
        for t in tags:
            rows[:] = [x for x in rows if not (x["label"] == r["label"] and x["tag"] == t
                                                and abs(float(x["from_s"] or 0) - a) < 0.05 and abs(float(x["to_s"] or 0) - b) < 0.05)]
            rows.append({"label": r["label"], "tag": t, "from_s": a, "to_s": b, "note": note})
    print(f"tagged {r['label']} {a:g}-{b:g} s: {', '.join(tags)}" + (f' ("{note}")' if note else ""))


def cmd_untag(args):
    if len(args) != 2:
        usage()
    label, t = args[0], norm_tag(args[1])
    with changing() as tb:
        n = len(tb["lines"])
        tb["lines"][:] = [x for x in tb["lines"] if not (x["label"] == label and x["tag"] == t)]
        n -= len(tb["lines"])
    print(f"removed {n} tag line(s) {t} from {label}")


def cmd_remove(args):
    if flag(args, "--examples"):
        args += [r["label"] for r in store.read_csv(EXAMPLES / "clips.csv")]
    if not args:
        usage()
    gone = set(args)
    with changing() as tb:
        had = {r["label"] for r in tb["Clip"]}
        tb["Clip"][:] = [r for r in tb["Clip"] if r["label"] not in gone]
        n = len(tb["lines"])
        tb["lines"][:] = [x for x in tb["lines"] if x["label"] not in gone]
        n -= len(tb["lines"])
    print(f"removed {len(had & gone)} clip(s) and {n} tag line(s) from the index"
          + (f"; not in it: {', '.join(sorted(gone - had))}" if gone - had else ""))


# ---------- init: the examples ----------
def cmd_init(args):
    force = flag(args, "--force")
    if args:
        usage()
    try:
        cl = store.read_csv(EXAMPLES / "clips.csv")
        lines = store.read_csv(EXAMPLES / "clip_tags.csv")
    except OSError as e:
        sys.exit(f"cannot read the examples in {EXAMPLES}/: {e}")
    with changing() as tb:
        if tb["Clip"] and not force:
            sys.exit(f"{store.shown(FOOTAGE.path)} already holds {len(tb['Clip'])} clips: nothing changed "
                     "(--force replaces it with the examples; the old store stays in the backup)")
        tb["Clip"][:] = [{k: r.get(k) for k in CLIP_COLS if k != "tags"} for r in cl]
        tb["lines"][:] = [{k: r.get(k) for k in TAG_COLS} for r in lines]
    print(f"{store.shown(FOOTAGE.path)}: {len(cl)} example clips, {len(lines)} tag lines (from {EXAMPLES}/). "
          "Once you have tried them: python3 tools/index.py remove --examples")


# ---------- rows: what readers use instead of a file ----------
def cmd_rows(args):
    place = take(args, "--place", "")
    labels = [x for x in (take(args, "--label") or "").split(",") if x]
    tags = [x.strip() for x in (take(args, "--tag") or "").split(",") if x.strip()]
    if len(args) != 1 or args[0] not in ("clips", "tags"):
        usage()
    if not FOOTAGE.path.is_file():
        sys.exit(missing())
    if args[0] == "clips":
        rows = [dict(r, tags=",".join(r["tags"])) for r in clip_rows(place, labels, tags)]
        cols = CLIP_COLS
    else:
        keep = {r["label"] for r in clip_rows(place)} if place else None
        rows = [x for x in tag_rows(labels, tags) if keep is None or x["label"] in keep]
        cols = TAG_COLS
    sys.stdout.write(store.tsv(cols, [{k: num_text(v) for k, v in r.items()} for r in rows]))


# ---------- fresh, list ----------
def cmd_fresh(args):
    import catalogue as cat
    place = take(args, "--place", "")
    show_all = flag(args, "--all")
    if len(args) != 1:
        usage()
    res = cat.fresh_clips(args[0], place)
    if not res["clips"]:
        print(f"no clip is tagged {args[0]}" + (f" in {place}" if place else "")
              + (f" (looked for: {', '.join(res['tags'])})" if res["tags"] else "")
              + ". Tag what you see: python3 tools/index.py frames <label>, then index.py tag")
        return
    shown = res["clips"] if show_all else res["clips"][:15]
    unused = sum(1 for c in res["clips"] if not c["used"])
    print(f"{len(res['clips'])} clip(s) tagged {' / '.join(res['tags'])}" + (f" in {place}" if place else "")
          + f", {unused} never used; unused first:")
    for c in shown:
        segs = "; ".join(f"{s['tag']} {s['from_s']:g}-{s['to_s']:g} s" + (f" ({s['note']})" if s["note"] else "") for s in c["segments"])
        use = ("unused" if not c["used"] else
               "used " + ", ".join(f"{u['short']} @{u['in']:g}-{u['in'] + u['dur']:g} s" for u in c["used"]))
        print(f"  {c['label']:<14} {c['place'] or '-':<12} {c['dur'] or 0:>6g} s  {use}\n      {segs}")
    if len(shown) < len(res["clips"]):
        print(f"  ... {len(res['clips']) - len(shown)} more: --all")
    print("Before you use one: python3 tools/index.py frames <label> --at <the seconds>; used seconds are checked again by "
          "catalogue.py check --spec.")


def cmd_list(args):
    place = take(args, "--place", "")
    untagged = flag(args, "--untagged")
    if not FOOTAGE.path.is_file():
        sys.exit(missing())
    n = 0
    for r in clip_rows(place):
        if untagged and r["tags"]:
            continue
        n += 1
        print(f"{r['label']:<14} {r.get('place') or '-':<12} {r.get('date') or '':<10} {num_text(r.get('duration_s')):>7} s  "
              f"{r.get('width') or '?'}x{r.get('height') or '?'}{' rot ' + str(r['rotation']) if r.get('rotation') else ''}"
              f"  {','.join(r['tags'])}")
    print(f"{n} clip(s)" + (" not tagged yet" if untagged else ""))


COMMANDS = {"init": cmd_init, "scan": cmd_scan, "rows": cmd_rows, "remove": cmd_remove, "frames": cmd_frames, "tag": cmd_tag, "untag": cmd_untag, "fresh": cmd_fresh, "list": cmd_list}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        usage(0 if len(sys.argv) < 2 else 1)
    COMMANDS[sys.argv[1]](sys.argv[2:])
