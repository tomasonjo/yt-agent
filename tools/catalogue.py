"""catalogue.py: one graph of the Shorts, their shots, the clips they show, the owners' comments, the lessons, their
topics and the journal's notes, to answer questions that cross the files. Two kinds of data go in. What people and
the runs write stays in files: data/topics.tsv, shorts/*/{spec,plan,meta,draft,review,upload,comments}.json,
lessons/*.md and data/runs/journal.jsonl. What only machines write lives in a Relate store and nowhere else: the
footage index and what was seen in each clip, data/machine.rl, read here through tools/index.py. This script writes
both as CSV and builds a RelateDB store (tools/bin/relate, Cypher) in .cache/graph with `relate import`, rebuilt from
scratch whenever a file or data/machine.rl is newer than it (about a second), so nothing ever writes to the graph
but this script's build. To record or recall what we learned, use tools/memory.py: it asks
this graph with its own named questions, so nobody writes Cypher.

  python3 tools/catalogue.py build                  rebuild now (every question below rebuilds by itself when needed)
  python3 tools/catalogue.py video <date>           one Short shot by shot: clip and seconds, the text over it, other
                                                    Shorts that show the same seconds, the owners' comments on that clip
                                                    in any video, the lessons that name the clip or are about its subject
  python3 tools/catalogue.py check --short <date>   one line per finding: "same shot: ..." (seconds another Short shows)
                                                    and "repeat: ..." (its animal is already in another Short)
  python3 tools/catalogue.py check --spec <file> [--not <date>]   the same-seconds check for a spec that is not a Short
                                                    yet (a hook candidate): run it before rendering
  python3 tools/catalogue.py lesson K001            one lesson: what it is about, where it came from, where it applies
  python3 tools/catalogue.py clip <label>           one clip: every shot that uses it, the comments on it, its lessons
  python3 tools/catalogue.py q '<cypher>' [--json] [--param k=v]...   any read-only question (an escape hatch for
                                                    people; the runs use memory.py and the commands above)

Graph: (Short)-[:HAS]->(Shot)-[:OF {in, dur}]->(Clip)-[:AT]->(Place); (Short)-[:FEATURES]->(Animal);
  (Short)-[:AT]->(Place); (Comment)-[:ON]->(Short); (Comment)-[:ON]->(Shot) (only while that shot still shows the
  clip they commented on); (Comment)-[:OF {at_s}]->(Clip); (Lesson)-[:FOR]->(Step);
  (Lesson)-[:ABOUT]->(Topic|Animal|Place); (Lesson)-[:EVIDENCE]->(Short); (Lesson)-[:MENTIONS]->(Clip);
  (Lesson)-[:FROM]->(Comment) (its comment:, or a "<date>/c1" in from:); (Lesson)-[:SUPERSEDES]->(Lesson) (replaces:);
  (Topic)-[:IN]->(Topic) (its parent); (Animal)-[:IN]->(Topic) (an animal topic its name ends with: "blacktip reef
  shark" is in shark); (Note)-[:TO]->(Run); (Note)-[:ABOUT]->(Short|Lesson|Clip|Place|Animal) (the ids it names in
  --about or in its text; the places and animals its text names); (Note)-[:ABOUT {via}]->(Topic): a note that says
  its topics when it is written (run.py note --about) is linked to exactly those (via 'said', kept in the note's
  `said`); only a note without --about is matched by its words (via 'word'); (Note)-[:ANSWERS]->(Note) (an answer
  line and the requests it closes); (Clip)-[:TAGGED {from_s, to_s, note}]->(Tag)-[:IN]->(Topic) (what the agent saw
  in a clip, tools/index.py tag). A Note is one note, done or answer line of the journal, with fix (run.py note
  --fix: it records a fix), ask (a request: --ask, or any note --to manual) and open (a request nobody answered
  yet); a Run has last_start, the time it last started.
Locking: a build holds .cache/graph.lock alone and questions share it, so two runs never read a half-built store.
tools/shots.py imports this module and calls short_list, short_detail and comments_list; tools/memory.py calls rows.
Relate: download it from https://github.com/relatedb/relate into tools/bin/relate. It runs with --no-agent-mode
--max-rows 0 (otherwise answers are cut to 100 rows when it sees an AI agent) and --read-only for questions.
"""
import argparse, contextlib, csv, fcntl, glob, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import run as journal   # noqa: E402  (the journal's reader: data/runs/journal.jsonl, RUN_JOURNAL in tests)
import index   # noqa: E402  (the footage part of data/machine.rl)
os.environ['DO_NOT_TRACK'] = '1'
RELATE = 'tools/bin/relate'
DB, CSV_DIR, STAMP, LOCK = '.cache/graph', '.cache/graph-csv', '.cache/graph.built', '.cache/graph.lock'
LESSONS = os.environ.get('LESSONS_DIR', 'lessons')
TOPICS = 'data/topics.tsv'
OVERLAP = 0.3   # seconds two shots of one clip must share to be "the same shot" (touching ranges are not)

# ---------- the key questions (docs/graph.md quotes them) ----------
# Every other Short that shows the same seconds of the same clip as a shot of this one.
Q_SAME_SECONDS = """
MATCH (v:Short {id: $id})-[:HAS]->(s:Shot)-[a:OF]->(c:Clip)<-[b:OF]-(o:Shot)<-[:HAS]-(w:Short)
WHERE w.id <> v.id
  AND a.in < b.in + b.dur - $min AND b.in < a.in + a.dur - $min
RETURN s.n AS n, s.t_s AS t, c.label AS clip, a.in AS in, a.in + a.dur AS out,
       w.id AS other, w.state AS state, o.n AS other_n, o.t_s AS other_t, b.in AS other_in, b.in + b.dur AS other_out
ORDER BY n, other"""
# The same for shots that are not in the graph yet (a spec file): the shots come in as a JSON list parameter.
Q_SAME_SECONDS_SPEC = """
UNWIND $shots AS m
MATCH (c:Clip {label: m.clip})<-[b:OF]-(o:Shot)<-[:HAS]-(w:Short)
WHERE w.id <> $not AND m.in < b.in + b.dur - $min AND b.in < m.in + m.dur - $min
RETURN m.n AS n, m.t AS t, c.label AS clip, m.in AS in, m.in + m.dur AS out,
       w.id AS other, w.state AS state, o.n AS other_n, o.t_s AS other_t, b.in AS other_in, b.in + b.dur AS other_out
ORDER BY n, other"""
# The owners' comments on the clips this Short shows, made on any video (the cross-video memory of the shot page).
Q_CLIP_COMMENTS = """
MATCH (v:Short {id: $id})-[:HAS]->(s:Shot)-[a:OF]->(c:Clip)<-[r:OF]-(k:Comment)-[:ON]->(w:Short)
RETURN s.n AS n, c.label AS clip, k.id AS comment, w.id AS video, k.shot AS on_shot, r.at_s AS clip_s,
       a.in <= r.at_s AND r.at_s <= a.in + a.dur AS same_seconds,
       k.text AS text, k.status AS status, k.reply AS reply, k.created AS created
ORDER BY n, created"""
# The lessons for this Short: those that name one of its clips (per shot), those about its animal or place, and
# those learned from it (n = 0: the whole Short).
Q_LESSONS = """
MATCH (v:Short {id: $id})-[:HAS]->(s:Shot)-[:OF]->(c:Clip)<-[:MENTIONS]-(l:Lesson)
WHERE NOT l.retired
RETURN s.n AS n, l.id AS lesson, l.title AS title, 'names ' + c.label AS why
UNION
MATCH (v:Short {id: $id})-[:FEATURES|AT]->(x)<-[:ABOUT]-(l:Lesson)
WHERE NOT l.retired
RETURN 0 AS n, l.id AS lesson, l.title AS title, 'about ' + x.name AS why
UNION
MATCH (v:Short {id: $id})<-[:EVIDENCE]-(l:Lesson)
WHERE NOT l.retired
RETURN 0 AS n, l.id AS lesson, l.title AS title, 'learned from this Short' AS why"""
# Is it new? Other Shorts with the same animal.
Q_REPEATS = """
MATCH (v:Short {id: $id})-[:FEATURES]->(a:Animal)<-[:FEATURES]-(w:Short)
WHERE w.id <> v.id
RETURN a.name AS animal, w.id AS other, w.state AS state, w.title AS title, v.new AS new
ORDER BY other"""
Q_SHORTS = """
MATCH (v:Short)
OPTIONAL MATCH (v)-[:FEATURES]->(a:Animal)
OPTIONAL MATCH (v)-[:AT]->(p:Place)
OPTIONAL MATCH (k:Comment {status: 'open'})-[:ON]->(v)
RETURN v.id AS id, v.title AS title, v.state AS state, a.name AS animal, p.name AS place, v.video AS video,
       v.len_s AS len, count(k) AS open
ORDER BY id DESC"""
Q_SHORT = """
MATCH (v:Short {id: $id})
RETURN v.id AS id, v.title AS title, v.state AS state, v.animal AS animal, v.place AS place, v.concept AS concept,
       v.hook_type AS hook_type, v.new AS new, v.draft_notes AS draft_notes, v.review_notes AS review_notes,
       v.video AS video, v.len_s AS len, v.render AS render"""
Q_SHOTS = """
MATCH (v:Short {id: $id})-[:HAS]->(s:Shot)
OPTIONAL MATCH (s)-[:OF]->(c:Clip)
RETURN s.n AS n, s.clip AS clip, s.in AS in, s.dur AS dur, s.t_s AS t, s.text AS text, c.place AS place, c.tags AS tags
ORDER BY n"""
Q_COMMENTS = """
MATCH (k:Comment)-[:ON]->(v:Short)
WHERE $id = '' OR v.id = $id
OPTIONAL MATCH (k)-[:ON]->(s:Shot)
RETURN v.id AS short, k.cid AS id, k.shot AS shot, k.at_s AS at_s, k.text AS text, k.status AS status, k.reply AS reply,
       k.created AS created, k.frame AS frame, k.clip AS clip, k.clip_s AS clip_s, k.earlier AS earlier,
       k.current AS current, s IS NOT NULL AS shot_unchanged
ORDER BY short, created"""


# ---------- files ----------
def read_json(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def read_bytes(path):
    try:
        with open(path, 'rb') as f:
            return f.read()
    except OSError:
        return b''


def md5_file(path):
    h = hashlib.md5()
    try:
        with open(path, 'rb') as f:
            for block in iter(lambda: f.read(1 << 20), b''):
                h.update(block)
    except OSError:
        return ''
    return h.hexdigest()


def num(v):
    return float(v) if isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r'-?\d+(\.\d+)?', v)) else None


def signature(d):
    """The approval signature: md5 of spec.json + plan.json + meta.json, in that order."""
    return hashlib.md5(b''.join(read_bytes(f'{d}/{n}') for n in ('spec.json', 'plan.json', 'meta.json'))).hexdigest()


def render_sig(d):
    """What "this render" is: the video when there is one, else the spec (a comment on another render is "earlier")."""
    return md5_file(f'{d}/short.mp4') if os.path.isfile(f'{d}/short.mp4') else md5_file(f'{d}/spec.json')


def state_of(d):
    r = read_json(f'{d}/review.json')
    up = read_json(f'{d}/upload.json')
    if up is not None:   # the same states as tools/short.py state()
        published = up.get('signature') or ((r or {}).get('signature') if (r or {}).get('at', '') <= up.get('at', '') else None)
        if not published or published == signature(d):
            return 'scheduled'
        return 'approved change' if r and r.get('verdict') == 'approved' and r.get('signature') == signature(d) else 'changed after publish'

    if r:
        if r.get('verdict') == 'hold':
            return 'held'
        if r.get('verdict') == 'approved':
            return 'approved' if r.get('signature') == signature(d) else 'changed after approval'
    draft = read_json(f'{d}/draft.json')
    return 'in progress' if draft is None else 'unfinished draft' if draft.get('unfinished') else 'draft'


def spec_shots(spec):
    """A spec's shots, with when each is on screen and the text over it."""
    out, t = [], 0.0
    for n, sh in enumerate(spec.get('shots') or [], 1):
        dur = num(sh.get('dur')) or 0.0
        texts = [x.get('text', '') for x in spec.get('texts') or []
                 if (num(x.get('from')) or 0) < t + dur and (num(x.get('to')) or 0) > t]
        out.append({'n': n, 'clip': sh.get('clip', ''), 'in': num(sh.get('in')) or 0.0, 'dur': dur, 't': t,
                    'text': ' / '.join(texts), 'rotate': int(num(sh.get('rotate')) or 0)})
        t += dur
    return out


def short_dirs():
    return [d for d in sorted(glob.glob('shorts/*')) if os.path.isfile(f'{d}/spec.json')]


def lesson_files():   # README.md explains the format with an example record: not a lesson
    return [f for f in sorted(glob.glob(f'{LESSONS}/*.md')) if os.path.basename(f) != 'README.md']


def parse_lessons():
    """lessons/*.md: '### K001 · Title', a meta line 'key: value · key: value', the rule, 'Why: ...'."""
    out, seen = [], set()
    for f in lesson_files():
        with open(f, encoding='utf-8') as h:
            text = h.read()
        for blk in re.split(r'^(?=### K\d+)', text, flags=re.M):
            m = re.match(r'### (K\d+)\s*·\s*(.+?)\s*$', blk, re.M)
            if not m or m.group(1) in seen:   # the first record of an id wins
                continue
            seen.add(m.group(1))
            lines = [x for x in blk.split('\n')[1:] if x.strip()]
            meta = {}
            for part in re.split(r'\s+·\s+', lines.pop(0) if lines else ''):
                kv = re.match(r'(\w+):\s*(.*?)\s*$', part)
                if kv:
                    meta[kv.group(1).lower()] = kv.group(2)
            why = ' '.join(x[4:].strip() for x in lines if x.startswith('Why:'))
            out.append({**meta, 'id': m.group(1), 'title': m.group(2), 'file': f, 'why': why,
                        'rule': ' '.join(x for x in lines if not x.startswith('Why:'))})
    return out


# ---------- topics (data/topics.tsv: topic, parent, aliases) ----------
def load_topics(path=TOPICS):
    """{name: {'parent': p, 'aliases': [...]}} in file order. Lines starting with # and the header are skipped."""
    out = {}
    try:
        with open(path, encoding='utf-8') as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for x in lines:
        if not x.strip() or x.startswith('#'):
            continue
        name, parent, aliases = (x.split('\t') + ['', ''])[:3]
        name = name.strip().lower()
        if name and name != 'topic':
            out[name] = {'parent': parent.strip().lower(),
                         'aliases': [a.strip().lower() for a in aliases.split(',') if a.strip()]}
    return out


def topic_words(topics):
    """Every name and alias -> its topic (a name wins over an alias of another topic)."""
    idx = {a: n for n, t in topics.items() for a in t['aliases']}
    idx.update({n: n for n in topics})
    return idx


def resolve_topic(word, topics=None):
    """A topic name or alias (any case, a plural "s" allowed) -> the topic's name, or None."""
    idx = topic_words(load_topics() if topics is None else topics)
    w = re.sub(r'\s+', ' ', (word or '').strip().lower())
    return idx.get(w) or idx.get(re.sub(r'(?<!s)s$', '', w))


def topic_path(topics, name):
    """['picture', 'framing']: the topic and its parents, root first."""
    out = []
    while name and name in topics and name not in out:
        out.insert(0, name)
        name = topics[name]['parent']
    return out


def subtree(topics, name):
    """The topic and every topic under it."""
    return [n for n in topics if name in topic_path(topics, n)]


def words_rx(words):
    """One regex that finds any of these words or phrases as whole words, case-insensitive."""
    ws = sorted({w for w in words if w}, key=len, reverse=True)
    return re.compile(r'(?<![\w-])(' + '|'.join(re.escape(w) for w in ws) + r')(?![\w-])', re.I) if ws else None


# ---------- build ----------
@contextlib.contextmanager
def locked(mode):
    os.makedirs('.cache', exist_ok=True)
    with open(LOCK, 'a') as f:
        fcntl.flock(f, mode)
        yield


class Bare(str):
    """A CSV cell written without quotes (numbers, booleans)."""


def int_(v):
    v = num(v)
    return None if v is None else Bare(str(int(v)))


def b(v):
    return Bare('true' if v else 'false')


def n_(v):
    v = num(v)
    return None if v is None else Bare(repr(v))


def build():
    with locked(fcntl.LOCK_EX):
        build_locked()


def build_locked(out=sys.stdout):
    if not os.access(RELATE, os.X_OK):
        sys.exit(f'missing {RELATE}: download it from https://github.com/relatedb/relate')
    t0 = time.time()
    W = {}   # csv name -> [header, rows]

    def row(name, header, *values):
        W.setdefault(name, [header, []])[1].append(values)

    clips, places, animals, shorts, shots, comments, warn = {}, set(), set(), set(), {}, set(), []

    def place(p):
        if p and p not in places:
            places.add(p)
            row('places', 'name:ID(Place)', p)
        return p

    def animal(a):
        a = a.lower()
        if a not in animals:
            animals.add(a)
            row('animals', 'name:ID(Animal)', a)
        return a

    # clips: from the footage part of data/machine.rl (tools/index.py), the one place they live
    footage_lines = []
    if os.path.isfile(index.FOOTAGE.path):
        for r in index.clip_rows():
            clips[r['label']] = r
            row('clips', 'label:ID(Clip),path:string,place:string,date:string,time:string,dur_s:float,width:int,'
                'height:int,rotation:int,tags:string[]', r['label'], r.get('path'), r.get('place'), r.get('date'),
                r.get('time'), n_(r.get('duration_s')), int_(r.get('width')), int_(r.get('height')),
                int_(r.get('rotation')), ';'.join(r['tags']))
            if r.get('place'):
                row('clip_at', ':START_ID(Clip),:END_ID(Place)', r['label'], place(r['place']))
        footage_lines = index.tag_rows()
    else:
        warn.append(index.missing())
    # shorts, their shots and comments
    for d in short_dirs():
        sid = os.path.basename(d)
        spec, plan, meta = (read_json(f'{d}/{n}.json') or {} for n in ('spec', 'plan', 'meta'))
        ss, render = spec_shots(spec), render_sig(d)
        shorts.add(sid)
        row('shorts', 'id:ID(Short),date:string,title:string,state:string,concept:string,animal:string,place:string,'
            'hook_type:string,new:string,draft_notes:string,review_notes:string,render:string,video:boolean,len_s:float',
            sid, sid[:10], meta.get('title'), state_of(d), plan.get('concept'), plan.get('animal'), plan.get('place'),
            (plan.get('variables') or {}).get('hook_type'), plan.get('new'), (read_json(f'{d}/draft.json') or {}).get('notes'),
            (read_json(f'{d}/review.json') or {}).get('notes'), render, b(os.path.isfile(f'{d}/short.mp4')),
            n_(sum(s['dur'] for s in ss)))
        if plan.get('animal'):
            row('short_features', ':START_ID(Short),:END_ID(Animal)', sid, animal(plan['animal']))
        if plan.get('place'):
            row('short_at', ':START_ID(Short),:END_ID(Place)', sid, place(plan['place']))
        for s in ss:
            shot_id = f"{sid}#{s['n']}"
            shots[shot_id] = s
            row('shots', 'id:ID(Shot),short:string,n:int,clip:string,in:float,dur:float,t_s:float,text:string,rotate:int',
                shot_id, sid, Bare(s['n']), s['clip'], n_(s['in']), n_(s['dur']), n_(s['t']), s['text'], Bare(s['rotate']))
            row('short_has', ':START_ID(Short),:END_ID(Shot)', sid, shot_id)
            if s['clip'] in clips:
                row('shot_of', ':START_ID(Shot),:END_ID(Clip),in:float,dur:float', shot_id, s['clip'], n_(s['in']), n_(s['dur']))
            else:
                warn.append(f"{sid} shot {s['n']}: clip '{s['clip']}' is not in the footage index (data/machine.rl)")
        for c in (read_json(f'{d}/comments.json') or {}).get('comments') or []:
            kid = f"{sid}/{c.get('id')}"
            comments.add(kid)
            s = shots.get(f"{sid}#{c.get('shot')}") if c.get('shot') is not None else None
            at = num(c.get('at_s'))
            clip = c.get('clip') or (s['clip'] if s else None)
            clip_s = num(c.get('clip_s'))
            if clip_s is None and s and at is not None:
                clip_s = s['in'] + at - s['t']
            done = c.get('status') == 'done'
            row('comments', 'id:ID(Comment),cid:string,short:string,shot:int,at_s:float,text:string,status:string,'
                'reply:string,created:string,frame:string,clip:string,clip_s:float,current:boolean,earlier:boolean',
                kid, c.get('id'), sid, n_(c.get('shot')) and Bare(int(num(c['shot']))), n_(at), c.get('text'),
                c.get('status') or 'open', c.get('reply'), c.get('created'), f"{d}/{c['frame']}" if c.get('frame') else None,
                clip, n_(clip_s), b(c.get('render') == render),
                b(done and (c.get('done_render') or c.get('render')) != render))   # fixed, and rendered again since: tucked away
            row('comment_short', ':START_ID(Comment),:END_ID(Short)', kid, sid)
            if s and (clip is None or clip == s['clip']):
                row('comment_shot', ':START_ID(Comment),:END_ID(Shot)', kid, f"{sid}#{s['n']}")
            if clip in clips:
                row('comment_clip', ':START_ID(Comment),:END_ID(Clip),at_s:float', kid, clip, n_(clip_s))
    # topics: the tree, and the animal topics each animal is in ("blacktip reef shark" is in shark)
    topics = load_topics()
    for name, t in topics.items():
        row('topics', 'name:ID(Topic),parent:string,aliases:string[],path:string',
            name, t['parent'], ';'.join(t['aliases']), ' > '.join(topic_path(topics, name)))
        if t['parent'] in topics:
            row('topic_in', ':START_ID(Topic),:END_ID(Topic)', name, t['parent'])
        elif t['parent']:
            warn.append(f"data/topics.tsv: {name}'s parent '{t['parent']}' is not a topic")
    animal_topics = {n for n in subtree(topics, 'animal')} - {'animal'} if 'animal' in topics else set()

    def animal_in(a):
        for n in sorted(animal_topics):
            if any(a == w or re.search(rf'\b{re.escape(w)}$', a) for w in [n, *topics[n]['aliases']]):
                row('animal_in', ':START_ID(Animal),:END_ID(Topic)', a, n)

    for a in sorted(animals):
        animal_in(a)

    # what the agent saw in each clip (tools/index.py tag): (Clip)-[:TAGGED {from_s, to_s, note}]->(Tag)-[:IN]->(Topic)
    tags_seen = set()

    def tag(t):
        t = re.sub(r'\s+', ' ', t.strip().lower())
        if t not in tags_seen:
            tags_seen.add(t)
            row('tags', 'name:ID(Tag)', t)
            tp = t if t in topics else resolve_topic(t, topics)
            ins = {tp} if tp else set()
            ins |= {n for n in animal_topics if any(t == w or re.search(rf'\b{re.escape(w)}$', t) for w in [n, *topics[n]['aliases']])}
            for n in sorted(ins):
                row('tag_in', ':START_ID(Tag),:END_ID(Topic)', t, n)
        return t

    for r in footage_lines:
        if r['label'] in clips and r.get('tag'):
            row('clip_tagged', ':START_ID(Clip),:END_ID(Tag),from_s:float,to_s:float,note:string',
                r['label'], tag(r['tag']), n_(r.get('from_s') or 0), n_(r.get('to_s') or clips[r['label']].get('duration_s')),
                r.get('note'))

    def animal(a):   # an animal first named by a lesson: also file it under its animal topic
        a = a.lower()
        if a not in animals:
            animals.add(a)
            row('animals', 'name:ID(Animal)', a)
            animal_in(a)
        return a

    # lessons
    by_lower, steps = {p.lower(): p for p in places}, set()
    ls = parse_lessons()
    ids = {l['id'] for l in ls}
    for l in ls:
        lid = l['id']
        row('lessons', 'id:ID(Lesson),title:string,rule:string,why:string,for:string,steps:string,kind:string,date:string,'
            'from:string,about:string,file:string,retired:boolean,retired_why:string,replaces:string,comment:string',
            lid, *(l.get(k) for k in ('title', 'rule', 'why', 'for', 'steps', 'kind', 'date', 'from', 'about', 'file')),
            b('retired' in l), l.get('retired'), l.get('replaces'), l.get('comment'))
        for st in filter(None, (x.strip() for x in (l.get('steps') or '').split(','))):
            if st not in steps:
                steps.add(st)
                row('steps', 'name:ID(Step)', st)
            row('lesson_for', ':START_ID(Lesson),:END_ID(Step)', lid, st)
        for t in filter(None, (x.strip() for x in (l.get('about') or '').split(','))):
            if t.lower() in by_lower:
                row('lesson_about_place', ':START_ID(Lesson),:END_ID(Place)', lid, by_lower[t.lower()])
                continue
            topic = resolve_topic(t, topics)
            if topic:
                row('lesson_about_topic', ':START_ID(Lesson),:END_ID(Topic)', lid, topic)
                if topic not in animal_topics:
                    continue
            w = re.sub(r'(?<!s)s$', '', t.lower())   # "sharks" -> "shark"; a word matches every animal it ends
            hits = [a for a in sorted(animals) if a == w or re.search(rf'\b{re.escape(w)}$', a)]
            if not hits and not topic:   # an animal no Short shows yet (or a word that should be a topic: memory.py gaps)
                hits = [animal(w)]
            for a in hits:
                row('lesson_about_animal', ':START_ID(Lesson),:END_ID(Animal)', lid, a)
        for e in dict.fromkeys(re.findall(r'\d{4}-\d\d-\d\d(?:-\d+)?', l.get('evidence') or '')):
            if e in shorts:
                row('lesson_evidence', ':START_ID(Lesson),:END_ID(Short)', lid, e)
        for c in dict.fromkeys(re.findall(r'\b(C\d{4})\b', ' '.join((l['title'], l['rule'], l['why'])))):
            if c in clips:
                row('lesson_mentions', ':START_ID(Lesson),:END_ID(Clip)', lid, c)
        for k in dict.fromkeys(re.findall(r'\d{4}-\d\d-\d\d(?:-\d+)?/c\d+', f"{l.get('comment') or ''} {l.get('from') or ''}")):
            if k in comments:
                row('lesson_from', ':START_ID(Lesson),:END_ID(Comment)', lid, k)
            elif not l.get('retired'):   # a retired lesson may point at a Short that was removed since
                warn.append(f'{lid}: comment {k} is not in any shorts/<date>/comments.json')
        for o in dict.fromkeys(re.findall(r'K\d+', (l.get('replaces') or '').upper())):
            if o in ids and o != lid:
                row('lesson_supersedes', ':START_ID(Lesson),:END_ID(Lesson)', lid, o)
            else:
                warn.append(f'{lid}: replaces {o}, which is not a lesson')
    # the journal: one Note per note, done or answer line (its id is run.py's: N and the line number); a Run per run
    # name, with the time it last started. A note can say what it is about when it is written (run.py note --about):
    # its topic links are then exactly those, nothing guessed from its words; that it records a fix (--fix); and that
    # it is a request (--ask, or any note --to manual), open until an answer line names its id. The rule is run.py's.
    runs = {r: {'last_start': 0, 'last_start_at': None, 'last_done_at': None} for r in journal.RUNS}
    notes, jl = [], journal.entries()
    still_open = {e['id'] for e in journal.open_asks(jl)}
    for e in jl:
        r = e.get('run') or ''
        runs.setdefault(r, {'last_start': 0, 'last_start_at': None, 'last_done_at': None})
        if e.get('kind') == 'start':
            runs[r].update(last_start=int(e.get('t') or 0), last_start_at=e.get('at'))
        elif e.get('kind') in ('note', 'done', 'answer'):
            if e.get('kind') == 'done':
                runs[r]['last_done_at'] = e.get('at')
            notes.append((e['id'], e))
    note_ids = {nid for nid, _ in notes}
    for r, v in runs.items():
        row('runs', 'name:ID(Run),last_start:int,last_start_at:string,last_done_at:string',
            r, Bare(v['last_start']), v['last_start_at'], v['last_done_at'])
    topic_rx = words_rx([w for n, t in topics.items() for w in (n, *t['aliases'])])
    names_rx = words_rx(list(places) + list(animals))
    for nid, e in notes:
        text = e.get('text') or ''
        said = [x for x in e.get('about') or [] if isinstance(x, str)]
        said_topics = [t for t in (resolve_topic(x, topics) for x in said if not journal.ID.fullmatch(x)) if t]
        row('notes', 'id:ID(Note),seq:int,run:string,kind:string,status:string,at:string,t:int,text:string,to:string,'
            'ask:boolean,fix:boolean,open:boolean,said:string,re:string',
            nid, Bare(int(nid[1:])), e.get('run'), e.get('kind'), e.get('status'), e.get('at'), Bare(int(e.get('t') or 0)),
            text, e.get('to'), b(journal.is_ask(e)), b(e.get('fix')), b(nid in still_open), ', '.join(said),
            ', '.join(e.get('re') or []) if e.get('kind') == 'answer' else None)
        if e.get('to') in runs:
            row('note_to', ':START_ID(Note),:END_ID(Run)', nid, e['to'])
        if e.get('kind') == 'answer':
            for a in dict.fromkeys(e.get('re') or []):
                if a in note_ids:
                    row('note_answers', ':START_ID(Note),:END_ID(Note)', nid, a)
        if said:   # the ids it names in --about link like the ids in its text
            text = ' '.join(said) + ' ' + text
        for d in dict.fromkeys(re.findall(r'(?<![\w-])(\d{4}-\d\d-\d\d(?:-\d+)?)(?![\w-])', text)):
            if d in shorts:
                row('note_about_short', ':START_ID(Note),:END_ID(Short)', nid, d)
        for k in dict.fromkeys(re.findall(r'\bK\d+\b', text)):
            if k in ids:
                row('note_about_lesson', ':START_ID(Note),:END_ID(Lesson)', nid, k)
        for c in dict.fromkeys(re.findall(r'[\w-]+', text)):
            if c in clips:
                row('note_about_clip', ':START_ID(Note),:END_ID(Clip)', nid, c)
        if said_topics:   # it said its topics: exactly those
            for t in dict.fromkeys(said_topics):
                row('note_about_topic', ':START_ID(Note),:END_ID(Topic),via:string', nid, t, 'said')
        else:             # it did not: every topic, or alias of one, its words name
            for t in dict.fromkeys(resolve_topic(m, topics) for m in (topic_rx.findall(text) if topic_rx else [])):
                row('note_about_topic', ':START_ID(Note),:END_ID(Topic),via:string', nid, t, 'word')
        for m in dict.fromkeys(x.lower() for x in (names_rx.findall(text) if names_rx else [])):
            if m in by_lower:
                row('note_about_place', ':START_ID(Note),:END_ID(Place)', nid, by_lower[m])
            elif m in animals:
                row('note_about_animal', ':START_ID(Note),:END_ID(Animal)', nid, m)
    # write the CSVs and import them into a new store, then swap it in
    shutil.rmtree(CSV_DIR, ignore_errors=True)
    os.makedirs(CSV_DIR)
    for name, (header, rows_) in W.items():
        with open(f'{CSV_DIR}/{name}.csv', 'w', encoding='utf-8', newline='') as f:
            f.write(header + '\n')
            for r in rows_:
                f.write(','.join('' if v is None else str(v) if isinstance(v, Bare)
                                 else '"' + re.sub(r'[\r\n]+', ' ', str(v)).replace('"', '""') + '"' for v in r) + '\n')
    nodes = [('Tag', 'tags'), ('Clip', 'clips'), ('Place', 'places'), ('Animal', 'animals'), ('Short', 'shorts'), ('Shot', 'shots'),
             ('Comment', 'comments'), ('Lesson', 'lessons'), ('Step', 'steps'), ('Topic', 'topics'), ('Run', 'runs'),
             ('Note', 'notes')]
    rels = [('AT', 'clip_at'), ('AT', 'short_at'), ('FEATURES', 'short_features'), ('HAS', 'short_has'), ('OF', 'shot_of'),
            ('OF', 'comment_clip'), ('ON', 'comment_short'), ('ON', 'comment_shot'), ('FOR', 'lesson_for'),
            ('ABOUT', 'lesson_about_place'), ('ABOUT', 'lesson_about_animal'), ('EVIDENCE', 'lesson_evidence'),
            ('MENTIONS', 'lesson_mentions'), ('FROM', 'lesson_from'), ('ABOUT', 'lesson_about_topic'),
            ('SUPERSEDES', 'lesson_supersedes'), ('IN', 'topic_in'), ('IN', 'animal_in'), ('TO', 'note_to'),
            ('ANSWERS', 'note_answers'),
            ('ABOUT', 'note_about_short'), ('ABOUT', 'note_about_lesson'), ('ABOUT', 'note_about_clip'),
            ('ABOUT', 'note_about_topic'), ('ABOUT', 'note_about_place'), ('ABOUT', 'note_about_animal'),
            ('TAGGED', 'clip_tagged'), ('IN', 'tag_in')]
    args = [x for lab, f in nodes if f in W for x in ('--nodes', f'{lab}={CSV_DIR}/{f}.csv')]
    # one --relationships per file: the files of one group must share a header
    args += [x for typ, f in rels if f in W for x in ('--relationships', f'{typ}={CSV_DIR}/{f}.csv')]
    shutil.rmtree(DB + '.new', ignore_errors=True)
    p = subprocess.run([RELATE, 'import', '-d', DB + '.new', *args, '--json', '--max-rows', '20'], capture_output=True, text=True)
    if p.returncode:
        sys.exit(f'relate import FAILED:\n{p.stdout}{p.stderr}')
    shutil.rmtree(DB, ignore_errors=True)
    os.rename(DB + '.new', DB)
    open(STAMP, 'w').close()
    os.utime(STAMP, (t0, t0))   # the time the build started: a file saved during the build counts as newer
    nn = sum(len(W[f][1]) for _, f in nodes if f in W)
    nr = sum(len(W[f][1]) for _, f in rels if f in W)
    print(f'graph built: {nn} things, {nr} links in {time.time() - t0:.1f} s -> {DB}', file=out)
    for w in warn:
        print(f'warn: {w}', file=out)


# ---------- questions ----------
def stale():
    if not (os.path.isfile(STAMP) and os.path.isdir(DB)):
        return 'no graph yet'
    t = os.stat(STAMP).st_mtime
    files = [str(index.FOOTAGE.path), TOPICS, str(journal.JOURNAL), 'tools/catalogue.py', *lesson_files()]
    files += [f'{d}/{n}' for d in glob.glob('shorts/*') for n in
              ('spec.json', 'plan.json', 'meta.json', 'draft.json', 'review.json', 'upload.json', 'comments.json', 'short.mp4')]
    for f in files:
        if os.path.isfile(f) and os.stat(f).st_mtime > t:
            return f'{f} is newer'
    try:
        with open(f'{CSV_DIR}/shorts.csv', encoding='utf-8') as f:
            built = sum(1 for _ in csv.reader(f)) - 1
    except OSError:
        built = 0
    return 'a Short folder was added or removed' if built != len(short_dirs()) else ''


def fresh():
    if not stale():
        return
    with locked(fcntl.LOCK_EX):
        if stale():   # another run may have just built it
            build_locked(out=sys.stderr)


def relate_run(q, mode='jsonl', **params):
    """One read-only question. A plain parameter goes as --param, a list or dict as a JSON file (--fetch-params)."""
    fresh()
    args, tmp = [], []
    for k, v in sorted(params.items()):
        if isinstance(v, (list, dict)):
            fd, f = tempfile.mkstemp(prefix=f'param-{k}-', suffix='.json', dir='.cache')
            with os.fdopen(fd, 'w') as h:
                json.dump(v, h)
            tmp.append(f)
            args += ['--fetch-params', f'{k}={f}']
        else:
            args += ['--param', f'{k}={json.dumps(v)}']
    try:
        with locked(fcntl.LOCK_SH):
            p = subprocess.run([RELATE, '-d', DB, '--read-only', '--no-agent-mode', '--max-rows', '0', '--mode', mode, *args, q],
                               capture_output=True, text=True)
    finally:
        for f in tmp:
            os.unlink(f)
    if p.returncode:
        raise RuntimeError(f'relate failed (exit {p.returncode}):\n{p.stdout}{p.stderr}')
    return p.stdout


def rows(q, **params):
    return [json.loads(x) for x in relate_run(q, 'jsonl', **params).splitlines() if x.strip()]


# ---------- the clips of a tag (tools/index.py fresh, tools/memory.py recall) ----------
# Every clip with one of these tags, with the tagged seconds.
Q_TAGGED = """
MATCH (c:Clip)-[t:TAGGED]->(g:Tag)
WHERE g.name IN $tags AND ($place = '' OR toLower(c.place) = toLower($place))
RETURN c.label AS label, c.place AS place, c.date AS date, c.time AS time, c.dur_s AS dur, c.path AS path,
       g.name AS tag, t.from_s AS from_s, t.to_s AS to_s, t.note AS note
ORDER BY label, from_s"""
# The tags filed under these topics (a topic's subtopics included by the caller).
Q_TAGS_IN = """
MATCH (g:Tag)-[:IN]->(t:Topic) WHERE t.name IN $topics
RETURN DISTINCT g.name AS name"""
# The shots that use these clips.
Q_CLIP_USE = """
MATCH (c:Clip)<-[r:OF]-(s:Shot)<-[:HAS]-(v:Short) WHERE c.label IN $labels
RETURN c.label AS label, v.id AS short, v.state AS state, s.n AS n, r.in AS in, r.dur AS dur
ORDER BY label, short, n"""


def tag_names(word):
    """The tags a word stands for: a topic -> every tag filed under it or its subtopics; else the tag itself and the
    tags that end with it ("shark" -> "blacktip reef shark")."""
    topics = load_topics()
    w = re.sub(r'\s+', ' ', (word or '').strip().lower())
    tp = resolve_topic(w, topics)
    names = {w}
    if tp:
        names |= {r['name'] for r in rows(Q_TAGS_IN, topics=subtree(topics, tp))} | {tp}
    names |= {r['name'] for r in rows('MATCH (g:Tag) RETURN g.name AS name') if re.search(rf'\b{re.escape(w)}$', r['name'])}
    return sorted(names)


def fresh_clips(word, place=''):
    """{'tags': [...], 'clips': [{label, place, date, dur, path, segments: [{tag, from_s, to_s, note}], used: [...]}]},
    the clips no Short has used first, then the least used, then by date."""
    tags = tag_names(word)
    by = {}
    for r in rows(Q_TAGGED, tags=tags, place=place or ''):
        c = by.setdefault(r['label'], {k: r[k] for k in ('label', 'place', 'date', 'time', 'dur', 'path')} | {'segments': [], 'used': []})
        c['segments'].append({'tag': r['tag'], 'from_s': r['from_s'] or 0, 'to_s': r['to_s'] or 0, 'note': r['note'] or ''})
    for u in rows(Q_CLIP_USE, labels=list(by)) if by else []:
        by[u['label']]['used'].append(u)
    out = sorted(by.values(), key=lambda c: (len(c['used']), c['date'] or '', c['time'] or '', c['label']))
    return {'tags': tags, 'clips': out}


# what the shot page and `video` show
def short_list():
    return rows(Q_SHORTS)


def comments_list(sid=''):
    return rows(Q_COMMENTS, id=sid)


def short_detail(sid):
    head = rows(Q_SHORT, id=sid)
    if not head:
        return None
    shots = rows(Q_SHOTS, id=sid)
    by = {s['n']: s for s in shots}
    for s in shots:
        s.update(also=[], clip_comments=[], lessons=[])
    for r in rows(Q_SAME_SECONDS, id=sid, min=OVERLAP):
        by[r['n']]['also'].append(r)
    for r in rows(Q_CLIP_COMMENTS, id=sid):
        if not (r['video'] == sid and r['on_shot'] == r['n']):   # its own comments on this shot are listed anyway
            by[r['n']]['clip_comments'].append(r)
    about = {}
    for r in rows(Q_LESSONS, id=sid):
        if r['n']:
            by[r['n']]['lessons'].append(r)
        else:   # one line per lesson: "about blacktip reef shark, about Moorea"
            about.setdefault(r['lesson'], {**r, 'why': []})['why'].append(r['why'])
    about = [{**l, 'why': ', '.join(sorted(l['why']))} for l in sorted(about.values(), key=lambda l: l['lesson'])]
    return {'short': head[0], 'shots': shots, 'lessons': about, 'comments': comments_list(sid)}


# ---------- commands ----------
def r1(v):
    return f'{v or 0:.1f}'


def cut(s, n):
    s = s or ''
    return s if len(s) <= n else s[:n - 1] + '…'


def opening(t):
    return t is not None and t < 2.5   # a shot that starts in the first 2.5 s is (part of) the hook


def video_cmd(sid):
    d = short_detail(sid)
    if not d:
        sys.exit(f'catalogue: no Short {sid}')
    v = d['short']
    print(f"Short {v['id']} \"{v['title'] or ''}\"")
    print('  ' + ' · '.join(x for x in (v['state'], v['animal'], v['place'], v['concept'] and f"concept {v['concept']}",
                                         v['hook_type'] and f"hook {v['hook_type']}", f"{r1(v['len'])} s",
                                         'rendered' if v['video'] else 'no video yet') if x))
    for k, label in (('new', 'new'), ('draft_notes', 'draft notes'), ('review_notes', 'review notes')):
        if v[k]:
            print(f'  {label}: {v[k]}')
    print(f"\n{len(d['shots'])} shots:")
    for s in d['shots']:
        print(f"  {s['n']}  {r1(s['t'])}-{r1(s['t'] + s['dur'])} s  {s['clip']} @ {r1(s['in'])}-{r1(s['in'] + s['dur'])} s"
              + (f" ({s['place']})" if s['place'] else ''))
        if s['text']:
            print(f"     text: \"{s['text']}\"")
        for a in s['also']:
            print(f"     same seconds also in: Short {a['other']} shot {a['other_n']} ({r1(a['other_in'])}-{r1(a['other_out'])} s, "
                  f"{a['state']}){', its opening' if opening(a['other_t']) else ''}")
        for k in s['clip_comments']:
            print(f"     owners on this clip: {k['comment']} (Short {k['video']}"
                  + (f" shot {k['on_shot']}" if k['on_shot'] is not None else '') + f", clip {r1(k['clip_s'])} s"
                  + (', inside this shot' if k['same_seconds'] else '') + f"): \"{cut(k['text'], 120)}\""
                  + (f" [done: {cut(k['reply'], 80)}]" if k['status'] == 'done' else ' [open]'))
        for l in s['lessons']:
            print(f"     lesson {l['lesson']} ({l['why']}): {l['title']}")
    if d['comments']:
        print(f"\nThe owners' comments on this Short, {len(d['comments'])}:")
        for k in d['comments']:
            print(f"  {k['id']} [{k['status']}{', earlier version' if k['earlier'] else ''}] "
                  + (f"shot {k['shot']}" if k['shot'] is not None else 'the whole Short')
                  + (f" at {r1(k['at_s'])} s" if k['at_s'] is not None else '') + f": \"{cut(k['text'], 140)}\""
                  + (f"\n      reply: {k['reply']}" if k['reply'] else ''))
    if d['lessons']:
        print('\nLessons about what it shows:')
        for l in d['lessons']:
            print(f"  {l['lesson']} ({l['why']}): {l['title']}")


def same_line(m, mine):
    return (f"same shot: {m['clip']} {r1(m['in'])}-{r1(m['out'])} s also in {m['other']} shot {m['other_n']}"
            f"{', its opening' if opening(m['other_t']) else ''} ({r1(m['other_in'])}-{r1(m['other_out'])} s, {m['state']})"
            + (f"; {mine} shot {m['n']} is the opening" if opening(m['t']) else f" ({mine} shot {m['n']})"))


def check_cmd(a):
    if not os.path.isfile(index.FOOTAGE.path):   # with no clips every check would pass: say so instead
        sys.exit(f'catalogue: {index.missing()}')
    if a.short:
        sid = a.short.removeprefix('shorts/').rstrip('/')
        if not os.path.isfile(f'shorts/{sid}/spec.json'):
            sys.exit(f'catalogue: no Short {sid}')
        hits = rows(Q_SAME_SECONDS, id=sid, min=OVERLAP)
        for m in hits:
            print(same_line(m, "this Short's"))
        if not hits:
            print('no same shot: no seconds of it are in another Short')
        for r in rows(Q_REPEATS, id=sid):
            print(f"repeat: {r['animal']} already in {r['other']} ({r['state']})"
                  + (f"; new: {r['new']}" if r['new'] else '; plan.json has no "new"'))
    else:
        spec = read_json(a.spec)
        if spec is None:
            sys.exit(f'catalogue: cannot read {a.spec}')
        m = re.search(r'shorts/([^/]+)/', os.path.abspath(a.spec))
        not_ = a.not_ if a.not_ is not None else (m.group(1) if m else '')
        mine = [{k: s[k] for k in ('n', 't', 'clip', 'in', 'dur')} for s in spec_shots(spec)]
        hits = rows(Q_SAME_SECONDS_SPEC, shots=mine, **{'not': not_}, min=OVERLAP)
        for h in hits:
            print(same_line(h, "the spec's"))
        if not hits:
            print('no same shot: no seconds of it are in a Short')


def lesson_cmd(ids):
    for kid in (i.upper() for i in ids):
        r = rows("""MATCH (l:Lesson {id: $id}) RETURN l.title AS title, l.rule AS rule, l.why AS why, l.kind AS kind,
                    l.date AS date, l.for AS for, l.steps AS steps, l.from AS from, l.file AS file, l.retired AS retired""", id=kid)
        if not r:
            print(f'{kid}: no such lesson\n')
            continue
        l = r[0]
        print(f"{kid} · {l['title']}{' (RETIRED)' if l['retired'] else ''}")
        print('  ' + ' · '.join(x for x in (l['kind'], l['date'], l['for'] and f"for {l['for']}", l['steps'] and f"steps {l['steps']}", l['file']) if x))
        print(f"  {l['rule']}")
        if l['why']:
            print(f"  Why: {l['why']}")
        if l['from']:
            print(f"  from: {l['from']}")
        ab = rows('MATCH (l:Lesson {id: $id})-[:ABOUT]->(x) RETURN labels(x)[0] AS k, x.name AS name ORDER BY k, name', id=kid)
        if ab:
            print('About: ' + ', '.join(f"{x['k'].lower()} {x['name']}" for x in ab))
        for v in rows('MATCH (l:Lesson {id: $id})-[:EVIDENCE]->(v:Short) RETURN v.id AS id, v.state AS state ORDER BY id', id=kid):
            print(f"Learned from: Short {v['id']} ({v['state']})")
        for k in rows('MATCH (l:Lesson {id: $id})-[:FROM]->(k:Comment) RETURN k.id AS id, k.text AS text', id=kid):
            print(f"Learned from the owners: {k['id']}: \"{k['text']}\"")
        for c in rows("""MATCH (l:Lesson {id: $id})-[:MENTIONS]->(c:Clip) OPTIONAL MATCH (c)<-[:OF]-(s:Shot)
                         RETURN c.label AS clip, collect(s.id) AS shots ORDER BY clip""", id=kid):
            print(f"Names clip {c['clip']}: " + ('used in ' + ', '.join(sorted(c['shots'])) if c['shots'] else 'in no Short yet'))
        ap = rows("""MATCH (l:Lesson {id: $id})-[:ABOUT]->(x)<-[:FEATURES|AT]-(v:Short) WHERE v.state <> 'scheduled'
                     RETURN v.id AS id, v.state AS state, collect(x.name) AS why ORDER BY id""", id=kid)
        print('Applies to Shorts not scheduled yet: '
              + (', '.join(f"{v['id']} ({v['state']}; {', '.join(v['why'])})" for v in ap) if ap else 'none by animal or place') + '\n')


def clip_cmd(labels):
    for lb in labels:
        r = rows('MATCH (c:Clip {label: $id}) RETURN c.place AS place, c.date AS date, c.dur_s AS dur, c.tags AS tags, c.path AS path', id=lb)
        if not r:
            print(f'{lb}: not in the footage index (python3 tools/index.py list)\n')
            continue
        c = r[0]
        print(f"Clip {lb} · {c['place']} · {c['date']} · {c['dur']} s · {', '.join(c['tags'] or [])} · {c['path']}")
        seen = rows("""MATCH (c:Clip {label: $id})-[t:TAGGED]->(g:Tag)
                       RETURN g.name AS tag, t.from_s AS a, t.to_s AS b, t.note AS note ORDER BY a, tag""", id=lb)
        if seen:
            print('Seen in it (tools/index.py tag):')
            for x in seen:
                print(f"  {r1(x['a'])}-{r1(x['b'])} s {x['tag']}" + (f": {x['note']}" if x['note'] else ''))
        used = rows("""MATCH (c:Clip {label: $id})<-[r:OF]-(s:Shot)<-[:HAS]-(v:Short)
                       RETURN v.id AS v, v.state AS state, s.n AS n, r.in AS in, r.dur AS dur, s.t_s AS t, s.text AS text
                       ORDER BY v, n""", id=lb)
        print(f'Used in {len(used)} shots:' + ('' if used else '\n  (none)'))
        for u in used:
            print(f"  Short {u['v']} ({u['state']}) shot {u['n']} @ {r1(u['in'])}-{r1(u['in'] + u['dur'])} s"
                  + (', the opening' if opening(u['t']) else '') + (f": \"{cut(u['text'], 70)}\"" if u['text'] else ''))
        ks = rows("""MATCH (c:Clip {label: $id})<-[r:OF]-(k:Comment)
                     RETURN k.id AS id, k.status AS status, r.at_s AS at, k.text AS text ORDER BY id""", id=lb)
        if ks:
            print('The owners on it:')
            for k in ks:
                print(f"  {k['id']} [{k['status']}] at {r1(k['at'])} s of the clip: \"{cut(k['text'], 120)}\"")
        ls = rows('MATCH (c:Clip {label: $id})<-[:MENTIONS]-(l:Lesson) WHERE NOT l.retired RETURN l.id AS id, l.title AS title ORDER BY id', id=lb)
        if ls:
            print('Lessons that name it:')
            for l in ls:
                print(f"  {l['id']} {l['title']}")
        print()


def main(argv):
    if not argv or argv[0] not in ('build', 'video', 'check', 'lesson', 'clip', 'q'):
        print(__doc__)
        sys.exit(2 if argv else 0)
    cmd, rest = argv[0], argv[1:]
    if cmd == 'build':
        build()
    elif cmd == 'video':
        if not rest:
            sys.exit('usage: python3 tools/catalogue.py video <date>')
        video_cmd(rest[0])
    elif cmd == 'check':
        ap = argparse.ArgumentParser(prog='catalogue.py check')
        g = ap.add_mutually_exclusive_group(required=True)
        g.add_argument('--short')
        g.add_argument('--spec')
        ap.add_argument('--not', dest='not_')
        check_cmd(ap.parse_args(rest))
    elif cmd == 'lesson':
        lesson_cmd(rest or sys.exit('usage: python3 tools/catalogue.py lesson K001 [K002 ...]'))
    elif cmd == 'clip':
        clip_cmd(rest or sys.exit('usage: python3 tools/catalogue.py clip <label> [...]   (e.g. C0004)'))
    elif cmd == 'q':
        ap = argparse.ArgumentParser(prog='catalogue.py q')
        ap.add_argument('cypher')
        ap.add_argument('--json', action='store_true')
        ap.add_argument('--param', action='append', default=[], help='k=v (v is read as JSON when it parses, else a string)')
        a = ap.parse_args(rest)
        params = {}
        for kv in a.param:
            k, _, v = kv.partition('=')
            try:
                params[k] = json.loads(v)
            except ValueError:
                params[k] = v
        print(relate_run(a.cypher, 'json' if a.json else 'table', **params), end='')


if __name__ == '__main__':
    main(sys.argv[1:])
