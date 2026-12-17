"""lessons.py: what we learned, one lesson per record in lessons/*.md (format: lessons/README.md).

A run reads the lessons of its own steps with `brief` and `step`, never whole files: a few hundred lessons are more
than a run can read.

  python3 tools/lessons.py brief <run> [--new 2]   what a run reads at its start: the owners' rules and the lessons
                                                   of the last 2 days in full, every other lesson of its steps by
                                                   title, grouped by step. Runs: draft, review, optimize, insights,
                                                   short (a session making a Short with you). No run: the steps each reads
  python3 tools/lessons.py step <step>             every lesson of one step with its rule (read it before the step)
  python3 tools/lessons.py find <regex>            search titles, rules, why and about
  python3 tools/lessons.py show <K001> [K002 ...]  whole records
  python3 tools/lessons.py add <file> --title "..." --rule "..." --steps a,b --kind rule [--for shorts]
          [--why "..."] [--from "..."] [--about "..."] [--evidence "2026-01-05"] [--comment 2026-01-05/c1]
          [--replaces K004]                        a new lesson in lessons/<file>.md; prints its number. The runs
                                                   use python3 tools/memory.py remember instead: it checks the topics
                                                   and the near-duplicates first, and retires what --replaces names
  python3 tools/lessons.py retire <K001> "<why>"   a lesson that is no longer true: kept, marked retired, never shown
  python3 tools/lessons.py check                   format, known steps and kinds, numbers used twice, near-duplicates
  python3 tools/lessons.py dump                    every lesson as one JSON line (for scripts, e.g. the graph)
"""
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
DIR = Path("lessons")
STEPS = ["choose", "clips", "hook", "story", "text", "picture", "sound", "metadata", "review", "publish", "insights", "tools"]
KINDS = ["owner", "rule", "technique", "gotcha", "fact"]   # the order a brief prints them in
KEYS = {"for", "steps", "kind", "date", "about", "from", "evidence", "comment", "replaces", "retired"}
MAKE = ["choose", "clips", "hook", "story", "text", "picture", "sound", "metadata", "tools"]
RUNS = {   # run -> the steps it reads
    "draft": MAKE,
    "review": MAKE + ["review", "publish"],
    "optimize": MAKE + ["review", "publish", "insights"],
    "short": MAKE + ["review", "publish"],
    "insights": ["insights", "choose", "hook", "story", "metadata"],
}
TODAY = time.strftime("%Y-%m-%d")
HEAD = re.compile(r"^### (K\d+) · (.+?)\s*$")


# ---------- reading ----------
def files():
    return sorted(p for p in DIR.glob("*.md") if p.name != "README.md")


def split_list(v):
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def parse_file(path):
    """A file -> records: id, title, meta{}, metaline, rule, why, raw, file, line, problems[]."""
    lines = Path(path).read_text(encoding="utf-8").split("\n")
    out, cur = [], None

    def close():
        if not cur:
            return
        text = "\n".join(cur.pop("body")).strip()
        rule, why = text, ""
        m = re.search(r"(?m)^Why:\s*", text)
        if m:
            rule, why = text[:m.start()].strip(), text[m.end():].strip()
        cur.update(rule=rule, why=why, raw="\n".join(cur.pop("rawl")).rstrip())
        m = cur["meta"]
        cur.update(steps=split_list(m.get("steps")), kind=m.get("kind", ""), date=m.get("date", ""), retired="retired" in m)
        out.append(cur)

    for i, x in enumerate(lines):
        h = HEAD.match(x)
        if h:
            close()
            cur = dict(id=h.group(1), title=h.group(2), file=str(path), line=i + 1, meta={}, metaline=None,
                       body=[], rawl=[x], problems=[])
            continue
        if re.match(r"^#{1,3} ", x):
            close()
            cur = None
            continue
        if cur is None:
            continue
        cur["rawl"].append(x)
        if cur["metaline"] is None:
            if not x.strip():
                continue
            cur["metaline"] = x
            for kv in re.split(r"\s+·\s+", x):
                m = re.match(r"^(\w+):\s*(.*?)\s*$", kv)
                if m:
                    cur["meta"][m.group(1)] = m.group(2)
                else:
                    cur["problems"].append(f'the line under the heading must be "key: value · key: value", not "{kv}"')
            continue
        cur["body"].append(x)
    close()
    return out


def all_lessons(paths=None):
    return [r for p in (paths or files()) for r in parse_file(p)]


def live(rs):
    return [r for r in rs if not r["retired"]]


def oneline(t):
    return re.sub(r"\s*\n\s*", " ", t or "")


def num(r):
    return int(re.search(r"\d+", r["id"]).group())


def order(rs):
    """owner first, then rule, technique, gotcha; newest first within a kind."""
    rs = sorted(rs, key=num)
    rs = sorted(rs, key=lambda r: r["date"], reverse=True)
    return sorted(rs, key=lambda r: KINDS.index(r["kind"]) if r["kind"] in KINDS else 9)


def short(r):
    return f"{r['id']} {r['kind']:<9} {r['title']}: {oneline(r['rule'])}"


def full(r):
    m = r["meta"]
    tags = " · ".join(f"{k}: {m[k]}" for k in ("kind", "for", "steps", "date", "about", "from", "evidence", "comment", "replaces")
                      if m.get(k))
    s = f"{r['id']} · {r['title']}   [{tags}]\n  {oneline(r['rule'])}"
    return s + (f"\n  Why: {oneline(r['why'])}" if r["why"] else "")


# ---------- commands ----------
def brief(run, new_days=2):
    if not run:
        print("runs and the steps they read (python3 tools/lessons.py brief <run>):")
        for k in sorted(RUNS):
            print(f"  {k:<9} {' '.join(RUNS[k])}")
        return
    if run not in RUNS:
        sys.exit(f'unknown run "{run}": {", ".join(sorted(RUNS))}')
    steps = RUNS[run]
    rs = [r for r in live(all_lessons()) if set(r["steps"]) & set(steps)]
    cut = time.strftime("%Y-%m-%d", time.localtime(time.time() - float(new_days) * 86400))
    own = order([r for r in rs if r["kind"] == "owner"])
    new = sorted([r for r in rs if r["kind"] != "owner" and r["date"] >= cut], key=lambda r: r["date"], reverse=True)
    shown = {r["id"] for r in own + new}
    print(f"Lessons for the {run} run: {len(rs)}. The owners' rules and anything new in full; every other lesson by its title, under its step.")
    print("Before you work on a step, read its lessons in full: python3 tools/memory.py apply <step> --short <date> (no Short yet: "
          "without --short). One record: python3 tools/lessons.py show <K###>; where it came from: python3 tools/memory.py why <K###>.")
    print(f"\n== The owners' rules ({len(own)})")
    for r in own:
        print(short(r))
    print(f"\n== New since {cut} ({len(new)})")
    print("\n".join(full(r) for r in new) if new else "(nothing)")
    for s in steps:
        here = order([r for r in rs if r["id"] not in shown and s in r["steps"]])
        if not here:
            continue
        print(f"\n== {s} ({len(here)}: python3 tools/lessons.py step {s})")
        for r in here:
            shown.add(r["id"])
            print(f"{r['id']} {r['kind']:<9} {r['title']}")


def step(s):
    if s not in STEPS:
        sys.exit(f'unknown step "{s}" (steps: {" ".join(STEPS)})')
    rs = order([r for r in live(all_lessons()) if s in r["steps"]])
    print(f'Lessons for the step "{s}": {len(rs)}. The why: python3 tools/lessons.py show <K###>')
    for r in rs:
        print(short(r))


def find(pattern):
    rx = re.compile(pattern, re.I)
    rs = [r for r in all_lessons() if rx.search(" ".join([r["title"], r["rule"], r["why"], r["meta"].get("about", "")]))]
    for r in order(rs):
        print(f"{r['id']} {r['kind']:<9} {r['title']}{'  (retired)' if r['retired'] else ''}\n      {oneline(r['rule'])[:200]}")
    if not rs:
        print(f"(nothing matches /{pattern}/)")


def show(ids):
    by = {r["id"]: r for r in all_lessons()}
    for i in ids:
        r = by.get(i.upper())
        print(f"{r['raw']}\n({r['file']}:{r['line']})\n" if r else f"{i}: no such lesson")


def dump():
    for r in all_lessons():
        o = dict(id=r["id"], title=r["title"], kind=r["kind"], date=r["date"], steps=r["steps"], rule=oneline(r["rule"]),
                 why=oneline(r["why"]), file=r["file"], retired=r["retired"])
        o.update({k: r["meta"][k] for k in ("for", "about", "from", "evidence", "comment", "replaces") if k in r["meta"]})
        print(json.dumps(o, ensure_ascii=False, sort_keys=True))


STOP = set("the and for with not are its from our this that when what how than then one".split())


def words(t):
    return {w for w in re.findall(r"[\w']+", (t or "").lower()) if len(w) > 2 and w not in STOP}


def alike(a, b):
    return len(a & b) / len(a | b) if a | b else 0


def problems(r, seen=None):
    p, m = list(r["problems"]), r["meta"]
    if seen is not None:
        if r["id"] in seen:
            p.append(f"the number {r['id']} is used twice")
        seen.add(r["id"])
    p += [f"missing field {k}" for k in ("steps", "kind", "date") if not m.get(k)]
    p += [f'unknown field "{k}"' for k in sorted(m) if k not in KEYS]
    p += [f'unknown step "{s}" (steps: {" ".join(STEPS)})' for s in r["steps"] if s not in STEPS]
    if r["kind"] and r["kind"] not in KINDS:
        p.append(f'unknown kind "{r["kind"]}" (kinds: {" ".join(KINDS)})')
    if r["date"] and not re.match(r"^\d{4}-\d\d-\d\d$", r["date"]):
        p.append("date must be YYYY-MM-DD")
    if not r["rule"]:
        p.append("no rule (the paragraph under the meta line)")
    if len(r["title"]) > 90:
        p.append("the title is long (over 90 characters)")
    return p


def check():
    rs, seen, bad, dup = all_lessons(), set(), 0, 0
    for r in rs:
        p = problems(r, seen)
        if p:
            bad += 1
            print(f"{r['file']}:{r['line']} {r['id']} {r['title']}")
            for x in p:
                print(f"   - {x}")
    w = [(r, words(r["title"]), words(r["rule"])) for r in live(rs)]
    for i in range(len(w)):
        for j in range(i + 1, len(w)):
            t, u = alike(w[i][1], w[j][1]), alike(w[i][2], w[j][2])
            if t >= 0.6 or u >= 0.45:
                dup += 1
                print(f"alike (titles {t:.0%}, rules {u:.0%}): {w[i][0]['id']} {w[i][0]['title']}  ~  {w[j][0]['id']} {w[j][0]['title']}")
    print(f"{len(rs)} lesson(s): {f'{bad} with problems' if bad else 'format OK'}, {dup} near-duplicate pair(s) to look at")
    sys.exit(1 if bad else 0)


def locked():
    DIR.mkdir(exist_ok=True)
    f = open(DIR / ".lock", "a")
    fcntl.flock(f, fcntl.LOCK_EX)
    return f


def write(path, text):
    tmp = Path(f"{path}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def add(name, opt, warn_alike=True):
    """Write one record; return its number (K014). Exits with the problems when the record would be malformed."""
    name = re.sub(r"^lessons/|\.md$", "", name or "")
    if not re.match(r"^[a-z][a-z0-9-]*$", name):
        sys.exit("usage: python3 tools/lessons.py add <file> --title ... --rule ... --steps a,b --kind rule (the file is a plain name like story)")
    meta = {"for": opt.get("for", "shorts"), "steps": ", ".join(split_list(opt.get("steps"))), "kind": opt.get("kind", ""),
            "date": opt.get("date", TODAY)}
    meta.update({k: opt[k] for k in ("about", "from", "evidence", "comment", "replaces") if opt.get(k)})
    lock = locked()
    nid = "K%03d" % (max([num(r) for r in all_lessons()] or [0]) + 1)
    rec = (f"### {nid} · {opt.get('title', '')}\n" + " · ".join(f"{k}: {v}" for k, v in meta.items() if v) + "\n"
           + opt.get("rule", "") + "\n" + (f"Why: {opt['why']}\n" if opt.get("why") else ""))
    tmp = DIR / ".new.md"
    write(tmp, rec)
    parsed = parse_file(tmp)
    tmp.unlink()
    p = problems(parsed[0]) if parsed else ["the record did not parse: give --title"]
    if p:
        sys.exit("not added:\n" + "".join(f"  - {x}\n" for x in p))
    r = parsed[0]
    for o in live(all_lessons()) if warn_alike else []:
        if alike(words(o["title"]), words(r["title"])) >= 0.6 or alike(words(o["rule"]), words(r["rule"])) >= 0.45:
            print(f'note: {o["id"]} looks alike ("{o["title"]}"): sharpen that one instead, or retire it')
    path = DIR / f"{name}.md"
    old = path.read_text(encoding="utf-8") if path.is_file() else f"# Lessons · {name}\n"
    write(path, old.rstrip() + "\n\n" + rec)
    lock.close()
    print(f"added {nid} to {path}")
    return nid


def retire(lid, why):
    lid = lid.upper()
    lock = locked()
    r = next((x for x in all_lessons() if x["id"] == lid), None)
    if not r:
        sys.exit(f"no lesson {lid}")
    if r["retired"]:
        sys.exit(f"{lid} is already retired")
    text = Path(r["file"]).read_text(encoding="utf-8")
    head = r["raw"].split("\n")[0]
    i = text.find(head)
    j = text.find(r["metaline"], i)
    if i < 0 or j < 0:
        sys.exit(f"cannot find {lid} in {r['file']}")
    new = f"{r['metaline']} · retired: {TODAY} {why.replace('·', '-')}"
    write(r["file"], text[:j] + new + text[j + len(r["metaline"]):])
    lock.close()
    print(f"retired {lid}")


def main(argv):
    opt, args, i = {}, [], 0
    while i < len(argv):
        if argv[i].startswith("--") and i + 1 < len(argv):
            opt[argv[i][2:]] = argv[i + 1]
            i += 2
        else:
            args.append(argv[i])
            i += 1
    if not args:
        print(__doc__.strip())
        sys.exit(0)
    cmd, rest = args[0], args[1:]
    if cmd == "brief":
        brief(rest[0] if rest else None, opt.get("new", 2))
    elif cmd == "step" and rest:
        step(rest[0])
    elif cmd == "find" and rest:
        find(rest[0])
    elif cmd == "show" and rest:
        show(rest)
    elif cmd == "add":
        add(rest[0] if rest else "", opt)
    elif cmd == "retire" and len(rest) == 2:
        retire(*rest)
    elif cmd == "check":
        check()
    elif cmd == "dump":
        dump()
    else:
        print(__doc__.strip())
        sys.exit(2)


if __name__ == "__main__":
    main(sys.argv[1:])
