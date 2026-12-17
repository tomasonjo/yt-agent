"""short.py: the Short folder state machine, its audit and its guarded publish.

The agent makes the judgment calls and writes plan.json, spec.json and meta.json in shorts/<date>/; your renderer
(config.render_cmd) writes short.mp4 and thumb.jpg there. This script moves the folder from state to state.

  python3 tools/short.py new [<date>]                make shorts/<date>/ with empty plan, spec and meta
                                                     (default: the next free date)
  python3 tools/short.py queue                       every Short folder not scheduled yet (or changed since): its state,
                                                     who acts next
  python3 tools/short.py draft <date> "<notes>" [--unfinished]
                                                     the draft run hands a Short to the next night's review. The audit
                                                     must pass (or say --unfinished). Notes: what you are least sure of
  python3 tools/short.py approve <date> "<notes>"    the review found it good: the audit must pass; stores a signature
                                                     (md5 of spec.json + plan.json + meta.json). It refuses a draft
                                                     handed over under 6 hours ago (fresh eyes: not the session that
                                                     made it), unless the Short is for today
  python3 tools/short.py hold <date> "<notes>"       the review could not make it good: nothing is published
  python3 tools/short.py render <date>|<folder>      run your renderer (config.render_cmd) on a Short's folder, or on a
                                                     test folder with only a spec.json (a hook candidate in
                                                     .cache/test/<date>-hookA/); it writes short.mp4 and thumb.jpg
  python3 tools/short.py audit <date>                every check a script can make: FAIL and warn lines, then
                                                     "audit OK" or "audit FAILED"
  python3 tools/short.py publish <date> [--dry-run]  only an approved Short whose files have not changed since: runs
                                                     config.uploader with the folder and the publish time, or (no
                                                     uploader, or publish_mode "handoff") copies it to handoff/<date>/
  python3 tools/short.py publish <date> --replace [--dry-run]
                                                     a scheduled Short you changed (the owners asked for it), approved
                                                     again: the new version goes into the same slot. Runs the uploader
                                                     with --replace <old video id> after folder and time (it uploads
                                                     the new one private and scheduled, then takes the old one off the
                                                     schedule and keeps it private), or replaces the files in
                                                     handoff/<date>/. Each replace is written to
                                                     data/runs/changes.jsonl.
                                                     For a session with the owners, which adds --owners; the night
                                                     runs never replace. While the day run is open (run.py start
                                                     optimize, no done yet) a replace without --owners is refused,
                                                     unless config.json has "day_run_replace": true; then it gets one
                                                     a day, and a second that day is refused

States: in progress (plan/spec, no draft.json) -> draft (draft.json) -> approved (review.json approved, signature
matches) | changed after approval (signature differs) | held (review.json hold) -> scheduled (upload.json).
A scheduled Short whose files change: changed after publish -> approve again -> approved change -> publish --replace
-> scheduled.
"""
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)


def rjson(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"bad JSON in {p}: {e}")


def wjson(p, d):
    tmp = Path(f"{p}.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(p)


C = next((rjson(n) for n in ("config.json", "config.example.json") if Path(n).is_file()), {})
if C.get("timezone") and hasattr(time, "tzset"):
    os.environ["TZ"] = C["timezone"]
    time.tzset()


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def ddir(date):
    if not re.match(r"^\d{4}-\d\d-\d\d(-\d+)?$", date or ""):
        sys.exit("the date must be YYYY-MM-DD (or YYYY-MM-DD-2 for a second Short that day)")
    return Path("shorts") / date


# ---------- limits the script holds ----------
# Fresh eyes, by the clock. A review needs eyes that did not make the Short; before, that was only a sentence in the
# scheduled prompt ("never approve the Short you drafted"). A draft handed over under FRESH_HOURS ago was made by this
# same session. The one exception is the emergency: the Short is for today, so waiting a night would lose the day.
# (SHORT_TEST_NO_CLOCK=1 skips the clock, for tests of this script only.)
FRESH_HOURS = 6


def handed_over_hours(d):
    """How long ago draft.json was written: its own "at" (a clone or a copy resets the file's time), else the file's."""
    try:
        t = datetime.fromisoformat(rjson(d / "draft.json")["at"]).timestamp()
    except (KeyError, TypeError, ValueError):
        t = (d / "draft.json").stat().st_mtime
    return (time.time() - t) / 3600


# The day run changes at most one scheduled Short a day, and only when the owners let it replace at all
# (config.json -> "day_run_replace": true; a scheduled run may not edit config.json). Before, that was a sentence in
# its prompt. Every successful --replace is written to data/runs/changes.jsonl with whether the day run was open then
# (run.py start optimize with no done, within 90 minutes). While it is open, a replace it may not make is refused. A
# session with the owners at the same time passes --owners, which no scheduled run may use.
CHANGES = Path(os.environ.get("RUN_CHANGES", "data/runs/changes.jsonl"))


def jsonl(p):
    out = []
    try:
        for line in Path(p).read_text(encoding="utf-8").split("\n"):
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
    except OSError:
        pass
    return [e for e in out if isinstance(e, dict)]


def day_run_open():
    start = done = 0
    for e in jsonl(os.environ.get("RUN_JOURNAL", "data/runs/journal.jsonl")):
        if e.get("run") == "optimize" and e.get("kind") == "start":
            start = e.get("t") or 0
        elif e.get("run") == "optimize" and e.get("kind") == "done":
            done = e.get("t") or 0
    return start > done and time.time() - start < 90 * 60


def day_run_limit():
    """Why the day run may not replace now ('' when it may, or when it is not open)."""
    if not day_run_open():
        return ""
    how = 'note what you would change with python3 tools/memory.py note optimize "..." --to manual. (A session with the owners: add --owners.)'
    if not C.get("day_run_replace"):
        return f'the day run is open, and it may not replace a scheduled Short (config.json has no "day_run_replace": true):\n{how}'
    today = datetime.now().date().isoformat()
    made = [e for e in jsonl(CHANGES) if e.get("day") == today and e.get("during") == "optimize"]
    if made:
        return (f"the day run is open and today's one change is already made ({made[0].get('what')}, {made[0].get('at')}). "
                f"At most one change a day:\n{how}")
    return ""


def change_done(what, owners):
    """Written once the change is out; never stops a publish that already happened."""
    try:
        CHANGES.parent.mkdir(parents=True, exist_ok=True)
        with CHANGES.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"t": int(time.time()), "at": time.strftime("%Y-%m-%d %H:%M"), "day": datetime.now().date().isoformat(),
                                "what": what, "during": "optimize" if not owners and day_run_open() else ""},
                               ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as e:
        print(f"warn:  could not write {CHANGES}: {e}")


def sig(d):
    h = hashlib.md5()
    for n in ("spec.json", "plan.json", "meta.json"):
        if (d / n).is_file():
            h.update((d / n).read_bytes())
    return h.hexdigest()


def usage(code=1):
    print(__doc__.strip())
    sys.exit(code)


# ---------- states ----------
def state(d):
    if (d / "upload.json").is_file():
        up = rjson(d / "upload.json")
        r = rjson(d / "review.json") if (d / "review.json").is_file() else {}
        published = up.get("signature") or (r.get("signature") if r.get("at", "") <= up.get("at", "") else None)
        if not published or published == sig(d):
            return "scheduled"
        return "approved change" if r.get("verdict") == "approved" and r.get("signature") == sig(d) else "changed after publish"
    if (d / "review.json").is_file():
        r = rjson(d / "review.json")
        if r.get("verdict") == "hold":
            return "held"
        return "approved" if r.get("signature") == sig(d) else "changed after approval"
    if (d / "draft.json").is_file():
        return "unfinished draft" if rjson(d / "draft.json").get("unfinished") else "draft"
    if (d / "plan.json").is_file() or (d / "spec.json").is_file():
        return "in progress"
    return "empty"


NEXT = {
    "in progress": "draft run: finish it",
    "draft": "review run: check it with fresh eyes",
    "unfinished draft": "draft run: finish what the notes name",
    "approved": "review run: publish",
    "changed after approval": "review run: check it again",
    "held": "draft run: fix what the review notes name",
    "changed after publish": "a session with the owners: check it, approve it again, then publish --replace",
    "approved change": "a session with the owners: publish --replace --owners (the night runs leave it)",
}


def folders():
    return sorted(p.name for p in Path("shorts").glob("2*") if p.is_dir() and re.match(r"^\d{4}-\d\d-\d\d(-\d+)?$", p.name))


def next_free():
    taken = {f[:10] for f in folders()}
    day = datetime.now().date() + timedelta(days=1)
    while day.isoformat() in taken:
        day += timedelta(days=1)
    return day.isoformat()


# ---------- the audit ----------
# Each check is one entry: a name, FAIL or warn, and a function that gets the Short (s) and returns a list of
# problems. To add a check, add one line (a new check starts as a warn; make it a FAIL for an owners' rule, or once
# it was right 3 times), e.g.:
#   ("hashtags", "warn", lambda s: [] if len(re.findall(r"#\w+", s["meta"].get("description", ""))) == 5 else ["use 5 hashtags"]),
def total_s(s):
    return sum(float(x.get("dur", 0)) / float(x.get("speed") or 1) for x in s["spec"].get("shots", []))


def all_words(s):
    return "\n".join([t.get("text", "") for t in s["spec"].get("texts", [])] + [s["meta"].get("title", ""), s["meta"].get("description", "")])


def emoji_count(t):
    t = re.sub("[\U0001F1E6-\U0001F1FF]{2}", "\U0001F3F3", t or "")   # a flag is two letters, one emoji
    return len(re.findall("[\U0001F000-\U0001FAFF☀-➿]", t))


def check_title(s):
    t = s["meta"].get("title", "")
    if not t:
        return ["meta.json has no title"]
    return [f"title is {len(t)} characters (60 at most): shorten the hook, keep the animal and the place"] if len(t) > 60 else []


def check_texts(s):
    total, out = total_s(s), []
    for t in s["spec"].get("texts", []):
        a, b = t.get("from", -1), t.get("to", -1)
        if not (0 <= a < b <= total + 0.05):
            out.append(f'text "{t.get("text", "")}" runs {a}-{b} s: it needs from < to, inside 0-{total:.1f} s')
    return out


def check_hook_line(s):
    texts = s["spec"].get("texts", [])
    if not texts:
        return ["no hook line: the first text should be on screen from 0.0 s"]
    h, out = texts[0], []
    if h.get("from", 1) > 0:
        out.append(f"the hook line starts at {h.get('from')} s, not 0.0 s")
    n = len(h.get("text", "").split())
    if n > 8:
        out.append(f"the hook line has {n} words (8 at most)")
    return out


def check_render(s):
    d = s["dir"]
    if (d / "short.mp4").is_file():
        return ["spec.json changed after the last render: render again"] if (d / "spec.json").stat().st_mtime > (d / "short.mp4").stat().st_mtime else []
    return ["no short.mp4: render it (config.render_cmd)"] if C.get("render_cmd") else []


def graph(s):
    """The graph's checks, once per audit; a warn instead when Relate is not installed (README: tools/bin/relate)."""
    if "graph" not in s:
        s["graph"] = ""
        if os.access("tools/bin/relate", os.X_OK) and Path("tools/catalogue.py").is_file():
            p = subprocess.run([sys.executable, "tools/catalogue.py", "check", "--short", s["date"]], capture_output=True, text=True)
            if p.returncode == 0:
                s["graph"] = p.stdout
            else:
                why = (p.stderr.strip().splitlines() or [""])[-1]
                s["notes"].append(f"the graph checks did not run (python3 tools/catalogue.py check --short {s['date']}"
                                  + (f": {why}" if why else "") + "): judge same shots and repeats by hand")
        else:
            s["notes"].append("the graph checks did not run: tools/bin/relate is missing (README, Setup): judge same shots and repeats by hand")
    return s["graph"]


def same_shots(s, other_first):
    """The graph's "same shot:" lines. The Short that goes live later is the repeat: it fails; the earlier one gets a warn."""
    out = []
    for x in re.findall(r"(?m)^same shot:\s*(.*)$", graph(s)):
        m = re.search(r"\b(\d{4}-\d\d-\d\d(?:-\d+)?)\b", x)
        other = m.group(1) if m else ""
        first = other < s["date"] or (Path("shorts") / other / "upload.json").is_file()
        if first == other_first:
            out.append(f"{x} (use other seconds, or a clearly different story)" if other_first else
                       f"{x} (the later Short is the repeat and changes, unless this one should)")
    return out


def check_new(s):
    r = re.findall(r"(?m)^repeat:\s*(.*)$", graph(s))
    if r and not s["plan"].get("new", "").strip():
        return [f'not new: {len(r)} other Short(s) show this animal or place, and plan.json has no "new" (what no Short before showed): ' + "; ".join(r)]
    return []


CHECKS = [
    ("title", "FAIL", check_title),
    ("emoji", "FAIL", lambda s: [f"title has {n} emoji (one at most)"] if (n := emoji_count(s["meta"].get("title"))) > 1 else []),
    ("shots", "FAIL", lambda s: [f"spec has {n} shots (2 to 6)"] if not 2 <= (n := len(s["spec"].get("shots", []))) <= 6 else []),
    ("length", "FAIL", lambda s: [f"the Short is {t:.1f} s (8 to 20 s)"] if not 8 <= (t := total_s(s)) <= 20 else []),
    ("texts", "FAIL", check_texts),
    ("hook_line", "warn", check_hook_line),
    ("forbidden", "FAIL", lambda s: [f'"{p}" is on the owners\' forbidden list (config.forbidden_phrases)'
                                     for p in C.get("forbidden_phrases", []) if p.lower() in all_words(s).lower()]),
    ("render", "FAIL", check_render),
    ("same_shot", "FAIL", lambda s: same_shots(s, other_first=True)),
    ("same_shot", "warn", lambda s: same_shots(s, other_first=False)),
    ("new", "FAIL", check_new),
]


def audit(date):
    d = ddir(date)
    s = {"date": date, "dir": d, "notes": []}
    missing = [n for n in ("plan.json", "spec.json", "meta.json") if not (d / n).is_file()]
    if missing:
        return [f"missing in {d}: {' '.join(missing)}"], []
    for n in ("plan", "spec", "meta"):
        try:
            s[n] = rjson(d / f"{n}.json")
        except ValueError as e:
            return [str(e)], []
    fail, warn = [], []
    for name, level, fn in CHECKS:
        try:
            found = fn(s)
        except Exception as e:   # a broken check is reported, never silently passed
            found = [f"the check itself failed: {e!r}"]
        (fail if level == "FAIL" else warn).extend(f"{name}: {x}" for x in found)
    return fail, warn + s["notes"]


def print_audit(fail, warn):
    for x in fail:
        print(f"FAIL:  {x}")
    for x in warn:
        print(f"warn:  {x}")
    print(f"audit FAILED: {len(fail)} thing(s) to fix" if fail else "audit OK" + (f" ({len(warn)} warning(s) to judge)" if warn else ""))


# ---------- the commands ----------
def cmd_new(args):
    date = args[0] if args else next_free()
    d = ddir(date)
    d.mkdir(parents=True, exist_ok=True)
    skel = {
        "plan.json": {"concept": "", "animal": "", "place": "", "new": "", "hook": "", "variables": {"hook_type": "", "series": "standalone"}},
        "spec.json": {"shots": [], "texts": [], "music": "", "music_start": 0},
        "meta.json": {"title": "", "description": "", "tags": []},
    }
    for n, v in skel.items():
        if not (d / n).is_file():
            wjson(d / n, v)
    print(f"made {d} (plan.json, spec.json, meta.json). The hook first: .claude/skills/make-short/SKILL.md")


def cmd_queue(args):
    n = scheduled = 0
    for date in folders():
        d = Path("shorts") / date
        st = state(d)
        if st == "scheduled":
            scheduled += 1
            continue
        if st == "empty":
            continue
        n += 1
        meta = rjson(d / "meta.json") if (d / "meta.json").is_file() else {}
        note = rjson(d / "review.json").get("notes", "") if st == "held" else rjson(d / "draft.json").get("notes", "") if (d / "draft.json").is_file() else ""
        print(f"{date:<13} {st:<23} next: {NEXT[st]}")
        if meta.get("title"):
            print(f"              title: {meta['title']}")
        if note:
            print(f"              notes: {note[:240] + '...' if len(note) > 240 else note}")
    if not n:
        print("(nothing waiting)")
    print(f"scheduled: {scheduled} · next free date: {next_free()}")


def cmd_audit(args):
    if not args:
        usage()
    fail, warn = audit(args[0])
    print_audit(fail, warn)
    sys.exit(1 if fail else 0)


def cmd_draft(args):
    unfinished = "--unfinished" in args
    args = [a for a in args if a != "--unfinished"]
    if len(args) != 2 or not args[1]:
        sys.exit('usage: draft <date> "<notes for the reviewer: what you are least sure about>" [--unfinished]')
    d = ddir(args[0])
    if (d / "upload.json").is_file():
        sys.exit(f"{args[0]} is already scheduled: a change to it is approved and published with --replace, not drafted")
    fail, warn = audit(args[0])
    print_audit(fail, warn)
    if fail and not unfinished:
        sys.exit("not handed over: fix the FAIL lines, or hand it over as it is with --unfinished and say in the notes what is left")
    (d / "review.json").unlink(missing_ok=True)   # a held Short, fixed and handed over again, waits for a fresh review
    rec = {"at": now_iso(), "notes": args[1]}
    if fail or unfinished:
        rec.update(unfinished=True, fail=fail)
    wjson(d / "draft.json", rec)
    print(f"handed over: {d}/draft.json ({'UNFINISHED' if fail or unfinished else 'waiting for the review'})")


def cmd_verdict(args, verdict):
    if len(args) != 2 or not args[1]:
        sys.exit(f'usage: {"approve" if verdict == "approved" else "hold"} <date> "<notes>"')
    d = ddir(args[0])
    if not d.is_dir():
        sys.exit(f"no folder {d}")
    if (d / "upload.json").is_file():
        st = state(d)
        if verdict == "hold":
            sys.exit(f"{args[0]} is already scheduled: a hold cannot stop it. Ask the owners; meanwhile change it and "
                     "publish --replace, or they take it off the schedule themselves")
        if st == "scheduled":
            sys.exit(f"{args[0]} is already scheduled and unchanged since: nothing to approve")
        up = rjson(d / "upload.json")
        if not up.get("signature"):   # an older upload.json: keep what was published before the new review replaces it
            r = rjson(d / "review.json") if (d / "review.json").is_file() else {}
            if r.get("signature") and r.get("at", "") <= up.get("at", ""):
                up["signature"] = r["signature"]
                wjson(d / "upload.json", up)
    if verdict == "approved" and (d / "draft.json").is_file() and not os.environ.get("SHORT_TEST_NO_CLOCK"):
        age = handed_over_hours(d)
        if age < FRESH_HOURS and args[0][:10] != datetime.now().date().isoformat():
            sys.exit(f"not approved: this draft was handed over {age:.1f} hours ago, by the session that made it. A review needs fresh eyes:\n"
                     f"it waits for the next night's review (a draft under {FRESH_HOURS} hours old is approved only when the Short is for today).")
    if verdict == "approved":
        fail, warn = audit(args[0])
        print_audit(fail, warn)
        if fail:
            sys.exit(f'not approved: fix the FAIL lines, or run: hold {args[0]} "<what is wrong and what it needs>"')
    wjson(d / "review.json", {"verdict": verdict, "notes": args[1], "at": now_iso(), "signature": sig(d)})
    if verdict == "approved":
        rep = " --replace" if (d / "upload.json").is_file() else ""
        print(f"approved: {d}/review.json. Next: python3 tools/short.py publish {args[0]}{rep} --dry-run, then without --dry-run")
    else:
        print(f"held: {d}/review.json. Nothing was published; the draft run picks it up from the queue.")


def cmd_publish(args):
    dry = "--dry-run" in args
    replace = "--replace" in args
    owners = "--owners" in args
    args = [a for a in args if a not in ("--dry-run", "--replace", "--owners")]
    if len(args) != 1:
        usage()
    date = args[0]
    d = ddir(date)
    if not d.is_dir():
        sys.exit(f"no folder {d}")
    limit = day_run_limit() if replace and not owners else ""
    if limit and not dry:
        sys.exit(f"REFUSED: {limit}")
    if limit:
        print(f"warn:  without --dry-run this is REFUSED: {limit}")
    st = state(d)
    old = rjson(d / "upload.json") if (d / "upload.json").is_file() else None
    if old and not replace:
        sys.exit(f"already scheduled: {d}/upload.json" + (". It changed since: approve it again, then publish --replace"
                                                          if st != "scheduled" else ""))
    if replace and not old:
        sys.exit(f"REFUSED: {date} is not scheduled, so there is nothing to replace: publish it without --replace")
    if replace and st != "approved change":
        sys.exit(f"REFUSED: {date} is '{st}'. " + ("Nothing changed since it was published." if st == "scheduled" else
                 f'Check the change, then: python3 tools/short.py approve {date} "<what changed and what you checked>"'))
    if not replace and st != "approved":
        sys.exit(f"REFUSED: {date} is '{st}', not approved. Only an approved Short whose spec, plan and meta are unchanged since "
                 "the approval is published" + (": check it again, then approve it again." if st == "changed after approval" else "."))
    meta = rjson(d / "meta.json")
    hh, mm = (C.get("slot_time") or "18:00").split(":")
    at = datetime.fromisoformat(f"{date[:10]}T{int(hh):02d}:{int(mm):02d}:00").astimezone()
    if old and old.get("publish_at"):
        at = datetime.fromisoformat(old["publish_at"])   # a replacement keeps the slot
    iso = at.isoformat(timespec="seconds")
    mode = "youtube" if C.get("uploader") and C.get("publish_mode", "handoff") != "handoff" else "handoff"
    problems = [] if (d / "short.mp4").is_file() else [f"no short.mp4 in {d}: render it first (config.render_cmd)"]
    if at.timestamp() < time.time() + 1800:
        msg = f"the slot {iso} is past or under 30 minutes away"
        if mode == "youtube":
            problems.append(f"{msg}: rename the folder to a later free date")
        else:
            print(f"warn:  {msg}: post it by hand as soon as you can")
    if dry:
        out = {"mode": mode, "publish_at": iso, "title": meta.get("title"), "folder": str(d)}
        out.update({"uploader": C["uploader"]} if mode == "youtube" else {"handoff": f"handoff/{date}/"})
        if old:
            out["replaces"] = old.get("video_id") or f"the files in handoff/{date}/"
        if limit:
            problems.append(limit.split(":\n")[0])
        if problems:
            out["would_refuse"] = problems
        print(json.dumps(out, ensure_ascii=False, indent=2))
        sys.exit(1 if problems else 0)
    for p in problems:
        sys.exit(f"REFUSED: {p}")
    up = {"mode": mode, "video_id": None, "publish_at": iso, "at": now_iso(), "signature": sig(d)}
    if old:
        up["replaced"] = [{k: v for k, v in old.items() if k != "replaced"}] + old.get("replaced", [])
    if mode == "youtube":
        # your uploader: <uploader> <folder> <publish_at> [--replace <old video id>]; it prints the video id, or JSON
        # with "video_id". With --replace: the new one private and scheduled, then the old one off the schedule
        extra = ["--replace", old["video_id"]] if old and old.get("video_id") else []
        p = subprocess.run(["sh", "-c", f'{C["uploader"]} "$@"', "sh", str(d), iso, *extra], capture_output=True, text=True)
        if p.returncode:
            sys.exit(f"upload failed (exit {p.returncode}); nothing was recorded:\n{p.stdout}{p.stderr}")
        try:
            j = json.loads(p.stdout)
            up["video_id"] = j.get("video_id") or j.get("id")
        except ValueError:
            m = re.search(r"([\w-]{11})\s*$", p.stdout)
            up["video_id"] = m.group(1) if m else None
        if not up["video_id"]:
            sys.exit(f"the uploader printed no video id; nothing was recorded:\n{p.stdout}")
    else:
        h = Path("handoff") / date
        h.mkdir(parents=True, exist_ok=True)
        for n in ("short.mp4", "thumb.jpg", "meta.json"):
            if (d / n).is_file():
                shutil.copy2(d / n, h / n)
        (h / "post.txt").write_text(("A NEW VERSION: it replaces the files you had here before\n\n" if old else "") +
                                    f"TITLE\n{meta.get('title', '')}\n\nDESCRIPTION\n{meta.get('description', '')}\n\n"
                                    f"TAGS\n{', '.join(meta.get('tags', []))}\n\nPOST AT\n{iso}\n", encoding="utf-8")
    wjson(d / "upload.json", up)
    if old:
        change_done(f"publish {date} --replace", owners)
    where = f"; the files to post by hand are in handoff/{date}/" if mode == "handoff" else f", video {up['video_id']}"
    print(f"{'replaced' if old else 'published'} ({mode}): {d}/upload.json, goes live {iso}{where}"
          + (f"; it replaces {old.get('video_id') or 'the earlier files'}" if old else ""))


def cmd_render(args):
    if len(args) != 1:
        usage()
    d = Path(args[0]) if "/" in args[0] else ddir(args[0])
    if not (d / "spec.json").is_file():
        sys.exit(f"no {d}/spec.json")
    cmd = C.get("render_cmd") or ""
    if not cmd:
        sys.exit("config.json has no render_cmd: this repo ships no renderer (README, \"Not included\"). Set render_cmd to a "
                 "command that takes a Short's folder and writes short.mp4 and thumb.jpg there")
    t0 = time.time()
    full = cmd.replace("{dir}", shlex.quote(str(d))) if "{dir}" in cmd else f"{cmd} {shlex.quote(str(d))}"
    p = subprocess.run(["sh", "-c", full])
    if p.returncode:
        sys.exit(f"render failed (exit {p.returncode}): {full}")
    out = d / "short.mp4"
    if not out.is_file() or out.stat().st_mtime < t0 - 1:
        sys.exit(f"the renderer exited 0 but wrote no new {out}")
    print(f"rendered {out} in {time.time() - t0:.0f} s" + ("" if (d / "thumb.jpg").is_file() else "; warn: no thumb.jpg"))


COMMANDS = {
    "new": cmd_new, "render": cmd_render, "queue": cmd_queue, "audit": cmd_audit, "draft": cmd_draft, "publish": cmd_publish,
    "approve": lambda a: cmd_verdict(a, "approved"), "hold": lambda a: cmd_verdict(a, "hold"),
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        usage()
    COMMANDS[sys.argv[1]](sys.argv[2:])
