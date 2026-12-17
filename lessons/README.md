# Lessons

Everything the agent has learned about making Shorts, one lesson per record. A run never reads these files whole:
it reads a short brief (the owners' rules and the newest lessons in full, every other lesson by its title), then
the lessons of one step in full before it works on that step.

The runs read and write them through the memory, `tools/memory.py`, which files every lesson under topics
(`data/topics.tsv`) and links it to the Shorts, clips, comments and notes it came from:

```
python3 tools/memory.py brief draft         # the draft run: every lesson for making a Short, one line each
python3 tools/memory.py apply hook --short 2026-01-06   # one step's lessons, those about this Short first, in full
python3 tools/memory.py recall framing      # everything about a topic, animal, place, clip, Short or lesson
python3 tools/memory.py why K008            # where a lesson came from, and what it replaced
python3 tools/memory.py remember "<rule>" --title "..." --why "..." --topics hook --steps hook,review --kind rule
python3 tools/memory.py remember "<rule>" ... --replaces K009   # a sharper version: K009 is retired "replaced by"
python3 tools/memory.py retire K003 "<why it is no longer true>"
python3 tools/memory.py topics              # the topics, with how many lessons each has
python3 tools/memory.py gaps                # the same fix noted twice on one topic, open requests, lessons with no topic, ...
```

`tools/lessons.py` is the layer underneath and works on its own: `show K001 K004` (whole records), `find "<regex>"`,
`step <step>`, `add`, `retire`, and `check` (format, steps, kinds, near-duplicates) before you commit a hand edit.

## The files

One file per topic. Start with these and add a file when a topic grows (`add` creates it).

| file | what is in it |
|---|---|
| `story.md` | the idea and the words: hooks, text beats, facts, titles |
| `picture.md` | framing, crop, colour, text placement, the thumbnail |
| `pipeline.md` | the runs, the scripts, uploads, what breaks |

## One record

```
### K001 · Text never covers the object of interest
for: shorts · steps: text, review · kind: owner · date: 2026-01-04 · about: text, shark, Moorea · from: owners, on the baby sharks · evidence: 2026-01-05
Keep every line off the object of interest: the animal, every animal moving in the frame, the two of us and our faces, the action.
Why: the lines sat on the school of baby sharks; the owners: "more off the object of interest, not just the animal".
```

- **The heading:** `### K<number> · <title>`. The title says the lesson in a few words. `memory.py remember` (through `lessons.py add`) gives the number; numbers are never reused.
- **The line under it**, fields split by ` · `:
  - `for:` `shorts` (or another format you make later);
  - `steps:` one or more of the steps below: the brief and `step` find a lesson by them;
  - `kind:` one of the kinds below;
  - `date:` when it was learned (YYYY-MM-DD);
  - `about:` its topics from `data/topics.tsv` (an alias such as `crop` counts as its topic, `framing`), then the animals and places it is limited to, as they are named in the Shorts' plans. At least one topic: `memory.py remember` refuses a lesson without (no `recall` would find it, and a repeated fix on its topic could not be closed by it); one added by hand without shows up in `memory.py gaps`;
  - optional: `from:` who or what taught it (the owners and their words, a test, a study); `evidence:` the Shorts it came from, by date (`2026-01-05`); `comment:` the owners' shot comment it came from (`2026-01-05/c1`), so `memory.py why` quotes their words; `replaces:` the lesson it sharpens (`K009`), which is retired "replaced by" this one.
- **The rule:** the paragraph under it. What to do, in at most three plain sentences. A clip label in it (`C0004`) links the lesson to that clip in the graph.
- **Why:** an optional paragraph that starts with `Why:`: the reason, with the numbers.
- **Retired:** a lesson that is no longer true keeps its record; `memory.py retire` (or `remember --replaces`) adds `· retired: <date> <why>` to its meta line, and no brief shows it again.

## Steps

| step | it covers |
|---|---|
| `choose` | what to make: the concept, the animal, the place, the hook type |
| `clips` | finding and picking the footage: the clip, the seconds, who is in the shot |
| `hook` | the first 2-3 seconds: frame 1, the event, the hook line |
| `story` | the rest: the beats, the payoff, the facts, what each line says |
| `text` | how text looks and sits: size, position, timing |
| `picture` | colour, crop, rotation, zoom, framing, the thumbnail |
| `sound` | music, loudness, sound effects |
| `metadata` | title, description, hashtags |
| `review` | how to check a finished Short |
| `publish` | upload, schedule, hand-off |
| `insights` | statistics, research, studies of other Shorts |
| `tools` | the scripts, the renderer, the accounts |

## Kinds

| kind | meaning | in a brief |
|---|---|---|
| `owner` | the owners asked for it (their words in `from:`) | always in full |
| `rule` | tested on our own Shorts, and it holds | second |
| `technique` | how to do something well | third |
| `gotcha` | how a tool, YouTube or the footage behaves, and what breaks | fourth |
| `fact` | something true that is no instruction: a number, how an audience behaves (animal facts for the texts stay in `data/facts.md`) | last |

## Writing a lesson

- One lesson, one thing to do or know. Two rules are two records.
- Plain English, short sentences. Keep the numbers in `Why:`.
- `memory.py recall <topic>` first: if a lesson already says it, sharpen that one (`remember … --replaces K###`) instead of adding a second. `remember` refuses a near-duplicate unless you say `--new` or `--replaces`.
- A lesson about this week only goes in the journal (`python3 tools/memory.py note … --about <topic>`; a fix with `--fix`). A check a script can make goes into `short.py audit` as well.
