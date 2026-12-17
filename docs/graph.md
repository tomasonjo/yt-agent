# The graph: shots, clips, comments, lessons and the memory in one place

Most of what the agent knows lives in plain files: one folder per Short, one record per lesson, one line per journal
note. That is the right place to *keep* what people and the agent write: files diff, merge, and survive any tool.
What only machines write, the footage index and YouTube's numbers, lives in one Relate store instead (below). Neither is
the place to *ask* questions that cross them:

- Does this hook show seconds of footage that another Short already showed?
- The owners commented on a clip last week, on another Short. Does this Short use the same clip?
- Which lessons name this clip, or are about this animal or this place?
- What do we know about cropping, from the lessons, the owners' comments and last week's notes, all at once?

Each of these is a join across three or four kinds of files. `tools/catalogue.py` answers them with a small graph
database, [RelateDB](https://github.com/relatedb/relate) (Cypher, a single binary in `tools/bin/relate`), and the shot
review page (`tools/shots.py`) shows the answers next to every shot. The agent's memory, `tools/memory.py`, asks the
same graph what a run should read and what we know, so no run ever writes Cypher (see [The memory](#the-memory)).

## Two kinds of data

Files where people need to read and diff; Relate where only machines write; no second copy. Two Relate databases in
all: one permanent store, `data/machine.rl`, for what cannot be made again, and one transient graph, `.cache/graph`,
made again from everything.

| written by | what | kept in | written through |
|---|---|---|---|
| people and the agent | lessons, `shorts/<date>/*.json` (plan, spec, meta, draft, review, upload, comments), the journal, topics, concepts, facts, the playbook, the briefs | plain files | the scripts that own them (`memory.py`, `short.py`, `run.py`, `shots.py`) or the agent's own editor |
| machines only | the footage index: one `Clip` per video file, and what was seen in which seconds (`TAGGED`) | `data/machine.rl`, its footage part | `tools/index.py` (`init`, `scan`, `tag`, `untag`, `remove`) |
| machines only | our Shorts' YouTube numbers: one `Reading` per video per check date, linked to its `Video` | `data/machine.rl`, its YouTube part | `tools/yt.py stats` |

The machine data has no file copy: nobody reads 5,000 clip rows or a column of view counts by hand, and a TSV beside
the store would be a second thing to keep in sync. Every reader asks the script that owns its part
(`index.py rows clips|tags`, `index.py list`, `yt.py views <id>`, `yt.py stats --show`) or the store itself in
Cypher. The two parts share no label. A write (`tools/store.py`) takes an exclusive lock, reads every part, changes
one, builds the new store aside with `relate import`, reads it back and compares every row of every part, copies the
old one to `data/machine-backup.rl` (one backup) and renames the new one into place, so a failed write leaves the
store as it was, and a write of the numbers can never drop a clip. The examples ship as CSV in
`data/examples/`; `python3 tools/index.py init` loads them.

The history is what the YouTube part adds: each check is a new reading, so how a Short grew from 24 h to 72 h to a week
is a query (`yt.py views <id>` prints it), not a pile of dated TSVs.

## The graph is rebuilt from the files and the permanent store

Nothing writes to the graph but `catalogue.py build`. It reads the files and the clips and their tags from
`data/machine.rl` (through `index.py`), writes one CSV per kind of node and link, and runs `relate import` into a new
store, which then replaces the old one. Every question first compares the store's build time with what it reads
(`data/machine.rl`, `data/topics.tsv`, `shorts/*/*.json`, `shorts/*/short.mp4`, `lessons/*.md`,
`data/runs/journal.jsonl`, and `catalogue.py` itself); when one is newer, it rebuilds first. With these examples a
build takes about 0.1 s, and a few seconds for thousands of clips.

That keeps the design simple:

- A run, a person or the shot page edits a file, or a script writes `data/machine.rl`. No sync code, no migrations: delete `.cache/graph` and it comes back.
- A build holds `.cache/graph.lock` alone; questions share it. Two runs at once never read a half-built store.
- Questions open the store `--read-only`, with `--no-agent-mode --max-rows 0` (without it, Relate cuts answers to 100
  rows when it detects an AI agent).

## The model

| node | from | key properties |
|---|---|---|
| `Short` | `shorts/<date>/` (spec, plan, meta, draft, review, upload) | `id` (the date), `title`, `state`, `animal`, `place`, `new`, `draft_notes`, `review_notes`, `render`, `video` |
| `Shot` | one entry of `spec.json` → `shots` | `id` `<date>#<n>`, `n`, `clip`, `in`, `dur`, `t_s` (when it is on screen), `text` (the lines over it) |
| `Clip` | one `Clip` of `data/machine.rl` (`tools/index.py scan`) | `label`, `path`, `place`, `date`, `time`, `dur_s`, `width`, `height`, `rotation`, `tags` (the names it is tagged with) |
| `Tag` | a tag in `data/machine.rl` (`tools/index.py tag`) | `name`: a topic (`people`, `shark`), or an animal's own name (`stingray`, `grey reef shark`) |
| `Place`, `Animal` | clips, plans, lessons' `about:` | `name` |
| `Comment` | one entry of `shorts/<date>/comments.json` | `id` `<date>/<cid>`, `shot`, `at_s`, `text`, `status`, `reply`, `frame`, `clip`, `clip_s`, `current`, `earlier` |
| `Lesson` | one record in `lessons/*.md` | `id`, `title`, `rule`, `why`, `kind`, `date`, `retired`, `retired_why`, `replaces`, `comment` |
| `Step` | a lesson's `steps:` | `name` |
| `Topic` | one row of `data/topics.tsv` | `name`, `parent`, `aliases`, `path` (`picture > framing`) |
| `Note` | one `note`, `done` or `answer` line of `data/runs/journal.jsonl` | `id` (`N` + its line number, 4 digits: `N0012`, the id `run.py` prints), `seq`, `run`, `kind`, `at`, `t`, `text`, `to`, `status`; `said` (its `--about`, as written), `fix` (it records a fix: `--fix`), `ask` (it is a request: `--ask`, or any note `--to manual`), `open` (a request nobody has answered yet), `re` (an answer: the ids it answers) |
| `Run` | a run name (`draft`, `review`, ...) | `name`, `last_start` (when it last started), `last_start_at`, `last_done_at` |

| link | meaning |
|---|---|
| `(Short)-[:HAS]->(Shot)` | the Short's shots, in order |
| `(Shot)-[:OF {in, dur}]->(Clip)` | which seconds of which clip the shot shows |
| `(Clip)-[:AT]->(Place)`, `(Short)-[:AT]->(Place)` | where |
| `(Short)-[:FEATURES]->(Animal)` | what it is about (`plan.json` → `animal`) |
| `(Comment)-[:ON]->(Short)` | every comment |
| `(Comment)-[:ON]->(Shot)` | only while that shot still shows the clip they commented on |
| `(Comment)-[:OF {at_s}]->(Clip)` | the clip and second they pointed at; it outlives any edit of the Short |
| `(Lesson)-[:FOR]->(Step)` | when the lesson is read |
| `(Lesson)-[:ABOUT]->(Topic\|Animal\|Place)` | its `about:`: a topic or an alias of one (`crop` is `framing`), a place, or an animal (a word like "shark" also links to every animal it ends: "blacktip reef shark") |
| `(Lesson)-[:EVIDENCE]->(Short)` | its `evidence:` |
| `(Lesson)-[:MENTIONS]->(Clip)` | a clip label (`C0004`) in its title, rule or why |
| `(Lesson)-[:FROM]->(Comment)` | its `comment:` (`2026-01-05/c1`), or a comment id in its `from:` |
| `(Lesson)-[:SUPERSEDES]->(Lesson)` | its `replaces:`; the replaced lesson is retired "replaced by" this one |
| `(Topic)-[:IN]->(Topic)` | a topic's parent: `framing` is in `picture` |
| `(Animal)-[:IN]->(Topic)` | an animal topic its name ends with: "blacktip reef shark" is in `shark` |
| `(Clip)-[:TAGGED {from_s, to_s, note}]->(Tag)` | what the agent saw in which seconds of the clip (a whole-clip tag runs from 0 to its end) |
| `(Tag)-[:IN]->(Topic)` | the topic a tag is, or the animal topic its name ends with: `grey reef shark` is in `shark` |
| `(Note)-[:TO]->(Run)` | the run a note is for (`--to`) |
| `(Note)-[:ABOUT]->(Short\|Lesson\|Clip)` | the ids it names: in its `--about`, or in its text (a Short's date, a lesson id, a clip label) |
| `(Note)-[:ABOUT {via}]->(Topic)` | `via: 'said'`: a topic the note named in `--about` when it was written; a note that names a topic is linked to exactly those. `via: 'word'`: a note with no topic in `--about`, linked to every topic, or alias of one, its words contain |
| `(Note)-[:ABOUT]->(Place\|Animal)` | a place or an animal its text names |
| `(Note)-[:ANSWERS]->(Note)` | an `answer` line and the request it closes (`run.py answer`) |

The link that matters most is `Comment -[:OF]-> Clip`. A comment belongs to a moment of footage, not only to a
Short: when the agent later builds another Short from the same clip, the owners' words come with it. The memory adds
a second one: a journal note says what it is about when it is written. `note … --about 2026-01-06,C0004,crop` files
the line under that Short, that clip and the topic `framing` (an alias resolves to its topic; an unknown word is
refused, with the nearest topics), and under nothing else. Matching a note's words against the topic list, which is
what a note without `--about` still gets, links every note that mentions a "line" or a "track" to `text` and `music`;
a note that names its topics is linked to those only (`via: 'said'`), so `recall <topic>` and `gaps` can count.

## Indexing the footage: what is in which clip

The graph can only find what someone has looked at. `tools/index.py` is the agent's way in:

1. `python3 tools/index.py scan <folder> --place Moorea --tz Pacific/Tahiti` reads every video's own headers
   (duration, creation time, picture size, rotation: the `moov` box, with the standard library) into
   `data/machine.rl`, one `Clip` per file, labelled `MMDD-HHMMSS`. Scanning again adds only new files.
2. `python3 tools/index.py frames <label>` writes a frame every 2 s into `.cache/frames/<label>/`; the agent Reads
   them (ffmpeg when it is installed, else your `config.frames_cmd`).
3. `python3 tools/index.py tag <label> stingray,people --at 3-9 --note "a ray glides under the two of us"` writes what
   it saw into `data/machine.rl`. A topic or alias is filed as the topic (`the two of us` → `people`); an animal
   keeps its own name and is filed under its animal topic by the graph.
4. `python3 tools/index.py fresh shark --place Moorea` asks the graph for every clip tagged with `shark` or anything
   under it, the clips no Short has used first, with the seconds already used. `memory.py recall shark` lists the same
   clips under "Clips".

The question behind `fresh` (`catalogue.py` → `Q_TAGGED`, then `Q_CLIP_USE` for the seconds already used):

```cypher
MATCH (c:Clip)-[t:TAGGED]->(g:Tag)
WHERE g.name IN $tags AND ($place = '' OR toLower(c.place) = toLower($place))
RETURN c.label AS label, c.place AS place, c.date AS date, c.time AS time, c.dur_s AS dur, c.path AS path,
       g.name AS tag, t.from_s AS from_s, t.to_s AS to_s, t.note AS note
ORDER BY label, from_s
```

`$tags` is the word, the tags filed under it or its subtopics (`(g:Tag)-[:IN]->(t:Topic)`), and the tags that end
with it.

## The questions

These are constants in `tools/catalogue.py`, so the scripts and this page quote the same text.

**The same seconds in another Short** (`Q_SAME_SECONDS`; `check --short` and the page's "also in"). Two shots of one
clip count as the same shot when they share more than `$min` = 0.3 s (touching ranges do not):

```cypher
MATCH (v:Short {id: $id})-[:HAS]->(s:Shot)-[a:OF]->(c:Clip)<-[b:OF]-(o:Shot)<-[:HAS]-(w:Short)
WHERE w.id <> v.id
  AND a.in < b.in + b.dur - $min AND b.in < a.in + a.dur - $min
RETURN s.n AS n, s.t_s AS t, c.label AS clip, a.in AS in, a.in + a.dur AS out,
       w.id AS other, w.state AS state, o.n AS other_n, o.t_s AS other_t, b.in AS other_in, b.in + b.dur AS other_out
ORDER BY n, other
```

**The same check for a hook that is not built yet** (`Q_SAME_SECONDS_SPEC`; `check --spec`). The candidate's shots
are not in the graph, so they come in as a JSON list parameter and are unwound:

```cypher
UNWIND $shots AS m
MATCH (c:Clip {label: m.clip})<-[b:OF]-(o:Shot)<-[:HAS]-(w:Short)
WHERE w.id <> $not AND m.in < b.in + b.dur - $min AND b.in < m.in + m.dur - $min
RETURN m.n AS n, m.t AS t, c.label AS clip, m.in AS in, m.in + m.dur AS out,
       w.id AS other, w.state AS state, o.n AS other_n, o.t_s AS other_t, b.in AS other_in, b.in + b.dur AS other_out
ORDER BY n, other
```

**The owners' comments on these clips, from any video** (`Q_CLIP_COMMENTS`; the page's "earlier comments on this
clip"):

```cypher
MATCH (v:Short {id: $id})-[:HAS]->(s:Shot)-[a:OF]->(c:Clip)<-[r:OF]-(k:Comment)-[:ON]->(w:Short)
RETURN s.n AS n, c.label AS clip, k.id AS comment, w.id AS video, k.shot AS on_shot, r.at_s AS clip_s,
       a.in <= r.at_s AND r.at_s <= a.in + a.dur AS same_seconds,
       k.text AS text, k.status AS status, k.reply AS reply, k.created AS created
ORDER BY n, created
```

**The lessons for a Short** (`Q_LESSONS`): those that name one of its clips (per shot), those about its animal or
place, and those learned from it:

```cypher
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
RETURN 0 AS n, l.id AS lesson, l.title AS title, 'learned from this Short' AS why
```

**Is it new?** (`Q_REPEATS`; the "repeat:" lines of `check --short`):

```cypher
MATCH (v:Short {id: $id})-[:FEATURES]->(a:Animal)<-[:FEATURES]-(w:Short)
WHERE w.id <> v.id
RETURN a.name AS animal, w.id AS other, w.state AS state, w.title AS title, v.new AS new
ORDER BY other
```

For people exploring: `python3 tools/catalogue.py q '<cypher>' [--param k=v]`. It is an escape hatch, not a part of
any run: when a run needs a question answered twice, it becomes a named question in `catalogue.py` or `memory.py`.

## The commands, on the two example Shorts

The examples: `shorts/2026-01-05` (approved) shows seconds 3.0-6.0 of clip `C0004` in its second shot, and the owners
left a comment there: the shark's tail is cut off. `shorts/2026-01-06` opens on seconds 4.0-6.5 of the same clip, so
`short.py audit` fails it, and the draft run handed it over as an "unfinished draft" with that `FAIL` in its notes.
Lesson K008 names `C0004`.

`check --short` is the graph's half of `short.py audit`: each "same shot:" line is a `FAIL` there.

```
$ python3 tools/catalogue.py check --short 2026-01-06
same shot: C0004 4.0-6.5 s also in 2026-01-05 shot 2 (3.0-6.0 s, approved); this Short's shot 1 is the opening
repeat: blacktip reef shark already in 2026-01-05 (approved); new: the same lagoon at sunset, when the sharks come closer to the beach
```

`video` shows one Short as the graph sees it. Shot 1 brings along the owners' comment from the other Short, made at
second 4.7 of the clip, which is inside this shot, and the lesson that came from it:

```
$ python3 tools/catalogue.py video 2026-01-06
Short 2026-01-06 "Closer at sunset 🌅 | Blacktip reef sharks, Moorea"
  unfinished draft · blacktip reef shark · Moorea · concept blacktip-sunset · hook spot-it · 12.5 s · no video yet
  new: the same lagoon at sunset, when the sharks come closer to the beach
  draft notes: The opening repeats 2026-01-05: shot 1 shows C0004 4.0-6.5 s, the seconds of its shot 2. The next draft run should pick other seconds for the opening (K008: after 4.8 s the tail stays in frame) or another clip. Also least sure about the sharks being small in the frame for the first second.

4 shots:
  1  0.0-2.5 s  C0004 @ 4.0-6.5 s (Moorea)
     text: "The lagoon at sunset"
     same seconds also in: Short 2026-01-05 shot 2 (3.0-6.0 s, approved)
     owners on this clip: 2026-01-05/c1 (Short 2026-01-05 shot 2, clip 4.7 s, inside this shot): "The shark's tail is cut off at the right edge here. Start this shot a little later?" [open]
     lesson K008 (names C0004): Start the C0004 shark shot after 4.8 s: the tail leaves the frame before
  2  2.5-6.5 s  C0005 @ 2.0-6.0 s (Moorea)
     text: "The sharks come in closer when the light goes"
  3  6.5-9.5 s  C0001 @ 10.0-13.0 s (Moorea)
     text: "The sharks come in closer when the light goes"
  4  9.5-12.5 s  C0005 @ 28.0-31.0 s (Moorea)
     text: "Moorea, 6 pm"

Lessons about what it shows:
  K001 (about Moorea, about blacktip reef shark): Text never covers the object of interest
  K004 (learned from this Short): Open inside an event, not on an animal swimming by
  K008 (about Moorea, about blacktip reef shark): Start the C0004 shark shot after 4.8 s: the tail leaves the frame before
```

`clip` starts from the footage:

```
$ python3 tools/catalogue.py clip C0004
Clip C0004 · Moorea · 2025-10-02 · 27.4 s · shark · footage/moorea/C0004.MP4
Used in 2 shots:
  Short 2026-01-05 (approved) shot 2 @ 3.0-6.0 s: "They stay in the shallows until they are big enough"
  Short 2026-01-06 (unfinished draft) shot 1 @ 4.0-6.5 s, the opening: "The lagoon at sunset"
The owners on it:
  2026-01-05/c1 [open] at 4.7 s of the clip: "The shark's tail is cut off at the right edge here. Start this shot a little later?"
Lessons that name it:
  K008 Start the C0004 shark shot after 4.8 s: the tail leaves the frame before
```

`python3 tools/catalogue.py clip C0004` also lists what was seen in it (`Seen in it:`, from `index.py tag`).
The others: `check --spec <file>` (a hook candidate, before it is rendered), `lesson K008` (what a lesson is about,
where it came from, the clips it names and where they are used), `build`, and `q`.

## The memory

Every session starts with no memory, and a run should never write Cypher. `tools/memory.py` is the one interface for
what the agent learns: plain verbs, ids first in every line, `--json` on the read commands. Its questions are named
constants in the script (`Q_APPLY`, `Q_NOTES_ABOUT`, ...), like `catalogue.py`'s. Every write goes to a file, through
the script that owns it: a lesson through `lessons.py`, a note through `run.py`, a topic into `data/topics.tsv`. The
next read rebuilds the graph.

| verb | what it does |
|---|---|
| `recall <thing>` | what we know about a topic, animal, place, clip label, Short date, lesson id or run name; it finds out which. The lessons (a topic's subtopics included), the Shorts, the owners' comments, the journal notes that name it |
| `apply <step> [--short <date>]` | the lessons to read before a step: the owners' rules, then those about this Short's animal, place, clips and topics (the topics its animal is in, and those its journal notes name), in full; then the rest of the step by title. NEW marks a lesson learned after the Short was drafted |
| `remember "<rule>" --title … --why … --topics a,b --steps x,y --kind …` | a new lesson, written with `lessons.py`. `--topics` is needed: a lesson with no topic is found by no `recall`, and cannot close a repeated fix. An unknown topic is refused with the nearest known ones. Near-duplicates (a shared topic and title words in common, or a rule much alike) are printed and nothing is written, unless `--new`, or `--replaces K###`: then the old lesson is retired "replaced by" the new one. Optional: `--about`, `--evidence <date>`, `--comment <date>/c1`, `--from`, `--file`, `--run` (also writes a journal note) |
| `why K###` | where a lesson came from: its `from:`, the owners' comment and their words, the Shorts it was learned from, the notes that name it, and the `SUPERSEDES` chain both ways |
| `topics [<topic>]`, `topics add <name> --parent <p> [--alias a,b]` | the vocabulary with lesson and note counts; a new topic |
| `gaps` | the same fix noted twice on one topic in 14 days ("second time, make it permanent"): the notes written with `--fix`, on the topics their `--about` names, counted exactly. A live lesson under that topic (or a topic under it), dated on or after the first fix, closes it; a fix noted on a later day than that lesson reopens it as "the lesson did not hold". Then: the requests nobody answered yet, notes for a run that has not started since, the owners' comments open over 2 days, lessons with no topic, `about:` words that are nothing known, empty topics |
| `note <run> "<text>" [--to <run>] [--about <thing>,…] [--fix] [--ask]` | `run.py note`: `--about` a Short's date, a lesson id, a clip label or a topic; `--fix` it records a fix (needs a topic); `--ask` it is a request, open until `run.py answer <run> <id> "…"` (any note `--to manual` is one). Prints the note's id |
| `brief`, `retire` | pass-throughs to `lessons.py brief` and `lessons.py retire`, so the memory has one entry point |

**Topics are the standard.** `data/topics.tsv` is a small controlled vocabulary, `topic<TAB>parent<TAB>aliases`:
`picture > framing` (aliases `crop`, `rotation`, `zoom`, `cut off`), `sound > music`, `story > facts`,
`pipeline > publish`, `animal > shark`... A lesson names its topics in its `about:` line, next to the animals and
places it is about; an alias resolves to its topic, so two runs that say "crop" and "framing" file a lesson in the
same place. `remember` refuses a word that is no topic and names the nearest, and refuses a lesson with no topic at
all; `gaps` lists any lesson added by hand without one. A journal note uses the same words in `--about`.

The question behind `apply --short`, every reason a lesson matters for one Short:

```cypher
MATCH (v:Short {id: $id})-[:FEATURES|AT]->(x)<-[:ABOUT]-(l:Lesson)
RETURN l.id AS id, 'about' AS how, x.name AS what
UNION
MATCH (v:Short {id: $id})-[:HAS]->(s:Shot)-[:OF]->(c:Clip)<-[:MENTIONS]-(l:Lesson)
RETURN l.id AS id, 'names' AS how, c.label + ' (shot ' + toString(s.n) + ')' AS what
UNION
MATCH (v:Short {id: $id})-[:FEATURES]->(:Animal)-[:IN]->(:Topic)-[:IN*0..]->(t:Topic)<-[:ABOUT]-(l:Lesson)
RETURN l.id AS id, 'topic' AS how, t.name AS what
UNION
MATCH (v:Short {id: $id})<-[:ABOUT]-(n:Note)-[:ABOUT]->(t:Topic)<-[:IN*0..]-(:Topic)<-[:ABOUT]-(l:Lesson)
RETURN l.id AS id, 'in notes on it' AS how, n.id AS what
...
```

### On the examples

A review run and the draft run after it, as they would write the journal. Each note says what it is about; two
record a fix, one asks the draft run for something, one needs the owners:

```
$ python3 tools/memory.py note review "2026-01-05: the second line sat on the shark's tail in shot 2 → moved it up to y 0.12" --fix --about text,2026-01-05 --to draft
noted as N0002 (about: text, 2026-01-05)
$ python3 tools/memory.py note review "2026-01-06: the zoom in shot 4 cut off the shark's tail → zoom 1.0" --fix --about zoom,2026-01-06 --to draft
noted as N0003 (about: framing, 2026-01-06)
$ python3 tools/memory.py note review "2026-01-06 opens on seconds 2026-01-05 already showed (C0004 4.0-6.5 s). Is there a second take of the sharks at sunset? Look in C0005 before you reuse C0004" --ask --to draft --about 2026-01-06,C0004,opening
noted as N0004 (about: 2026-01-06, C0004, hook). A request: it stays open until answered (python3 tools/run.py answer draft N0004 "...")
$ python3 tools/memory.py note review "2026-01-06 shows what 2026-01-05 showed, in other light. Keep it for the sunset, or park it?" --to manual --about 2026-01-06
noted as N0005 (about: 2026-01-06). A request: it stays open until answered (python3 tools/run.py answer manual N0005 "...")
```

A typo is refused, so a note is never filed under nothing:

```
$ python3 tools/memory.py note review "2026-01-05: the second line sat on the shark's tail → moved it up" --fix --about croping,2026-01-05
--about: 'croping' is no Short date (2026-01-06), lesson (K012), clip label or topic of data/topics.tsv.
  Nearest topics: framing (crop), hook (opening)
  All topics: python3 tools/memory.py topics   (a new one: python3 tools/memory.py topics add <name> --parent <topic>)
```

The draft run starts. After the last two days of the journal, `start` lists the requests that are still open for it,
whatever their age, and what already waits for the owners, so it does not raise that again:

```
$ python3 tools/run.py start draft

== 2026-12-16
11:04  review   started
11:04  review   fix for draft (text, 2026-01-05): 2026-01-05: the second line sat on the shark's tail in shot 2 → moved it up to y 0.12
11:04  review   fix for draft (framing, 2026-01-06): 2026-01-06: the zoom in shot 4 cut off the shark's tail → zoom 1.0
11:04  review   note for draft [N0004, open] (2026-01-06, C0004, hook): 2026-01-06 opens on seconds 2026-01-05 already showed (C0004 4.0-6.5 s). Is there a second take of the sharks at sunset? Look in C0005 before you reuse C0004
11:04  review   note for manual [N0005, open] (2026-01-06): 2026-01-06 shows what 2026-01-05 showed, in other light. Keep it for the sunset, or park it?
11:04  review   DONE (skipped): 2026-01-06 not finished: left for the draft

Notes addressed to this run in the last 2 days: 3 (above). Act on them.

OPEN REQUESTS for this run: 1. They stay here, whatever their age, until you answer them.
  N0004 2026-12-16 11:04 review   -> draft: 2026-01-06 opens on seconds 2026-01-05 already showed (C0004 4.0-6.5 s). Is there a second take of the sharks at sunset? Look in C0005 before you reuse C0004
  Done or decided: python3 tools/run.py answer draft <id> "<what you did>". Not for tonight: leave it open.

Already waiting for the owners: 1. Do not raise these again; write a new note only if something changed.
  N0005 2026-12-16 11:04 review   -> manual: 2026-01-06 shows what 2026-01-05 showed, in other light. Keep it for the sunset, or park it?

started: draft. Scripts you can use: python3 tools/run.py tools
```

It notes a fix of its own, on the same topic as the review's (`crop` and `zoom` are both aliases of `framing`), and
answers the request, which closes it:

```
$ python3 tools/memory.py note draft "2026-01-06: the crop cut the tail at the right edge in the first frame of shot 1 → the shot now starts at 7.0 s (K008)" --fix --about crop,2026-01-06,C0004,K008 --to review
noted as N0008 (about: framing, 2026-01-06, C0004, K008)
$ python3 tools/run.py answer draft N0004 "C0005 has no take with the sharks whole before 2.0 s: kept C0004, from 7.0 s, seconds no Short has shown"
answered: N0004
$ python3 tools/run.py open
Open requests: 1

== for manual
  N0005 2026-12-16 11:04 review   -> manual: 2026-01-06 shows what 2026-01-05 showed, in other light. Keep it for the sunset, or park it?

Close one: python3 tools/run.py answer <run> <id> "<what was done or decided>"
```

In the graph, each note carries what it said, and its topic links say how they were made. The answer has no
`--about`, so its one topic link is a word match:

```
$ python3 tools/catalogue.py q "MATCH (n:Note) WHERE n.kind <> 'done' OPTIONAL MATCH (n)-[r:ABOUT]->(t:Topic) RETURN n.id AS id, n.kind AS kind, n.fix AS fix, n.ask AS ask, n.open AS open, n.said AS said, collect(t.name + ' (' + r.via + ')') AS topics ORDER BY id"
+---------+----------+-------+-------+-------+------------------------------------+--------------------+
| id      | kind     | fix   | ask   | open  | said                               | topics             |
+---------+----------+-------+-------+-------+------------------------------------+--------------------+
| "N0002" | "note"   | true  | false | false | "text, 2026-01-05"                 | ["text (said)"]    |
| "N0003" | "note"   | true  | false | false | "framing, 2026-01-06"              | ["framing (said)"] |
| "N0004" | "note"   | false | true  | false | "2026-01-06, C0004, hook"          | ["hook (said)"]    |
| "N0005" | "note"   | false | true  | true  | "2026-01-06"                       | []                 |
| "N0008" | "note"   | true  | false | false | "framing, 2026-01-06, C0004, K008" | ["framing (said)"] |
| "N0009" | "answer" | false | false | false | <null>                             | ["shark (word)"]   |
+---------+----------+-------+-------+-------+------------------------------------+--------------------+
```

`recall` takes an alias: "crop" is the topic `framing`. The lessons, the Short one of them was learned from, the
owners' comment behind K008, and the two fixes that named a crop or a zoom:

```
$ python3 tools/memory.py recall crop
topic framing (picture > framing) · aliases: crop, rotation, rotate, zoom, cut off, whole animal
Lessons (2):
  K007 owner     The whole animal in frame, head and tail
  K008 gotcha    Start the C0004 shark shot after 4.8 s: the tail leaves the frame before
Shorts (1):
  2026-01-05 approved         Baby sharks under our feet 🦈 | Blacktip reef sharks, Moorea  [taught K008]
The owners' comments (1):
  2026-01-05/c1 [open] "The shark's tail is cut off at the right edge here. Start this shot a little later?"  [taught K008]
Journal notes (2, newest first):
  N0008 2026-12-16 11:04 draft → review fix: 2026-01-06: the crop cut the tail at the right edge in the first frame of shot 1 → the shot now starts at 7.0 s (K008)
  N0003 2026-12-16 11:04 review → draft fix: 2026-01-06: the zoom in shot 4 cut off the shark's tail → zoom 1.0
```

`apply` before the picture step of the unfinished draft. K008 comes first for four reasons, and it is NEW: it was
learned after the Short was drafted (on 2026-01-04), so the draft could not have known it. K014 replaced K009
(`remember … --replaces K009`), so the retired K009 is gone from every list:

```
$ python3 tools/memory.py apply picture --short 2026-01-06
apply picture: 3 lesson(s) for the step "picture" · Short 2026-01-06 (unfinished draft, blacktip reef shark, Moorea), made 2026-01-04: NEW marks a lesson learned after that

== The owners' rules (1)
K007 owner     The whole animal in frame, head and tail  [topic framing · in notes on it N0003, N0008]
     Never cut off an animal's head or tail by a crop, a rotation or a zoom. Check the first, middle and last frame of every shot, not only the middle.

== For this Short (1)
K008 gotcha    Start the C0004 shark shot after 4.8 s: the tail leaves the frame before  [about Moorea, blacktip reef shark · names C0004 (shot 1) · topic shark, framing · in notes on it N0003, N0008]  NEW
     In clip C0004 the shark's tail runs off the right edge until about 4.8 s. Start a shot of it at 4.8 s or later, or crop toward the left.

== The rest of the step, by title (1; the whole record and its why: python3 tools/memory.py why <K###>)
K014 technique Rich colour: vibrance first, saturation 1.1 at most  NEW
```

`why` follows a lesson back to the owners' own words, and `SUPERSEDES` both ways:

```
$ python3 tools/memory.py why K008
K008 · Start the C0004 shark shot after 4.8 s: the tail leaves the frame before
  gotcha · learned 2026-01-05 · steps clips, picture · lessons/picture.md · about blacktip reef shark, Moorea, framing, shark
  In clip C0004 the shark's tail runs off the right edge until about 4.8 s. Start a shot of it at 4.8 s or later, or crop toward the left.
  Why: the owners commented on shot 2 of 2026-01-05 at 4.2 s: "the shark's tail is cut off at the right edge".
Where it came from:
  from: the owners' shot comment on 2026-01-05
  2026-01-05/c1 the owners on Short 2026-01-05 shot 2 (clip C0004 at 4.7 s), 2026-01-04 [open]:
      "The shark's tail is cut off at the right edge here. Start this shot a little later?"
  2026-01-05 learned from this Short (approved): Baby sharks under our feet 🦈 | Blacktip reef sharks, Moorea
Journal notes that name it (oldest first):
  N0008 2026-12-16 11:04 draft → review fix: 2026-01-06: the crop cut the tail at the right edge in the first frame of shot 1 → the shot now starts at 7.0 s (K008)

$ python3 tools/memory.py why K014
...
Replaces (older first):
  → K009 · Rich colour with vibrance, not plain saturation (2026-01-03; retired 2026-01-06 replaced by K014)
```

`remember` will not add a third lesson that says what K007 says; it wrote nothing:

```
$ python3 tools/memory.py remember "Check the first, middle and last frame of every shot for a cut-off tail" --title "Check the whole animal in the first, middle and last frame" --why "..." --topics crop --steps review --kind rule --evidence 2026-01-06
near-duplicates: these lessons may already say it
  K007 The whole animal in frame, head and tail  [topics framing; words in common: animal, frame, whole; rules 59% alike]
not written. Sharpen one: the same command with --replaces <K###> (the old one is retired), or say it is new with --new
```

`gaps`, which the insights run reads every night. Two fixes said to be about `framing` and no lesson on it since: the
second time, so it becomes a lesson or an audit check. The request for the owners is still open, and N0008 is for
the review run, which has not started since:

```
$ python3 tools/memory.py gaps
== The same fix noted twice on one topic (1): second time, make it permanent
framing: 2 fixes since 2026-12-16, no lesson on it since
  N0003 2026-12-16 11:04 review → draft fix: 2026-01-06: the zoom in shot 4 cut off the shark's tail → zoom 1.0
  N0008 2026-12-16 11:04 draft → review fix: 2026-01-06: the crop cut the tail at the right edge in the first frame of shot 1 → the shot now starts at 7.0 s (K008)
  → a check in short.py audit if a script can see it, and a lesson: python3 tools/memory.py remember "<rule>" --title "..." --why "..." --topics framing --steps <steps> --kind rule
== Requests nobody answered yet (1: 0 for a run, 1 for the owners). Each stays open until: python3 tools/run.py answer <run> <id> "..."
  N0005 2026-12-16 11:04 review → manual: 2026-01-06 shows what 2026-01-05 showed, in other light. Keep it for the sunset, or park it?  (0 days open)
== Notes for a run that has not started since (1)
  N0008 2026-12-16 11:04 draft → review: 2026-01-06: the crop cut the tail at the right edge in the first frame of shot 1 → the shot now starts at 7.0 s (K008)  (review last started 2026-12-16 11:04)
== The owners' comments open for more than 2 days (1)
  2026-01-05/c1 (2026-01-04, Short approved): "The shark's tail is cut off at the right edge here. Start this shot a little later?"
      → fix it, then python3 tools/shots.py done 2026-01-05 c1 "<what you changed>"
== Topics with no lesson yet (8): metadata, thumbnail, motion, sound, footage, ray, fish, mammal
  fine while nothing was learned there; a topic nobody uses for months can go
gaps: 4 to tidy, 8 empty topic(s)
```

A lesson filed under that topic closes the repeat (`gaps` no longer lists it). If a fix on `framing` is noted again
on a later day, it comes back as "fixed 1 more time after the lesson of <date>: the lesson did not hold, make it a
check (short.py audit) or a skill step".

## The shot review page

```
python3 tools/shots.py serve --open        # http://127.0.0.1:8765, this computer only
```

The page lists the Shorts with their state and open comments. A Short shows its video when `short.mp4` exists, or
else its shots from the spec, as a timeline: one block per shot, as wide as it is long, with its clip and the text
over it (a ⧉ marks a shot whose seconds are in another Short). Click a shot, or pause the video, and the side panel
shows, from the graph:

- **Also in:** the other Shorts that show overlapping seconds of its clip (`Q_SAME_SECONDS`).
- **Earlier comments on this clip:** what the owners said about this clip on any video (`Q_CLIP_COMMENTS`). This is
  the cross-video connection the graph makes cheap: a correction made once follows the footage, not the Short.
- **Lessons:** those that name the clip, are about the Short's animal or place, or were learned from it (`Q_LESSONS`).

Writing a comment writes the file, never the graph: `shorts/<date>/comments.json` gets the comment with the shot, the
second of the Short, the clip and the second of the clip, and a fingerprint of the render. When there is a video, the
page also grabs the exact frame on screen with a canvas and saves it as `comment_frames/<id>.jpg`, so the agent sees
what the owners saw even after the Short was rendered again. The next read rebuilds the graph, because
`comments.json` is now newer than the store.

The page reads everything through three functions of `catalogue.py` (`short_list`, `short_detail`,
`comments_list`), imported by `shots.py`; its JSON API is `GET /api/shorts`, `GET /api/short?id=<date>` and
`POST /api/comment`. One shot of `GET /api/short?id=2026-01-06`:

```json
{"n": 1, "clip": "C0004", "in": 4.0, "dur": 2.5, "t": 0.0, "text": "The lagoon at sunset", "place": "Moorea", "tags": ["shark"],
 "also": [{"other": "2026-01-05", "other_n": 2, "other_in": 3.0, "other_out": 6.0, "state": "approved", "...": "..."}],
 "clip_comments": [{"comment": "2026-01-05/c1", "video": "2026-01-05", "on_shot": 2, "clip_s": 4.7, "same_seconds": true,
                    "text": "The shark's tail is cut off at the right edge here. Start this shot a little later?", "status": "open"}],
 "lessons": [{"lesson": "K008", "title": "Start the C0004 shark shot after 4.8 s: the tail leaves the frame before", "why": "names C0004"}]}
```

The agent's side is two commands:

```
$ python3 tools/shots.py comments
== 2026-01-05  Baby sharks under our feet 🦈 | Blacktip reef sharks, Moorea  [approved]
  c1 [open] shot 2, at 4.2 s of the Short  (2026-01-04T19:20:00+01:00)
     "The shark's tail is cut off at the right edge here. Start this shot a little later?"
     clip C0004 at 4.7 s
     shot 2 now: C0004 @ 3.0-6.0 s, text "They stay in the shallows until they are big enough"

$ python3 tools/shots.py done 2026-01-05 c1 "shot 2 starts at 4.9 s now; rendered again"
```

`comments` also prints `what they saw: shorts/<date>/comment_frames/<id>.jpg` when the page saved a frame (read it
before fixing), "the shot changed since" when the shot no longer shows the clip they commented on, and "written on
an earlier render". Mark a comment `done` after the render that fixes it: the page shows the reply under the comment
until the Short is rendered again, then tucks it away under "earlier versions", so each new version starts with a
clean page. Comments are not part of the approval signature: a comment never makes an approved Short "changed after
approval".
