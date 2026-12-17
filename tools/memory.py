"""memory.py: what the agent knows, recorded and recalled with plain commands. One entry point over the lessons
(lessons/*.md), the topics (data/topics.tsv), the journal (data/runs/journal.jsonl) and the owners' shot comments,
read through the graph (tools/catalogue.py, RelateDB). Every question is a named constant in this file: nobody writes
Cypher. Every write goes to a file (a lesson record through lessons.py, a note through run.py, a topic into
data/topics.tsv); the graph is rebuilt from the files on the next read.

  python3 tools/memory.py recall <thing> [--all]     what we know about a topic, animal, place, clip label, Short
                                                     date, lesson id, run name or clip tag (it finds out which): the
                                                     lessons (a topic's subtopics included), the Shorts, the owners'
                                                     comments, the clips tagged with it (unused first), the journal
                                                     notes that name it
  python3 tools/memory.py apply <step> [--short <date>]   the lessons to read before a step: the owners' rules first,
                                                     then those about the Short's animal, place, clips and topics, in
                                                     full, then the rest of the step by title. NEW marks a lesson
                                                     learned after the Short was drafted
  python3 tools/memory.py remember "<rule>" --title "..." --why "..." --topics a,b --steps x,y
          --kind rule|owner|technique|gotcha|fact [--about <animal or place>,...] [--evidence <date>]
          [--comment <date>/c1] [--from "<who, their words>"] [--replaces K004] [--file <name>] [--run <run>] [--new]
                                                     a new lesson. --topics is needed (a lesson with no topic is
                                                     found by no recall, and no repeated fix can be closed by it);
                                                     unknown topics are refused, with the nearest ones.
                                                     Near-duplicates (a shared topic and title words in common) are
                                                     printed and the lesson is NOT written, unless --new (it is new)
                                                     or --replaces K004 (it sharpens K004, which is retired "replaced
                                                     by" the new one). --run also writes a journal note. Prints the id
  python3 tools/memory.py why <K004>                 where a lesson came from: the owners' comment and their words,
                                                     the Shorts it was learned from, the notes that name it, and what
                                                     it replaced or was replaced by
  python3 tools/memory.py topics [<topic>]           the topic tree with lesson and note counts
  python3 tools/memory.py topics add <name> [--parent <topic>] [--alias a,b]
  python3 tools/memory.py gaps                       hygiene: the same fix noted twice on one topic ("second time, make
                                                     it permanent": the fixes are the notes written with --fix, on
                                                     the topics their --about names; closed by a lesson under that
                                                     topic since the first fix, unless the fix came back after it),
                                                     the requests nobody answered yet, notes for a run that has not
                                                     started since, owners' comments open over 2 days, lessons with
                                                     no topic, topics with no lesson, about: words that are nothing known
  python3 tools/memory.py note <run> "<text>" [--to <run>] [--about <thing>,...] [--fix] [--ask]
                                                     a journal note (python3 tools/run.py note): --about says what it
                                                     is about (a Short's date, K012, a clip, a topic), --fix that it
                                                     records a fix (needs a topic in --about), --ask that it is a
                                                     request, open until answered (python3 tools/run.py answer)
  python3 tools/memory.py check <date> | --spec <file>   whether a Short (or a hook spec before it is built) shows
                                                     seconds, a scene or a song another Short already used
                                                     (python3 tools/catalogue.py check; the audit runs it)
  python3 tools/memory.py brief <run>                the start-of-run brief (python3 tools/lessons.py brief)
  python3 tools/memory.py retire <K004> "<why>"      a lesson that turned out wrong (python3 tools/lessons.py retire)

Read commands take --json. Lines start with ids (K008, 2026-01-05, 2026-01-05/c1, N0012) so the next command is a copy.
Needs tools/bin/relate (README, Setup) for everything but note, brief, retire and topics add.
"""
import contextlib
import difflib
import io
import json
import os
import re
import sys
import time
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import catalogue as cat   # noqa: E402  (also moves to the repo root)
import lessons as L       # noqa: E402
import run as J           # noqa: E402

DATE = r'\d{4}-\d\d-\d\d(?:-\d+)?'
NOTES_SHOWN = 8           # recall shows the newest notes; --all shows every one
CLIPS_SHOWN = 10          # recall shows the clips of a tag, unused first; --all shows every one
REPEAT_DAYS = 14          # gaps: the same fix noted twice within this many days
COMMENT_DAYS = 2          # gaps: an owners' comment open longer than this

# ---------- the questions ----------
# Which kind of thing is this name? Places and animals (topics, runs, clips, Shorts and lessons are checked first).
Q_NAMES = """
MATCH (x) WHERE x:Place OR x:Animal
RETURN labels(x)[0] AS kind, x.name AS name ORDER BY name"""
Q_LESSON_HEAD = """
MATCH (l:Lesson {id: $id})
RETURN l.id AS id, l.title AS title, l.rule AS rule, l.why AS why, l.kind AS kind, l.date AS date, l.steps AS steps,
       l.from AS from, l.file AS file, l.retired AS retired, l.retired_why AS retired_why, l.comment AS comment"""
Q_LESSON_KINDS = """
MATCH (l:Lesson) WHERE l.id IN $ids
RETURN l.id AS id, l.kind AS kind, l.date AS date"""
Q_LESSON_ABOUT = """
MATCH (l:Lesson {id: $id})-[:ABOUT]->(x)
RETURN labels(x)[0] AS kind, x.name AS name ORDER BY kind, name"""
Q_CLIP_HEAD = """
MATCH (c:Clip {label: $id})
RETURN c.label AS label, c.place AS place, c.date AS date, c.dur_s AS dur, c.tags AS tags"""
Q_CLIP_SEEN = """
MATCH (c:Clip {label: $id})-[t:TAGGED]->(g:Tag)
RETURN g.name AS tag, t.from_s AS from_s, t.to_s AS to_s, t.note AS note ORDER BY from_s, tag"""
Q_TAG = """
MATCH (g:Tag {name: $name}) RETURN g.name AS name"""
Q_SHORT_HEAD = """
MATCH (v:Short {id: $id})
OPTIONAL MATCH (v)-[:FEATURES]->(a:Animal)
OPTIONAL MATCH (a)-[:IN]->(t:Topic)
RETURN v.id AS id, v.title AS title, v.state AS state, a.name AS animal, v.place AS place, collect(t.name) AS topics"""
Q_ANIMAL_TOPICS = """
MATCH (a:Animal {name: $name})-[:IN]->(:Topic)-[:IN*0..]->(t:Topic)
RETURN DISTINCT t.name AS name"""
# Live lessons about any of these topics, places or animals.
Q_LESSONS_ABOUT = """
MATCH (l:Lesson)-[:ABOUT]->(x)
WHERE NOT l.retired AND (x:Topic OR x:Place OR x:Animal) AND x.name IN $names
RETURN l.id AS id, l.kind AS kind, l.date AS date, l.title AS title, collect(DISTINCT x.name) AS via
ORDER BY id"""
# Live lessons that name one of these clips, or are named by id.
Q_LESSONS_NAMING = """
MATCH (l:Lesson)-[:MENTIONS]->(c:Clip)
WHERE NOT l.retired AND c.label IN $ids
RETURN l.id AS id, l.kind AS kind, l.date AS date, l.title AS title, collect(c.label) AS via
ORDER BY id"""
# The Shorts that show these animals, places, topics' animals or clips, and those these lessons were learned from.
Q_SHORTS_FOR = """
MATCH (v:Short)-[:FEATURES]->(a:Animal)-[:IN]->(t:Topic) WHERE t.name IN $topics
RETURN v.id AS id, v.state AS state, v.title AS title, 'shows ' + a.name AS why
UNION
MATCH (v:Short)-[:FEATURES|AT]->(x) WHERE x.name IN $names
RETURN v.id AS id, v.state AS state, v.title AS title, 'shows ' + x.name AS why
UNION
MATCH (v:Short)-[:HAS]->(s:Shot)-[:OF]->(c:Clip) WHERE c.label IN $clips
RETURN v.id AS id, v.state AS state, v.title AS title, 'shot ' + toString(s.n) + ' shows ' + c.label AS why
UNION
MATCH (v:Short)<-[:EVIDENCE]-(l:Lesson) WHERE l.id IN $lessons
RETURN v.id AS id, v.state AS state, v.title AS title, 'taught ' + l.id AS why"""
# The owners' comments on these Shorts or clips, and those these lessons were learned from.
Q_COMMENTS_FOR = """
MATCH (k:Comment)-[:ON]->(v:Short) WHERE v.id IN $shorts
RETURN k.id AS id, k.status AS status, k.created AS created, k.text AS text, k.reply AS reply, 'on ' + v.id AS why
UNION
MATCH (k:Comment)-[r:OF]->(c:Clip) WHERE c.label IN $clips
RETURN k.id AS id, k.status AS status, k.created AS created, k.text AS text, k.reply AS reply,
       'on ' + c.label + ' at ' + toString(r.at_s) + ' s' AS why
UNION
MATCH (k:Comment)<-[:FROM]-(l:Lesson) WHERE l.id IN $lessons
RETURN k.id AS id, k.status AS status, k.created AS created, k.text AS text, k.reply AS reply, 'taught ' + l.id AS why"""
# The journal notes whose text names one of these things, newest first.
Q_NOTES_ABOUT = """
MATCH (n:Note)-[:ABOUT]->(x)
WHERE ((x:Short OR x:Lesson) AND x.id IN $ids) OR (x:Clip AND x.label IN $ids)
   OR ((x:Topic OR x:Place OR x:Animal) AND x.name IN $names)
RETURN n.id AS id, n.at AS at, n.t AS t, n.run AS run, n.kind AS kind, n.to AS to, n.text AS text, n.fix AS fix,
       n.ask AS ask, n.open AS open, n.re AS re, collect(DISTINCT coalesce(x.id, x.label, x.name)) AS via, n.seq AS seq
ORDER BY seq DESC"""
Q_NOTES_OF_RUN = """
MATCH (n:Note) WHERE n.run = $run OR n.to = $run
OPTIONAL MATCH (n)-[:TO]->(r:Run)
RETURN n.id AS id, n.at AS at, n.t AS t, n.run AS run, n.kind AS kind, n.to AS to, n.text AS text, n.fix AS fix,
       n.ask AS ask, n.open AS open, n.re AS re, r IS NOT NULL AND n.kind = 'note' AND r.last_start < n.t AS unread, n.seq AS seq
ORDER BY seq DESC"""
# The requests nobody has answered yet (a note --to manual, or one written with --ask), oldest first.
Q_OPEN_ASKS = """
MATCH (n:Note) WHERE n.open
RETURN n.id AS id, n.at AS at, n.t AS t, n.run AS run, n.kind AS kind, n.to AS to, n.text AS text, n.fix AS fix,
       n.ask AS ask, n.open AS open, n.seq AS seq
ORDER BY seq"""
Q_RUN = """
MATCH (r:Run {name: $run})
RETURN r.name AS name, r.last_start_at AS last_start, r.last_done_at AS last_done"""
# The lessons of one step.
Q_STEP_LESSONS = """
MATCH (l:Lesson)-[:FOR]->(:Step {name: $step})
WHERE NOT l.retired
RETURN l.id AS id, l.kind AS kind, l.date AS date, l.title AS title, l.rule AS rule"""
# Why each lesson matters for this Short: its animal, place, clips, the topics its animal is in, the topics the
# journal's notes on it name, the lessons learned from it or named in a note on it.
Q_APPLY = """
MATCH (v:Short {id: $id})-[:FEATURES|AT]->(x)<-[:ABOUT]-(l:Lesson)
RETURN l.id AS id, 'about' AS how, x.name AS what
UNION
MATCH (v:Short {id: $id})-[:HAS]->(s:Shot)-[:OF]->(c:Clip)<-[:MENTIONS]-(l:Lesson)
RETURN l.id AS id, 'names' AS how, c.label + ' (shot ' + toString(s.n) + ')' AS what
UNION
MATCH (v:Short {id: $id})<-[:EVIDENCE]-(l:Lesson)
RETURN l.id AS id, 'learned from this Short' AS how, '' AS what
UNION
MATCH (v:Short {id: $id})-[:FEATURES]->(:Animal)-[:IN]->(:Topic)-[:IN*0..]->(t:Topic)<-[:ABOUT]-(l:Lesson)
RETURN l.id AS id, 'topic' AS how, t.name AS what
UNION
MATCH (v:Short {id: $id})<-[:ABOUT]-(n:Note)-[:ABOUT]->(t:Topic)<-[:IN*0..]-(:Topic)<-[:ABOUT]-(l:Lesson)
RETURN l.id AS id, 'topic' AS how, t.name AS what
UNION
MATCH (v:Short {id: $id})<-[:ABOUT]-(n:Note)-[:ABOUT]->(t:Topic)<-[:IN*0..]-(:Topic)<-[:ABOUT]-(l:Lesson)
RETURN l.id AS id, 'in notes on it' AS how, n.id AS what
UNION
MATCH (v:Short {id: $id})<-[:ABOUT]-(n:Note)-[:ABOUT]->(l:Lesson)
RETURN l.id AS id, 'in notes on it' AS how, n.id AS what"""
Q_SHORT_CLIPS = """
MATCH (v:Short {id: $id})-[:HAS]->(:Shot)-[:OF]->(c:Clip)
RETURN DISTINCT c.label AS label"""
# Where a lesson came from, and what it replaced or was replaced by.
Q_WHY_COMMENTS = """
MATCH (l:Lesson {id: $id})-[:FROM]->(k:Comment)-[:ON]->(v:Short)
RETURN k.id AS id, k.text AS text, k.status AS status, k.reply AS reply, k.shot AS shot, k.clip AS clip,
       k.clip_s AS clip_s, k.created AS created, v.id AS short, v.title AS title"""
Q_WHY_EVIDENCE = """
MATCH (l:Lesson {id: $id})-[:EVIDENCE]->(v:Short)
RETURN v.id AS id, v.state AS state, v.title AS title ORDER BY id"""
Q_WHY_OLDER = """
MATCH p = (l:Lesson {id: $id})-[:SUPERSEDES*1..]->(o:Lesson)
RETURN o.id AS id, o.title AS title, o.date AS date, o.retired AS retired, o.retired_why AS retired_why, length(p) AS hops
ORDER BY hops"""
Q_WHY_NEWER = """
MATCH p = (n:Lesson)-[:SUPERSEDES*1..]->(l:Lesson {id: $id})
RETURN n.id AS id, n.title AS title, n.date AS date, n.retired AS retired, n.retired_why AS retired_why, length(p) AS hops
ORDER BY hops"""
# Live lessons with their topics (for near-duplicates) and the file each lives in.
Q_ALIKE = """
MATCH (l:Lesson) WHERE NOT l.retired
OPTIONAL MATCH (l)-[:ABOUT]->(t:Topic)
RETURN l.id AS id, l.title AS title, l.rule AS rule, l.file AS file, collect(t.name) AS topics"""
Q_COMMENT = """
MATCH (k:Comment {id: $id}) RETURN k.id AS id"""
# Lessons and notes per topic.
Q_TOPIC_COUNTS = """
MATCH (t:Topic)
OPTIONAL MATCH (t)<-[:ABOUT]-(l:Lesson) WHERE NOT l.retired
WITH t, count(l) AS lessons
OPTIONAL MATCH (t)<-[:ABOUT]-(n:Note)
RETURN t.name AS name, lessons, count(n) AS notes"""
# Hygiene.
Q_GAP_NO_TOPIC = """
MATCH (l:Lesson) WHERE NOT l.retired AND NOT (l)-[:ABOUT]->(:Topic)
RETURN l.id AS id, l.kind AS kind, l.title AS title, l.file AS file ORDER BY id"""
Q_GAP_UNREAD = """
MATCH (n:Note {kind: 'note'})-[:TO]->(r:Run)
WHERE r.name <> 'manual' AND r.last_start < n.t AND NOT n.ask
RETURN n.id AS id, n.at AS at, n.t AS t, n.run AS run, r.name AS to, n.text AS text,
       r.last_start_at AS last_start, n.seq AS seq ORDER BY seq"""
Q_GAP_OPEN_COMMENTS = """
MATCH (k:Comment {status: 'open'})-[:ON]->(v:Short)
RETURN k.id AS id, k.cid AS cid, k.created AS created, k.text AS text, v.id AS short, v.state AS state ORDER BY created"""
# The notes of the last days with their topics: said (run.py note --about) or matched by a word (no --about).
Q_GAP_TOPIC_NOTES = """
MATCH (n:Note {kind: 'note'})-[r:ABOUT]->(t:Topic)
WHERE n.t >= $since
RETURN t.name AS topic, n.id AS id, n.at AS at, n.t AS t, n.run AS run, n.to AS to, n.text AS text, n.fix AS fix,
       r.via AS via, n.seq AS seq ORDER BY topic, seq"""
# The newest live lesson filed under each topic or a topic under it.
Q_GAP_TOPIC_NEWEST = """
MATCH (t:Topic)<-[:IN*0..]-(:Topic)<-[:ABOUT]-(l:Lesson) WHERE NOT l.retired
RETURN t.name AS topic, max(l.date) AS newest"""
Q_GAP_UNKNOWN = """
MATCH (l:Lesson)-[:ABOUT]->(a:Animal)
WHERE NOT l.retired AND NOT (a)<-[:FEATURES]-(:Short) AND NOT (a)-[:IN]->(:Topic)
RETURN a.name AS word, collect(l.id) AS lessons ORDER BY word"""


# ---------- helpers ----------
def rows(q, **params):
    return cat.rows(q, **params)


def need_graph():
    if not os.access(cat.RELATE, os.X_OK):
        sys.exit(f'memory.py needs {cat.RELATE}: download it from https://github.com/relatedb/relate (README, Setup)')


def cut(s, n=110):
    s = re.sub(r'\s+', ' ', s or '').strip()
    return s if len(s) <= n else s[:n - 1] + '…'


def by_kind(ls):
    """owner first, then rule, technique, gotcha, fact; newest first within a kind."""
    ls = sorted(ls, key=lambda l: l['id'])
    ls = sorted(ls, key=lambda l: l.get('date') or '', reverse=True)
    return sorted(ls, key=lambda l: L.KINDS.index(l['kind']) if l.get('kind') in L.KINDS else 9)


def merge(rs, key='id', field='why'):
    """Rows with the same id, one per reason -> one row with every reason."""
    out = {}
    for r in rs:
        o = out.setdefault(r[key], {**r, field: []})
        for w in (r[field] if isinstance(r[field], list) else [r[field]]):
            if w not in o[field]:
                o[field].append(w)
    return list(out.values())


def emit(data, as_json, show):
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=1))
    else:
        show(data)


def note_line(n):
    to = f" → {n['to']}" if n.get('to') else ''
    unread = ' (not read yet)' if n.get('unread') and not n.get('ask') else ''
    what = (' DONE' if n['kind'] == 'done' else f" answer to {n.get('re') or '?'}" if n['kind'] == 'answer' else ' fix' if n.get('fix') else '')
    ask = (' [open request]' if n.get('open') else ' [request, answered]') if n.get('ask') else ''
    return f"{n['id']:<5} {n['at']} {n['run']}{to}{what}{ask}{unread}: {cut(n['text'], 140)}"


def all_words():
    """Every name recall and remember know, for "did you mean"."""
    words = set(cat.topic_words(cat.load_topics())) | set(J.RUNS)
    with contextlib.suppress(Exception):
        words |= {r['name'] for r in rows(Q_NAMES)}
    return sorted(words)


def nearest(word, pool, n=4):
    w = (word or '').lower()
    low = {p.lower(): p for p in pool}
    hits = difflib.get_close_matches(w, list(low), n=n, cutoff=0.5)
    hits += [p for p in low if w and (w in p or p in w) and p not in hits]
    return [low[h] for h in hits][:n]


# ---------- recall ----------
def resolve(thing):
    """(kind, key) for a name: lesson, short, run, clip, topic, place or animal; (None, suggestions) when unknown."""
    t = (thing or '').strip()
    if re.fullmatch(r'[Kk]\d+', t) and rows(Q_LESSON_HEAD, id=t.upper()):
        return 'lesson', t.upper()
    if re.fullmatch(DATE, t) and os.path.isfile(f'shorts/{t}/spec.json'):
        return 'short', t
    if t.lower() in J.RUNS:
        return 'run', t.lower()
    if rows(Q_CLIP_HEAD, id=t):
        return 'clip', t
    topic = cat.resolve_topic(t)
    if topic:
        return 'topic', topic
    names = rows(Q_NAMES)
    for r in names:
        if r['name'].lower() == t.lower():
            return r['kind'].lower(), r['name']
    ends = [r for r in names if r['kind'] == 'Animal' and re.search(rf'\b{re.escape(t.lower())}\b', r['name'])]
    if len(ends) == 1:   # "blacktip" -> "blacktip reef shark"
        return 'animal', ends[0]['name']
    if rows(Q_TAG, name=t.lower()):   # a tag of a clip (tools/index.py tag) that no Short or lesson names yet
        return 'tag', t.lower()
    return None, nearest(t, all_words())


def recall(thing, show_all=False):
    kind, key = resolve(thing)
    if not kind:
        return {'kind': None, 'thing': thing, 'did_you_mean': key}
    topics = cat.load_topics()
    d = {'kind': kind, 'key': key, 'head': {}, 'lessons': [], 'shorts': [], 'comments': [], 'notes': []}
    ids, names, clips, short_names, short_topics, short_clips, shorts = [], [], [], [], [], [], []
    if kind == 'topic':
        sub = cat.subtree(topics, key)
        d['head'] = {'path': ' > '.join(cat.topic_path(topics, key)), 'aliases': topics[key]['aliases'],
                     'under': [t for t in sub if t != key]}
        names, short_topics = sub, sub
    elif kind == 'animal':
        ts = [r['name'] for r in rows(Q_ANIMAL_TOPICS, name=key)]
        d['head'] = {'topics': ts}
        names, short_names = [key, *ts], [key]
    elif kind == 'place':
        names, short_names = [key], [key]
    elif kind == 'tag':
        names = [key]
    elif kind == 'clip':
        d['head'] = rows(Q_CLIP_HEAD, id=key)[0]
        d['head']['seen'] = rows(Q_CLIP_SEEN, id=key)
        ids, clips, short_clips = [key], [key], [key]
    elif kind == 'short':
        h = rows(Q_SHORT_HEAD, id=key)[0]
        d['head'] = h
        ids, shorts = [key], [key]
    elif kind == 'lesson':
        h = rows(Q_LESSON_HEAD, id=key)[0]
        h['about'] = [f"{r['kind'].lower()} {r['name']}" for r in rows(Q_LESSON_ABOUT, id=key)]
        h['replaces'] = [r['id'] for r in rows(Q_WHY_OLDER, id=key) if r['hops'] == 1]
        h['replaced_by'] = [r['id'] for r in rows(Q_WHY_NEWER, id=key) if r['hops'] == 1]
        d['head'] = h
        ids = [key]
    elif kind == 'run':
        r = rows(Q_RUN, run=key)
        d['head'] = {**(r[0] if r else {'name': key}), 'steps': L.RUNS.get(key, [])}
        d['requests'] = [n for n in rows(Q_OPEN_ASKS) if n['to'] == key]   # first, and whatever their age
        asked = {n['id'] for n in d['requests']}
        d['notes'] = [n for n in rows(Q_NOTES_OF_RUN, run=key) if n['id'] not in asked]
    # the lessons
    if kind == 'short':
        d['lessons'] = merge([{'id': r['lesson'], 'title': r['title'], 'why': r['why'] + (f" (shot {r['n']})" if r['n'] else '')}
                              for r in rows(cat.Q_LESSONS, id=key)])
        kinds = {r['id']: r for r in rows(Q_LESSON_KINDS, ids=[l['id'] for l in d['lessons']])}
        for l in d['lessons']:
            l.update(kind=kinds.get(l['id'], {}).get('kind', ''), date=kinds.get(l['id'], {}).get('date', ''))
    elif names or clips:
        ls = rows(Q_LESSONS_ABOUT, names=names) if names else []
        ls += rows(Q_LESSONS_NAMING, ids=clips) if clips else []
        d['lessons'] = merge(ls, field='via')
    d['lessons'] = by_kind(d['lessons'])
    lesson_ids = [key] if kind == 'lesson' else [l['id'] for l in d['lessons']] if kind != 'short' else []
    # the Shorts and the comments
    if kind not in ('short', 'run'):
        d['shorts'] = merge(rows(Q_SHORTS_FOR, topics=short_topics, names=short_names, clips=short_clips,
                                 lessons=lesson_ids if kind in ('topic', 'lesson') else []))
        shown = [v['id'] for v in d['shorts'] if any(w.startswith(('shows', 'shot')) for w in v['why'])]
        d['comments'] = merge(rows(Q_COMMENTS_FOR, shorts=shown, clips=clips, lessons=lesson_ids))
    elif kind == 'short':
        d['comments'] = merge(rows(Q_COMMENTS_FOR, shorts=shorts, clips=[r['label'] for r in rows(Q_SHORT_CLIPS, id=key)],
                                   lessons=[]))
    # the clips with this tag (tools/index.py tag), unused ones first
    d['clips'] = cat.fresh_clips(key)['clips'] if kind in ('topic', 'animal', 'tag') else []
    d['clips_total'] = len(d['clips'])
    if not show_all:
        d['clips'] = d['clips'][:CLIPS_SHOWN]
    # the notes
    if kind != 'run':
        d['notes'] = rows(Q_NOTES_ABOUT, ids=ids, names=names)
    d['notes_total'] = len(d['notes'])
    if not show_all:
        d['notes'] = d['notes'][:NOTES_SHOWN]
    return d


def show_recall(d):
    if not d['kind']:
        print(f"recall: nothing is called \"{d['thing']}\"" + (f". Did you mean: {', '.join(d['did_you_mean'])}?" if d['did_you_mean'] else ''))
        print('A topic, animal, place, clip label, Short date (2026-01-05), lesson id (K008) or run name: '
              'python3 tools/memory.py topics lists the topics.')
        return
    k, h = d['kind'], d['head']
    if k == 'topic':
        print(f"topic {d['key']} ({h['path']})" + (f" · aliases: {', '.join(h['aliases'])}" if h['aliases'] else '')
              + (f" · under it: {', '.join(h['under'])}" if h['under'] else ''))
    elif k == 'animal':
        print(f"animal {d['key']}" + (f" (topics: {', '.join(h['topics'])})" if h['topics'] else ''))
    elif k == 'place':
        print(f"place {d['key']}")
    elif k == 'tag':
        print(f"tag {d['key']} (seen in clips; no topic, Short or lesson names it yet)")
    elif k == 'clip':
        print(f"clip {d['key']} · {h['place']} · {h['date']} · {h['dur']} s · {', '.join(h['tags'] or [])}")
        for x in h.get('seen') or []:
            print(f"  seen {x['from_s']:g}-{x['to_s']:g} s: {x['tag']}" + (f" ({cut(x['note'], 100)})" if x['note'] else ''))
    elif k == 'short':
        print(f"Short {d['key']} \"{h['title'] or ''}\" · {h['state']} · {h['animal'] or '-'} · {h['place'] or '-'}"
              + (f" · topics: {', '.join(h['topics'])}" if h['topics'] else ''))
    elif k == 'lesson':
        print(f"{d['key']} · {h['title']}{' (RETIRED: ' + (h['retired_why'] or '') + ')' if h['retired'] else ''}")
        print(f"  {h['kind']} · {h['date']} · steps {h['steps']} · {h['file']}" + (f" · about {', '.join(h['about'])}" if h['about'] else ''))
        print(f"  {cut(h['rule'], 400)}")
        for lab, v in (('replaces', h['replaces']), ('replaced by', h['replaced_by'])):
            if v:
                print(f"  {lab}: {', '.join(v)}")
        print(f"  Where it came from: python3 tools/memory.py why {d['key']}")
    elif k == 'run':
        print(f"run {d['key']} · last started {h.get('last_start') or 'never'} · last done {h.get('last_done') or 'never'}")
        if h['steps']:
            print(f"  reads the lessons of: {' '.join(h['steps'])} (python3 tools/memory.py brief {d['key']})")
        if d.get('requests'):
            print(f"Requests for it that nobody answered yet ({len(d['requests'])}; python3 tools/run.py answer {d['key']} <id> \"...\"):")
            for n in d['requests']:
                print('  ' + note_line(n))
    if d['lessons']:
        print(f"Lessons ({len(d['lessons'])}):")
        for l in d['lessons']:
            via = l.get('via') or l.get('why') or []
            via = [v for v in via if v not in (d['key'],)]
            print(f"  {l['id']} {l.get('kind') or '':<9} {cut(l['title'], 90)}" + (f"  [{', '.join(via)}]" if via else ''))
    elif k not in ('lesson', 'run'):
        print('Lessons: none yet')
    if d['shorts']:
        print(f"Shorts ({len(d['shorts'])}):")
        for v in sorted(d['shorts'], key=lambda v: v['id']):
            print(f"  {v['id']} {v['state']:<16} {cut(v['title'], 60)}  [{', '.join(v['why'])}]")
    if d['comments']:
        print(f"The owners' comments ({len(d['comments'])}):")
        for c in d['comments']:
            print(f"  {c['id']} [{c['status']}] \"{cut(c['text'], 100)}\"  [{', '.join(c['why'])}]"
                  + (f"\n      reply: {cut(c['reply'], 100)}" if c.get('reply') else ''))
    if d.get('clips'):
        more = d['clips_total'] - len(d['clips'])
        print(f"Clips ({d['clips_total']}, unused first{f'; {more} more: --all' if more else ''}; python3 tools/index.py fresh {d['key']}):")
        for c in d['clips']:
            use = 'unused' if not c['used'] else 'used in ' + ', '.join(sorted({u['short'] for u in c['used']}))
            segs = '; '.join(f"{x['tag']} {x['from_s']:g}-{x['to_s']:g} s" + (f" ({cut(x['note'], 50)})" if x['note'] else '')
                             for x in c['segments'][:3])
            print(f"  {c['label']} {c['place'] or '-'} {use} · {segs}")
    if d['notes']:
        more = d['notes_total'] - len(d['notes'])
        print(f"Journal notes ({d['notes_total']}, newest first{f'; {more} older: --all' if more else ''}):")
        for n in d['notes']:
            print('  ' + note_line(n))
    elif k != 'lesson' and not d.get('requests'):
        print('Journal notes: none name it')


# ---------- apply ----------
def apply(step, sid=None):
    if step not in L.STEPS:
        sys.exit(f'unknown step "{step}" (steps: {" ".join(L.STEPS)})')
    ls = rows(Q_STEP_LESSONS, step=step)
    d = {'step': step, 'short': None, 'drafted': None, 'owners': [], 'for_short': [], 'rest': []}
    why = {}
    if sid:
        h = rows(Q_SHORT_HEAD, id=sid)
        if not h:
            sys.exit(f'no Short {sid} (python3 tools/short.py queue)')
        d['short'] = h[0]
        made = [(cat.read_json(f'shorts/{sid}/{n}.json') or {}).get('at') for n in ('draft', 'review', 'upload')]
        d['drafted'] = (next((m for m in made if m), '') or '')[:10] or None   # when it was made, as far as the files say
        for r in rows(Q_APPLY, id=sid):
            why.setdefault(r['id'], {}).setdefault(r['how'], [])
            if r['what'] not in why[r['id']][r['how']]:
                why[r['id']][r['how']].append(r['what'])
        order = ['about', 'names', 'learned from this Short', 'topic', 'in notes on it']
        why = {k: [f"{h} {', '.join(sorted(w, key=lambda x: (len(x), x)))}".strip() for h in order if (w := v.get(h))]
               for k, v in why.items()}
    for l in by_kind(ls):
        l['why'] = why.get(l['id'], [])
        l['new'] = bool(d['drafted'] and l['date'] > d['drafted'])
        d['owners' if l['kind'] == 'owner' else 'for_short' if l['why'] else 'rest'].append(l)
    return d


def show_apply(d):
    v = d['short']
    n = len(d['owners']) + len(d['for_short']) + len(d['rest'])
    print(f"apply {d['step']}: {n} lesson(s) for the step \"{d['step']}\"", end='')
    if v:
        print(f" · Short {v['id']} ({v['state']}, {v['animal'] or '-'}, {v['place'] or '-'})"
              + (f", made {d['drafted']}: NEW marks a lesson learned after that" if d['drafted'] else ', not handed over yet'))
    else:
        print(". With --short <date>, those about its animal, place, clips and topics come first.")

    def full(l):
        print(f"{l['id']} {l['kind']:<9} {l['title']}" + (f"  [{' · '.join(l['why'])}]" if l['why'] else '') + ('  NEW' if l['new'] else ''))
        print(f"     {cut(l['rule'], 600)}")

    print(f"\n== The owners' rules ({len(d['owners'])})")
    for l in d['owners']:
        full(l)
    if v:
        print(f"\n== For this Short ({len(d['for_short'])})")
        for l in d['for_short']:
            full(l)
        print(f"\n== The rest of the step, by title ({len(d['rest'])}; the whole record and its why: python3 tools/memory.py why <K###>)")
        for l in d['rest']:
            print(f"{l['id']} {l['kind']:<9} {l['title']}" + ('  NEW' if l['new'] else ''))
    else:
        print(f"\n== The step's other lessons ({len(d['rest'])})")
        for l in d['rest']:
            full(l)


# ---------- remember ----------
def resolve_topics(words):
    """Every word -> its topic; exits with the nearest known topics for a word that is none."""
    topics = cat.load_topics()
    out, bad = [], []
    for w in words:
        t = cat.resolve_topic(w, topics)
        if t and t not in out:
            out.append(t)
        elif not t:
            bad.append(w)
    if bad:
        pool = list(cat.topic_words(topics))
        lines = [f'unknown topic "{w}"' + (f": nearest {', '.join(dict.fromkeys(cat.resolve_topic(x, topics) for x in nearest(w, pool)))}"
                                           if nearest(w, pool) else '') for w in bad]
        sys.exit('not written:\n  ' + '\n  '.join(lines)
                 + '\nUse a known topic (python3 tools/memory.py topics), or add one: python3 tools/memory.py topics add <name> --parent <topic>')
    return out


def related(topics, a, b):
    """Two topics are the same subject when one is the other or under it."""
    return a in cat.topic_path(topics, b) or b in cat.topic_path(topics, a)


def near_duplicates(title, rule, mine):
    topics = cat.load_topics()
    tw, rw, out = L.words(title), L.words(rule), []
    for o in rows(Q_ALIKE):
        shared = [t for t in o['topics'] if any(related(topics, t, m) for m in mine)]
        common = tw & L.words(o['title'])
        t_alike, r_alike = L.alike(tw, L.words(o['title'])), L.alike(rw, L.words(o['rule']))
        if (shared and (len(common) >= 2 or t_alike >= 0.25)) or t_alike >= 0.6 or r_alike >= 0.45:
            out.append({**o, 'shared_topics': shared, 'common_words': sorted(common),
                        'title_alike': round(t_alike, 2), 'rule_alike': round(r_alike, 2)})
    return out


def default_file(topic):
    """The lessons file that holds most lessons about this topic, else lessons/<its root topic>.md."""
    topics = cat.load_topics()
    sub = set(cat.subtree(topics, topic))
    counts = {}
    for o in rows(Q_ALIKE):
        if sub & set(o['topics']):
            counts[o['file']] = counts.get(o['file'], 0) + 1
    if counts:
        return os.path.basename(max(sorted(counts), key=counts.get))[:-3]
    return cat.topic_path(topics, topic)[0]


def clean(v):
    return re.sub(r'\s+·\s+', ', ', re.sub(r'\s*\n\s*', ' ', v or '')).strip()


def remember(rule, o):
    if not L.split_list(o.get('topics')):
        # a lesson with no topic is found only by its steps: recall misses it, and "second time, make it permanent"
        # cannot see that it exists (in the channel this came from, 351 of 634 lessons had none)
        sys.exit('not written: --topics is needed. What is the lesson about? One topic or more from python3 tools/memory.py topics '
                 '(an animal, a kind of\n  problem such as framing or music, a script). A new word: python3 tools/memory.py topics add <name> --parent <topic>')
    for k in ('title', 'steps', 'kind'):
        if not o.get(k):
            sys.exit(f'not written: --{k} is missing. Usage: python3 tools/memory.py remember "<rule>" --title "..." --why "..." '
                     '--topics a,b --steps x,y --kind rule')
    if not (rule or '').strip():
        sys.exit('not written: the rule (the first argument) is empty')
    if o['kind'] not in L.KINDS:
        sys.exit(f'not written: --kind {o["kind"]} is not one of {" ".join(L.KINDS)}')
    steps = L.split_list(o['steps'])
    bad = [s for s in steps if s not in L.STEPS]
    if bad:
        sys.exit(f'not written: unknown step(s) {", ".join(bad)} (steps: {" ".join(L.STEPS)})')
    mine = resolve_topics(L.split_list(o['topics']))
    about = [a for a in L.split_list(o.get('about')) if cat.resolve_topic(a) not in mine]   # kept as written
    shown = mine + [t for t in dict.fromkeys(cat.resolve_topic(a) for a in about) if t]   # "stingray" is in ray
    if o['kind'] == 'owner' and not (o.get('from') or o.get('comment')):
        sys.exit("not written: an owners' rule keeps their words: --from \"owners, '<what they said>'\" or --comment <date>/c1")
    for e in re.findall(DATE, o.get('evidence') or ''):
        if not os.path.isdir(f'shorts/{e}'):
            sys.exit(f'not written: --evidence {e}: there is no shorts/{e}/')
    for k in re.findall(rf'{DATE}/c\d+', o.get('comment') or ''):
        if not rows(Q_COMMENT, id=k):
            sys.exit(f'not written: --comment {k} is not a comment (python3 tools/shots.py comments --all)')
    rep = (o.get('replaces') or '').upper() or None
    if rep:
        h = rows(Q_LESSON_HEAD, id=rep)
        if not h:
            sys.exit(f'not written: --replaces {rep}: no such lesson')
        if h[0]['retired']:
            sys.exit(f'not written: {rep} is already retired ({h[0]["retired_why"]}); replace the lesson that replaced it '
                     f'(python3 tools/memory.py why {rep})')
    dups = [x for x in near_duplicates(o['title'], rule, shown) if x['id'] != rep]
    if dups and not o.get('new') and not rep:
        print('near-duplicates: these lessons may already say it')
        for x in dups:
            print(f"  {x['id']} {x['title']}  [topics {', '.join(x['topics']) or '-'}; words in common: "
                  f"{', '.join(x['common_words']) or '-'}; rules {x['rule_alike']:.0%} alike]")
        sys.exit('not written. Sharpen one: the same command with --replaces <K###> (the old one is retired), '
                 'or say it is new with --new')
    opt = {'title': clean(o['title']), 'rule': rule.strip(), 'why': (o.get('why') or '').strip(), 'steps': ', '.join(steps),
           'kind': o['kind'], 'for': o.get('for', 'shorts'), 'about': ', '.join(mine + about),
           'from': clean(o.get('from')), 'evidence': clean(o.get('evidence')), 'comment': clean(o.get('comment')),
           'replaces': rep or ''}
    name = o.get('file') or default_file(mine[0])
    with contextlib.redirect_stdout(io.StringIO()):
        nid = L.add(name, opt, warn_alike=False)
        if rep:
            L.retire(rep, f'replaced by {nid}')
    print(f"remembered {nid} in lessons/{re.sub(r'^lessons/|.md$', '', name)}.md · topics {', '.join(shown)}"
          + (f" · {rep} is retired, replaced by {nid}" if rep else '')
          + (f" · {len(dups)} alike lesson(s) kept (--new)" if dups and not rep else ''))
    if o.get('run'):
        with contextlib.redirect_stdout(io.StringIO()):
            J.main(['note', o['run'], f"remembered {nid} · {opt['title']}" + (f" (replaces {rep})" if rep else ''),
                    '--about', ','.join([nid, *mine])])
    return nid


# ---------- why ----------
def why(lid):
    lid = lid.upper()
    h = rows(Q_LESSON_HEAD, id=lid)
    if not h:
        sys.exit(f'no lesson {lid} (python3 tools/memory.py recall <word> finds one)')
    return {'lesson': h[0], 'about': rows(Q_LESSON_ABOUT, id=lid), 'comments': rows(Q_WHY_COMMENTS, id=lid),
            'evidence': rows(Q_WHY_EVIDENCE, id=lid),
            'notes': sorted(rows(Q_NOTES_ABOUT, ids=[lid], names=[]), key=lambda n: n['seq']),
            'replaces': rows(Q_WHY_OLDER, id=lid), 'replaced_by': rows(Q_WHY_NEWER, id=lid)}


def show_why(d):
    l = d['lesson']
    print(f"{l['id']} · {l['title']}{'  (RETIRED: ' + (l['retired_why'] or '') + ')' if l['retired'] else ''}")
    print(f"  {l['kind']} · learned {l['date']} · steps {l['steps']} · {l['file']}"
          + (f" · about {', '.join(x['name'] for x in d['about'])}" if d['about'] else ''))
    print(f"  {cut(l['rule'], 600)}")
    if l['why']:
        print(f"  Why: {cut(l['why'], 600)}")
    print('Where it came from:')
    if l['from']:
        print(f"  from: {l['from']}")
    for c in d['comments']:
        print(f"  {c['id']} the owners on Short {c['short']}" + (f" shot {c['shot']}" if c['shot'] is not None else '')
              + (f" (clip {c['clip']} at {c['clip_s']} s)" if c['clip'] else '') + f", {(c['created'] or '')[:10]} [{c['status']}]:"
              + f"\n      \"{c['text']}\"" + (f"\n      reply: {c['reply']}" if c['reply'] else ''))
    for v in d['evidence']:
        print(f"  {v['id']} learned from this Short ({v['state']}): {cut(v['title'], 70)}")
    if not (l['from'] or d['comments'] or d['evidence']):
        print('  (nothing recorded: no from:, comment: or evidence:)')
    if d['notes']:
        print('Journal notes that name it (oldest first):')
        for n in d['notes']:
            print('  ' + note_line(n))
    for lab, chain, arrow in (('Replaces (older first)', d['replaces'], '→'), ('Replaced by', d['replaced_by'], '←')):
        if chain:
            print(f'{lab}:')
            for x in chain:
                print(f"  {arrow} {x['id']} · {x['title']} ({x['date']}"
                      + (f"; retired {x['retired_why']}" if x['retired'] else '; live') + ')')


# ---------- topics ----------
def topic_tree(root=None):
    topics = cat.load_topics()
    if root:
        t = cat.resolve_topic(root, topics)
        if not t:
            sys.exit(f'no topic "{root}"' + (f": nearest {', '.join(nearest(root, list(cat.topic_words(topics))))}" if nearest(root, list(cat.topic_words(topics))) else ''))
        root = t
    counts = {r['name']: r for r in rows(Q_TOPIC_COUNTS)}
    out = []

    def walk(name, depth):
        sub = cat.subtree(topics, name)
        out.append({'name': name, 'depth': depth, 'parent': topics[name]['parent'], 'aliases': topics[name]['aliases'],
                    'lessons': counts.get(name, {}).get('lessons', 0),
                    'lessons_in_all': sum(counts.get(s, {}).get('lessons', 0) for s in sub),
                    'notes': counts.get(name, {}).get('notes', 0)})
        for c in (n for n in topics if topics[n]['parent'] == name):
            walk(c, depth + 1)

    for r in ([root] if root else [n for n in topics if topics[n]['parent'] not in topics]):
        walk(r, 0)
    return out


def show_topics(rs):
    print(f"{'topic':<18}{'lessons':>8}{'in all':>8}{'notes':>7}  aliases")
    for r in rs:
        print(f"{'  ' * r['depth'] + r['name']:<18}{r['lessons']:>8}{r['lessons_in_all']:>8}{r['notes']:>7}  {', '.join(r['aliases'])}")
    print('A lesson names its topics in about: (python3 tools/memory.py remember --topics); recall <topic> shows them.')


def topics_add(name, parent, aliases):
    topics = cat.load_topics()
    name = (name or '').strip().lower()
    if not re.fullmatch(r'[a-z][a-z0-9 -]*[a-z0-9]', name):
        sys.exit('a topic is a short lower-case word or two: python3 tools/memory.py topics add <name> --parent <topic>')
    taken = cat.topic_words(topics)
    if name in taken:
        sys.exit(f'"{name}" is already ' + (f'a topic' if taken[name] == name else f'an alias of {taken[name]}'))
    parent = (parent or '').strip().lower()
    if parent:
        parent = cat.resolve_topic(parent, topics) or sys.exit(f'no topic "{parent}" to put it under (python3 tools/memory.py topics)')
    al = [a.lower() for a in L.split_list(aliases)]
    for a in al:
        if a in taken:
            sys.exit(f'the alias "{a}" already means {taken[a]}')
    text = open(cat.TOPICS, encoding='utf-8').read() if os.path.isfile(cat.TOPICS) else 'topic\tparent\taliases\n'
    tmp = f'{cat.TOPICS}.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(text.rstrip('\n') + f"\n{name}\t{parent}\t{', '.join(al)}\n")
    os.replace(tmp, cat.TOPICS)
    print(f"added topic {name}" + (f" under {parent}" if parent else ' (a new root)') + (f", aliases {', '.join(al)}" if al else '')
          + f" to {cat.TOPICS}")


# ---------- gaps ----------
def gaps():
    now = time.time()
    topics = cat.load_topics()
    tree = topic_tree()
    empty = [r['name'] for r in tree if r['lessons_in_all'] == 0 and r['name'] in topics]
    empty = [t for t in empty if topics[t]['parent'] not in empty]   # name the highest empty topic only
    old = []
    for c in rows(Q_GAP_OPEN_COMMENTS):
        try:
            t = datetime.fromisoformat(c['created']).timestamp()
        except (TypeError, ValueError):
            t = 0
        if now - t > COMMENT_DAYS * 86400:
            old.append(c)
    # The same fix twice. A fix is said, not guessed: run.py note --fix --about <topic>. Two such notes on one topic
    # are a repeat, exactly. It is closed by a live lesson filed under that topic (or a topic under it) on or after
    # the first fix, unless the fix was noted again on a later day than that lesson: then the lesson did not hold.
    newest = {r['topic']: r['newest'] for r in rows(Q_GAP_TOPIC_NEWEST)}
    animals = set(cat.subtree(topics, 'animal'))
    said, guess = {}, {}
    for n in rows(Q_GAP_TOPIC_NOTES, since=int(now - REPEAT_DAYS * 86400)):
        if n['via'] == 'said':
            if n['fix']:
                said.setdefault(n['topic'], []).append(n)
            continue
        # a note written without --about: guess. Only "<what was wrong> → <what fixed it>", filed by the words before
        # the arrow, and not by the animal (a fix is about what was wrong)
        wrong = re.split(r'→|->', n['text'] or '', maxsplit=1)
        rx = cat.words_rx([n['topic'], *topics.get(n['topic'], {}).get('aliases', [])])
        if len(wrong) == 2 and rx and rx.search(wrong[0]) and n['topic'] not in animals:
            guess.setdefault(n['topic'], []).append(n)
    twice = []
    for topic, ns in said.items():
        first = ns[0]['at'][:10]
        lesson = newest.get(topic) or ''
        lesson = lesson if lesson >= first else ''
        after = [n for n in ns if n['at'][:10] > lesson] if lesson else ns
        if len(ns) >= 2 and after:
            twice.append({'topic': topic, 'notes': ns, 'lesson': lesson or None, 'after_lesson': len(after) if lesson else None})
    twice.sort(key=lambda x: -len(x['notes']))
    guessed = [{'topic': t, 'notes': [n['id'] for n in ns]} for t, ns in guess.items()
               if len(ns) >= 2 and (newest.get(t) or '') < ns[0]['at'][:10]]
    return {'no_topic': rows(Q_GAP_NO_TOPIC), 'empty_topics': empty, 'requests': rows(Q_OPEN_ASKS), 'unread': rows(Q_GAP_UNREAD),
            'old_comments': old, 'fixed_twice': twice, 'guessed': guessed, 'unknown_about': rows(Q_GAP_UNKNOWN)}


def show_gaps(d):
    n = 0
    if d['fixed_twice']:
        n += len(d['fixed_twice'])
        print(f"== The same fix noted twice on one topic ({len(d['fixed_twice'])}): second time, make it permanent")
        for x in d['fixed_twice']:
            k = x['after_lesson']
            print(f"{x['topic']}: {len(x['notes'])} fixes since {x['notes'][0]['at'][:10]}, " + (
                f"fixed {k} more time{'s' if k > 1 else ''} after the lesson of {x['lesson']}: the lesson did not hold, "
                "make it a check (short.py audit) or a skill step" if x['lesson'] else 'no lesson on it since'))
            for m in x['notes']:
                print('  ' + note_line({**m, 'kind': 'note'}))
            if not x['lesson']:
                print(f"  → a check in short.py audit if a script can see it, and a lesson: python3 tools/memory.py remember \"<rule>\" "
                      f"--title \"...\" --why \"...\" --topics {x['topic']} --steps <steps> --kind rule")
    if d['guessed']:
        print('Guessed from the words of notes written without --about (not counted; say a fix with note --fix --about <topic>): '
              + ', '.join(f"{g['topic']} ({' '.join(g['notes'])})" for g in d['guessed']))
    if d['requests']:
        n += len(d['requests'])
        mine = sum(1 for m in d['requests'] if m['to'] == 'manual')
        print(f"== Requests nobody answered yet ({len(d['requests'])}: {len(d['requests']) - mine} for a run, {mine} for the owners). "
              'Each stays open until: python3 tools/run.py answer <run> <id> "..."')
        for m in d['requests']:
            print('  ' + note_line({**m, 'ask': False}) + f"  ({int((time.time() - m['t']) / 86400)} days open)")
    if d['unread']:
        n += len(d['unread'])
        print(f"== Notes for a run that has not started since ({len(d['unread'])})")
        for m in d['unread']:
            print('  ' + note_line({**m, 'kind': 'note'}) + f"  ({m['to']} last started {m['last_start'] or 'never'})")
    if d['old_comments']:
        n += len(d['old_comments'])
        print(f"== The owners' comments open for more than {COMMENT_DAYS} days ({len(d['old_comments'])})")
        for c in d['old_comments']:
            print(f"  {c['id']} ({(c['created'] or '')[:10]}, Short {c['state']}): \"{cut(c['text'], 100)}\""
                  f"\n      → fix it, then python3 tools/shots.py done {c['short']} {c['cid']} \"<what you changed>\"")
    if d['no_topic']:
        n += len(d['no_topic'])
        print(f"== Lessons with no topic ({len(d['no_topic'])}): add one to their about: line (python3 tools/memory.py topics)")
        for l in d['no_topic']:
            print(f"  {l['id']} {l['kind']:<9} {l['title']}  ({l['file']})")
    if d['unknown_about']:
        n += len(d['unknown_about'])
        print(f"== about: words that are no topic, place or animal of a Short ({len(d['unknown_about'])}): a typo, or a topic to add")
        for u in d['unknown_about']:
            print(f"  \"{u['word']}\" in {', '.join(u['lessons'])}")
    if d['empty_topics']:
        print(f"== Topics with no lesson yet ({len(d['empty_topics'])}): {', '.join(d['empty_topics'])}")
        print('  fine while nothing was learned there; a topic nobody uses for months can go')
    print(f"gaps: {n} to tidy" + (f", {len(d['empty_topics'])} empty topic(s)" if d['empty_topics'] else '') if n or d['empty_topics'] else 'gaps: none')


# ---------- main ----------
VALUED = {'short', 'title', 'why', 'topics', 'steps', 'kind', 'about', 'evidence', 'comment', 'replaces', 'file', 'run',
          'from', 'for', 'to', 'parent', 'alias', 'new_days'}
FLAGS = {'json', 'new', 'all', 'fix', 'ask'}


def parse(argv):
    args, o, i = [], {}, 0
    while i < len(argv):
        a = argv[i]
        if a.startswith('--') and a[2:] in FLAGS:
            o[a[2:]] = True
            i += 1
        elif a.startswith('--') and a[2:] in VALUED:
            if i + 1 >= len(argv):
                sys.exit(f'{a} needs a value')
            o[a[2:]] = argv[i + 1]
            i += 2
        elif a.startswith('--'):
            sys.exit(f'unknown option {a} (python3 tools/memory.py, with no arguments, lists them)')
        else:
            args.append(a)
            i += 1
    return args, o


def main(argv):
    if argv[:1] == ["check"]:   # the same-shot check lives in the graph script; one verb here, so the agent needs one entry point
        rest = argv[1:]
        if rest and not rest[0].startswith("--"):
            rest = ["--short", rest[0]] + rest[1:]
        return cat.main(["check", *rest])
    args, o = parse(argv)
    if not args:
        print(__doc__.strip())
        sys.exit(0)
    cmd, rest = args[0], args[1:]
    js = o.get('json', False)
    if cmd == 'note' and len(rest) == 2:
        J.main(['note', *rest] + [x for k in ('to', 'about') if o.get(k) for x in (f'--{k}', o[k])]
               + [f'--{k}' for k in ('fix', 'ask') if o.get(k)])
    elif cmd == 'brief':
        L.brief(rest[0] if rest else None, o.get('new_days', 2))
    elif cmd == 'retire' and len(rest) == 2:
        L.retire(*rest)
    elif cmd == 'topics' and rest[:1] == ['add'] and len(rest) == 2:
        topics_add(rest[1], o.get('parent'), o.get('alias'))
    else:
        need_graph()
        if cmd == 'recall' and rest:
            d = recall(' '.join(rest), o.get('all', False))
            emit(d, js, show_recall)
            sys.exit(0 if d['kind'] else 1)
        elif cmd == 'apply' and len(rest) == 1:
            emit(apply(rest[0], o.get('short')), js, show_apply)
        elif cmd == 'remember' and len(rest) == 1:
            remember(rest[0], o)
        elif cmd == 'why' and len(rest) == 1:
            emit(why(rest[0]), js, show_why)
        elif cmd == 'topics' and len(rest) <= 1:
            emit(topic_tree(rest[0] if rest else None), js, show_topics)
        elif cmd == 'gaps' and not rest:
            emit(gaps(), js, show_gaps)
        else:
            print(__doc__.strip())
            sys.exit(2)


if __name__ == '__main__':
    main(sys.argv[1:])
