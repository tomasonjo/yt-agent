"""run.py: the journal the scheduled runs (and your own sessions) use to talk to each other.

Every run starts with no memory, so what one run found goes here for the next one. The journal is for the next
few days; a lesson that will still be true next month goes in lessons/ (python3 tools/memory.py remember).

  python3 tools/run.py start <run>                      FIRST command of a run: prints what the other runs left
                                                        (last 2 days), then the requests still open for this run
                                                        (any age), warns if a run is still going, logs the start
  python3 tools/run.py note <run> "<text>" [--to <run>] [--about <thing>,...] [--fix] [--ask]
                                                        one thing the next runs should know: a problem, a
                                                        workaround, a choice and its reason. Prints the line's id.
                                                        --to names the run it is for.
                                                        --about says what it is about, so nothing has to guess from
                                                        its words: a Short (2026-01-06), a lesson (K012), a clip
                                                        label, or a topic of data/topics.tsv (a name, an alias or a
                                                        plural; an unknown word is refused, with the nearest topics).
                                                        --fix: it records a fix ("<what was wrong> → <what fixed
                                                        it>") and needs a topic in --about: two fixes on one topic
                                                        are what "second time, make it permanent" counts
                                                        (python3 tools/memory.py gaps).
                                                        --ask (with --to): a request. It stays open, whatever its
                                                        age, until the run it is for answers it. A note --to manual
                                                        is always a request: the owners must act
  python3 tools/run.py answer <run> <N0012>[,<N0034>] "<what was done or decided>"
                                                        closes a request (note, start and open print its id)
  python3 tools/run.py open [<run>]                     the requests nobody has answered yet (for one run, or all)
  python3 tools/run.py done <run> ok|problem|skipped "<one-line summary>"
                                                        LAST command of a run
  python3 tools/run.py show [days=2] [--run <run>]      read the journal
  python3 tools/run.py tools                            every script in tools/ with what it does: look here before
                                                        writing a new one; a new script shows up by its docstring

Runs (the names in the journal): insights, draft, review, optimize, and manual (a session with you, the owner).
The journal is data/runs/journal.jsonl, one JSON object per line; this script is the only writer. A line's id is "N"
and its line number (N0012), the same id the graph gives it (tools/catalogue.py: Note).

History: when this folder is a git repository, `start` commits what changed since the last run ("before <run>: ...":
a session with you, or a run that never logged done) and `done` commits what the run changed ("<run> <status>:
<summary>"), so `git log --stat` is the history of every run and `git show <commit>` is what one run did. It commits
as yt-agent, never pushes, and never stops a run: every failure is swallowed. Switch it off with "history": false in
config.json.

Forbidden edits: a scheduled run may not edit config.json, CLAUDE.md's "The owners' rules" and "Constraints", or
scheduled-tasks/*.md. `start` of a scheduled run keeps a fingerprint of each in its journal line; `done` compares
them and, if one changed, prints a PROBLEM line and leaves a request for the owners.
"""
import ast
import difflib
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
RUNS = ["insights", "draft", "review", "optimize", "manual"]
JOURNAL = Path(os.environ.get("RUN_JOURNAL", "data/runs/journal.jsonl"))
# what --about takes as it is: a Short's date, a lesson, a clip label (the examples' C0004, index.py's MMDD-HHMMSS)
ID = re.compile(r"\d{4}-\d\d-\d\d(-\d+)?|K\d{3,}|C\d{4}|\d{4}-\d{6}(-\d+)?")
GUARDED = ("The owners' rules", "Constraints")   # the sections of CLAUDE.md a scheduled run may not edit


def config():
    for name in ("config.json", "config.example.json"):
        if Path(name).is_file():
            try:
                return json.loads(Path(name).read_text(encoding="utf-8"))
            except ValueError:
                return {}
    return {}


tz = config().get("timezone")
if tz and hasattr(time, "tzset"):
    os.environ["TZ"] = tz
    time.tzset()


def usage(code=1):
    print(__doc__.strip())
    sys.exit(code)


def run_ok(r):
    if r not in RUNS:
        sys.exit(f"run must be one of: {' '.join(RUNS)}")
    return r


def entries():
    """Every line of the journal, each with its id: N and its line number, 4 digits."""
    if not JOURNAL.is_file():
        return []
    out = []
    for n, line in enumerate(JOURNAL.read_text(encoding="utf-8").split("\n"), 1):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("run") and e.get("kind"):
            e["id"] = f"N{n:04d}"
            e.setdefault("t", 0)
            e.setdefault("at", "")
            out.append(e)
    return out


def add(**e):
    """Append one line; return its id. The lock keeps two runs from taking the same line number."""
    e.update(t=int(time.time()), at=time.strftime("%Y-%m-%d %H:%M"))
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    with JOURNAL.open("a+", encoding="utf-8", newline="\n") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        old = f.read()
        n = old.count("\n")
        if old and not old.endswith("\n"):   # a hand edit left the last line open
            f.write("\n")
            n += 1
        f.write(json.dumps(e, ensure_ascii=False, sort_keys=True) + "\n")
    return f"N{n + 1:04d}"


# ---------- requests ----------
def is_ask(e):
    """A request: a note --to a run written with --ask, or any note --to manual. Open until an answer names its id."""
    return e.get("kind") == "note" and bool(e.get("to")) and (bool(e.get("ask")) or e.get("to") == "manual")


def open_asks(es, to=None):
    answered = {i for a in es if a.get("kind") == "answer" for i in a.get("re") or []}
    return [e for e in es if is_ask(e) and e["id"] not in answered and (not to or e["to"] == to)]


def cut(s, n):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def ask_line(e, n=400):
    days = int((time.time() - e["t"]) / 86400)
    return f"  {e['id']} {e['at']} {e['run']:<8} -> {e['to']}" + (f" ({days} days open)" if days >= 2 else "") + f": {cut(e.get('text'), n)}"


def about(value):
    """--about a,b,c -> the list as stored: ids as they are, every other word as its topic's own name."""
    out, cat = [], None
    for w in (x.strip() for x in (value or "").split(",")):
        if not w:
            continue
        u = w.upper() if re.fullmatch(r"[kc]\d+", w) else w   # k012 -> K012
        if ID.fullmatch(u):
            w = u
        else:
            if cat is None:
                sys.path.insert(0, str(ROOT / "tools"))
                import catalogue as cat   # the topics' one reader (data/topics.tsv)
            topics = cat.load_topics()
            t = cat.resolve_topic(w, topics)
            if not t:
                idx = cat.topic_words(topics)
                k = w.lower()
                near = difflib.get_close_matches(k, list(idx), n=6, cutoff=0.6) + [x for x in idx if k in x or x in k]
                near = list(dict.fromkeys(idx[x] + ("" if idx[x] == x else f" ({x})") for x in near))[:8]
                sys.exit(f"--about: '{w}' is no Short date (2026-01-06), lesson (K012), clip label or topic of data/topics.tsv.\n"
                         + (f"  Nearest topics: {', '.join(near)}\n" if near else "")
                         + "  All topics: python3 tools/memory.py topics   (a new one: python3 tools/memory.py topics add <name> --parent <topic>)")
            w = t
        if w not in out:
            out.append(w)
    return out


# ---------- history and the forbidden edits ----------
def git(*args):
    """One git command as yt-agent; '' on any failure or after 90 s: the history never stops a run."""
    try:
        p = subprocess.run(["git", "-c", "user.name=yt-agent", "-c", "user.email=yt-agent@localhost", "-c", "commit.gpgsign=false", *args],
                           capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
        return p.stdout if p.returncode == 0 else ""
    except Exception:
        return ""


def snapshot(message):
    """Commit whatever changed in the folder (what .gitignore leaves in). Returns the commit's short hash, or ''."""
    try:
        if not Path(".git").exists() or config().get("history", True) is False:
            return ""
        git("add", "-A")
        changed = [x for x in git("diff", "--cached", "--name-only").split("\n") if x]
        if not changed:
            return ""
        before = git("rev-parse", "HEAD").strip()
        git("commit", "-q", "-m", message)
        head = git("rev-parse", "HEAD").strip()
        if not head or head == before:
            return ""
        print(f"saved to the history: {len(changed)} file{'' if len(changed) == 1 else 's'} (git show --stat HEAD)")
        return git("rev-parse", "--short", "HEAD").strip()
    except Exception:
        return ""


def fingerprints():
    """What a scheduled run may not edit -> a hash of each ('' for a file that is not there)."""
    def md5(b):
        return hashlib.md5(b).hexdigest() if b else ""

    def read(p):
        try:
            return Path(p).read_bytes()
        except OSError:
            return b""

    out = {"config.json": md5(read("config.json"))}
    text = read("CLAUDE.md").decode("utf-8", "replace")
    for name in GUARDED:
        m = re.search(rf"^## {re.escape(name)}[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        out[f'CLAUDE.md "{name}"'] = md5(m.group(1).encode("utf-8") if m else b"")
    for f in sorted(Path("scheduled-tasks").glob("*.md")):
        out[str(f)] = md5(read(f))
    return out


def forbidden_edits(run):
    """The guarded things that changed since this run's start (by its fingerprints); [] for a session with the owners."""
    if run == "manual":
        return []
    start = None
    for e in entries():
        if e["run"] == run and e["kind"] == "start":
            start = e
        elif e["run"] == run and e["kind"] == "done":
            start = None
    if not start or not isinstance(start.get("guard"), dict):
        return []
    now = fingerprints()
    return [k for k in sorted(set(start["guard"]) | set(now)) if start["guard"].get(k, "") != now.get(k, "")]


# ---------- reading ----------
def show(days=2, only=None):
    since = time.time() - float(days) * 86400
    es = entries()
    still = {e["id"] for e in open_asks(es)}
    rows = [e for e in es if e["t"] >= since and (not only or e["run"] == only)]
    if not rows:
        print(f"(the journal has nothing from the last {days} days)")
    day = ""
    for e in rows:
        d, _, hm = e["at"].partition(" ")
        if d != day:
            print(f"\n== {d}")
            day = d
        if e["kind"] == "start":
            what = "started"
        elif e["kind"] == "done":
            what = f"DONE ({e.get('status')}): {e.get('text', '')}"
        elif e["kind"] == "answer":
            what = f"answer to {', '.join(e.get('re') or [])}: {e.get('text', '')}"
        else:
            what = (("fix" if e.get("fix") else "note") + (f" for {e['to']}" if e.get("to") else "")
                    + (f" [{e['id']}, {'open' if e['id'] in still else 'answered'}]" if is_ask(e) else "")
                    + (f" ({', '.join(e['about'])})" if e.get("about") else "") + f": {e.get('text', '')}")
        print(f"{hm}  {e['run']:<8} {what}")


def take(args, flag):
    """Remove --flag <value> from args; return the value (or None)."""
    if flag in args:
        i = args.index(flag)
        if i + 1 >= len(args):
            usage()
        value = args[i + 1]
        del args[i:i + 2]
        return value
    return None


def flag(args, name):
    """Remove --flag from args; return whether it was there."""
    if name in args:
        args.remove(name)
        return True
    return False


def norm_id(x):
    m = re.fullmatch(r"[Nn]?(\d+)", x.strip())
    return f"N{int(m.group(1)):04d}" if m else x.strip().upper()


def main(args):
    args = list(args)
    if not args:
        usage()
    cmd, args = args[0], args[1:]
    if cmd == "start" and len(args) == 1:
        run = run_ok(args[0])
        es = entries()
        going = {}
        for e in es:
            if e["kind"] == "start":
                going[e["run"]] = e
            elif e["kind"] == "done":
                going.pop(e["run"], None)
        show(2)
        blocks = [[], [], []]                       # warnings and notes; this run's requests; the owners' requests
        for r in RUNS:
            if r in (run, "manual") or r not in going:
                continue
            age = int((time.time() - going[r]["t"]) / 60)
            if age < 120:
                blocks[0].append(f"WARNING: the {r} run started {age} min ago and has not finished. It may still be working: do not touch its files.")
            else:
                blocks[0].append(f"NOTE: the {r} run of {going[r]['at']} never reported done (it stopped or failed). Check what it left.")
        mine = [e for e in es if e.get("to") == run and e["kind"] == "note" and e["t"] >= time.time() - 2 * 86400]
        if mine:
            blocks[0].append(f"Notes addressed to this run in the last 2 days: {len(mine)} (above). Act on them.")
        asks = open_asks(es, run)
        if asks:
            blocks[1].append(f"OPEN REQUESTS for this run: {len(asks)}. They stay here, whatever their age, until you answer them.")
            blocks[1] += [ask_line(e) for e in asks]
            blocks[1].append(f'  Done or decided: python3 tools/run.py answer {run} <id> "<what you did>". Not for tonight: leave it open.')
        own = [] if run == "manual" else open_asks(es, "manual")
        if own:
            blocks[2].append(f"Already waiting for the owners: {len(own)}. Do not raise these again; write a new note only if something changed.")
            blocks[2] += [ask_line(e, 150) for e in own]
        for block in blocks:
            if block:
                print("\n" + "\n".join(block))
        print()
        snapshot(f"before {run}: what changed since the last run (a session with the owners, or a run that never logged done)")
        add(run=run, kind="start", **({} if run == "manual" else {"guard": fingerprints()}))
        print(f"started: {run}. Scripts you can use: python3 tools/run.py tools")
    elif cmd == "note":
        to, said = take(args, "--to"), take(args, "--about")
        fix, ask = flag(args, "--fix"), flag(args, "--ask")
        if len(args) != 2 or not args[1].strip():
            usage()
        run = run_ok(args[0])
        if to:
            run_ok(to)
        if ask and not to:
            sys.exit("--ask needs --to <run>: a request is for someone")
        things = about(said)
        if fix and not [x for x in things if not ID.fullmatch(x)]:
            sys.exit("--fix needs a topic in --about: what was the fix about (framing, text, music...)? python3 tools/memory.py topics")
        nid = add(run=run, kind="note", text=args[1], **({"to": to} if to else {}), **({"about": things} if things else {}),
                  **({"fix": True} if fix else {}), **({"ask": True} if ask else {}))
        print(f"noted as {nid}" + (f" (about: {', '.join(things)})" if things else "")
              + (f'. A request: it stays open until answered (python3 tools/run.py answer {to} {nid} "...")'
                 if to and (ask or to == "manual") else ""))
    elif cmd == "answer":
        if len(args) != 3 or not args[2].strip():
            usage()
        run = run_ok(args[0])
        ids = list(dict.fromkeys(norm_id(x) for x in args[1].split(",") if x.strip()))
        es = entries()
        by, still = {e["id"]: e for e in es}, {e["id"] for e in open_asks(es)}
        if not ids:
            usage()
        for i in ids:
            if i not in by:
                sys.exit(f"{i}: no such line in the journal (python3 tools/run.py open)")
            if not is_ask(by[i]):
                sys.exit(f"{i} is not a request (a note --to manual, or one written with --ask): nothing to answer")
            if i not in still:
                sys.exit(f"{i} is already answered")
        for i in ids:
            if by[i]["to"] != run:
                print(f"note: {i} was for {by[i]['to']}; answered by {run}")
        add(run=run, kind="answer", re=ids, text=args[2])
        print(f"answered: {' '.join(ids)}")
    elif cmd == "open" and len(args) <= 1:
        to = run_ok(args[0]) if args else None
        asks = open_asks(entries(), to)
        print(f"Open requests{f' for {to}' if to else ''}: {len(asks)}" if asks else f"(no open requests{f' for {to}' if to else ''})")
        for r in RUNS:
            here = [e for e in asks if e["to"] == r]
            if here:
                print(f"\n== for {r}")
                for e in here:
                    print(ask_line(e))
        if asks:
            print('\nClose one: python3 tools/run.py answer <run> <id> "<what was done or decided>"')
    elif cmd == "done":
        if len(args) != 3 or args[1] not in ("ok", "problem", "skipped") or not args[2]:
            usage()
        run = run_ok(args[0])
        try:
            bad = forbidden_edits(run)   # before the done line closes this run's start
        except Exception:
            bad = []
        add(run=run, kind="done", status=args[1], text=args[2])
        print("done logged")
        h = snapshot(f"{run} {args[1]}: {cut(args[2], 200)}")
        if bad:
            what = ", ".join(bad)
            print(f"PROBLEM: while this run was open, {what} changed. A scheduled run may not edit that: it is for a session with the owners.")
            tracked = [x for x in bad if x != "config.json"]
            nid = add(run=run, kind="note", to="manual", text=(
                f"while the {run} run was open, {what} changed (by it, or by a session with you at the same time). "
                "A scheduled run may not edit that."
                + (f" See it: git show {h}. Undo it: git checkout {h}~ -- <file>." if h and tracked else "")
                + (" config.json is not in git: look at it by hand." if "config.json" in bad else "")))
            print(f"A request for the owners was left: {nid}")
    elif cmd == "show":
        only = take(args, "--run")
        show(args[0] if args else 2, only)
    elif cmd == "tools":
        for f in sorted(Path("tools").glob("*.py")):
            try:
                doc = ast.get_docstring(ast.parse(f.read_text(encoding="utf-8"))) or ""
            except SyntaxError:
                doc = ""
            first = doc.strip().splitlines()[0] if doc.strip() else "(no docstring: add one)"
            if ":" in first.split(" ")[0]:
                first = first.split(":", 1)[1].strip()
            print(f"{str(f):<24} {first}")
        print("\nFull usage: run a script with no arguments. A new script needs a docstring like these.")
    else:
        usage()


if __name__ == "__main__":
    main(sys.argv[1:])
