# yt-agent

A small harness for running a YouTube Shorts channel with scheduled Claude Code sessions: one night's session drafts
a Short, the next night's reviews it with fresh eyes and publishes it or holds it, and every run leaves what it
learned for the next. Distilled from the agent behind [@tb_travelss](https://www.youtube.com/@tb_travelss), a travel channel of animal Shorts.

## The idea

- **Scheduled runs are thin prompts that call skills.** `scheduled-tasks/*.md` names a skill and the run's hard rules; the procedure lives in `.claude/skills/`, so the same skill runs from a chat or from a schedule.
- **Every session starts with no memory.** Runs talk through a journal (`tools/run.py`): `start` prints what the others left, `note` leaves a message for a named run, `done` closes the run.
- **A request stays open until it is answered.** A note that needs someone to act (`--ask --to <run>`, or any note `--to manual`, for you) is listed by that run's `start` every night, whatever its age, until `run.py answer` closes it. Nothing asked is lost after two days, and no run raises the same thing three nights running.
- **A note says what it is about when it is written.** `note --about 2026-01-06,C0004,crop` links it to that Short, that clip and the topic `framing`, exactly; `--fix` marks it as a fix. Nothing is guessed from its words, so "the same fix twice" is a count, not a search.
- **Lessons are records, read per step.** One lesson per record in `lessons/*.md`, filed under topics from a small vocabulary (`data/topics.tsv`); a run reads a short brief (the owners' rules and what is new in full, the rest by title), then before each step the lessons for that step and that Short.
- **One memory interface, no Cypher.** `tools/memory.py` records and recalls everything a run learns with plain verbs (`recall`, `apply`, `remember`, `why`, `check`, `gaps`) over the files and a graph rebuilt from them.
- **A Short is a folder that moves through states:** in progress → draft → approved / held → scheduled (`tools/short.py queue`).
- **The review never reviews its own work, and the script holds that by the clock.** The draft run hands over with notes on what it is least sure about; the next night's session checks it, the hook first, fixes it in at most 3 rounds, then approves it or holds it. `approve` refuses a draft handed over under 6 hours ago, unless the Short is for today. A day without a Short is better than a Short that breaks an owners' rule.
- **Publishing is guarded.** `approve` stores a signature of the Short's files; `publish` refuses anything not approved, or changed since.
- **The hook first.** The first 2-3 seconds are built, rendered alone and judged before any other shot is chosen.
- **The audit grows.** `short.py audit` is a table of named checks; a mistake the review fixes a second time becomes a new check (a warn first, a FAIL once it has proved right).
- **Limits live in scripts, not in prompts.** The day run's "at most one change a day" is counted by `publish --replace`; a scheduled run that edits `config.json`, your rules in `CLAUDE.md` or a scheduled prompt gets a `PROBLEM` line at `done` and a request for you; and when the folder is a git repository every run leaves two commits, at `start` and at `done`, so `git log` says who changed what.
- **One graph over the files.** Which Shorts used a clip, the same shot twice, the owners' shot comments, the lessons about a clip: [docs/graph.md](docs/graph.md).
- **Two kinds of data.** What people and the agent write stays in plain files, and the graph is rebuilt from them; what only machines write (the footage index, YouTube's numbers) lives only in a Relate store, with no file copy ([below](#two-kinds-of-data)).

## Layout

| path | what it is |
|---|---|
| `CLAUDE.md` | read by every session: the runs, the hand-over rules, where knowledge lives, **your rules** (edit them) |
| `config.example.json` | copy to `config.json`: time zone, publish slot, publish mode, your render and upload commands, forbidden phrases, `history` (the runs' commits; `false` switches them off), `day_run_replace` (may the day run replace a scheduled Short: `false` until you say so) |
| `.claude/skills/make-short/` | the recipe: choose, the hook, the rest, check, hand over or publish |
| `.claude/skills/night-draft/`, `night-review/`, `night-insights/`, `day-optimize/` | what each scheduled run does differently |
| `scheduled-tasks/` | the prompts of the scheduled runs, and how to register them |
| `tools/short.py` | the Short folder states, the audit, the guarded publish |
| `tools/run.py` | the journal between sessions: `start`, `note`, `answer`, `open`, `done`, `show`; the runs' commits; the check for edits a run may not make |
| `tools/memory.py` | the memory: recall, apply, remember, why, topics, gaps ([below](#memory)) |
| `tools/lessons.py` | the lesson records underneath: brief, step, find, add, retire, check |
| `tools/catalogue.py`, `tools/shots.py` | the graph and the shot review page ([docs/graph.md](docs/graph.md)) |
| `lessons/`, `data/topics.tsv` | the lessons, one record each (`lessons/README.md`), and the topics they are filed under |
| `tools/index.py` | the footage index: scan a folder, look at frames, tag what is in each clip, find the fresh clips of an animal; `rows` for any reader |
| `tools/store.py` | how the one machine-written store is read and written: a lock, a new store built aside with every part and read back, one backup, an atomic rename |
| `data/concepts.md`, `data/facts.md` | the backlog of ideas and the checked facts |
| `data/machine.rl` | built on your machine, not in git: the one permanent store, in two parts: the footage index (one clip per file, what was seen in which seconds), written by `index.py`; our Shorts' YouTube numbers, one reading per check, written by `yt.py stats` |
| `data/examples/` | the example clips as CSV, loaded into `data/machine.rl` by `python3 tools/index.py init` |
| `playbook.md` | what has been tested on the channel |
| `shorts/<date>/` | one Short: `plan.json`, `spec.json`, `meta.json`, then `draft.json`, `review.json`, `upload.json` (two examples included) |

## A Short's files

The agent writes three files in `shorts/<date>/` (`python3 tools/short.py new` makes them empty); the scripts write
the rest (`draft.json`, `review.json`, `upload.json`, `comments.json`).

- **`plan.json`**: `concept`, `animal`, `place`, `new` (what no Short before showed), `hook` (the opening chosen and the candidates dropped), `variables` (`hook_type`: fact, personality, dare or spot-it; `series`).
- **`spec.json`**, what your renderer reads (`render_cmd` gets the folder):
  - `shots`: a list of `{"clip": "<a label from the footage index: python3 tools/index.py list>", "in": <seconds into the clip>, "dur": <seconds>, "rotate": 0|90|180|270}`, with optional `speed` (0.5 = half speed), `crop_x` and `crop_y` (0-1: which part of a landscape frame the 9:16 crop keeps; 0.5 is the centre), `zoom` (1.0 = none);
  - `texts`: a list of `{"text": "...", "from": <s>, "to": <s>, "y": <0-1 from the top>}`, optional `size`;
  - `music` (a file path), `music_start` (seconds into the track), optional `music_vol`, `grade` (whatever your renderer understands), `thumb_at` (the second the thumbnail is taken from, default 1.0).
  Your renderer should honour at least `clip`, `in`, `dur`, `rotate`, `crop_x` and the texts; tell your agent in `CLAUDE.md` which other keys it supports.
- **`meta.json`**: `title`, `description`, `tags`.

## Setup

1. Clone it and copy the config: `cp config.example.json config.json`. Set your time zone and publish slot; leave `publish_mode` at `handoff` until your uploader works. The runs commit what they change to this clone's git history, at each `run.py start` and `done` (as `yt-agent`, never pushed); set `"history": false` if you would rather commit yourself.
2. Install Relate, the graph database the memory, the audit's same-shot and repeat checks and the shot review page read through: download the binary for your machine from https://github.com/relatedb/relate into `tools/bin/relate`, `chmod +x tools/bin/relate`, and check it with `python3 tools/memory.py topics`. It is one file. The graph is rebuilt from the files into `.cache/graph` whenever one changes; the footage index and the YouTube numbers live in one store of their own, `data/machine.rl`. (If it goes missing, the audit says so in a warning and skips the checks that need it.)
3. Load the example clips into the store, `python3 tools/index.py init` (from `data/examples/*.csv`), and try the examples (the commands below). Then remove them: `rm -r shorts/2026-01-0*`, `python3 tools/index.py remove --examples`, the rows of `data/concepts.md`, and retire the lesson about an example clip (`python3 tools/memory.py retire K008 "example clip, removed"`). Otherwise the night runs would publish or finish them.
4. Index your footage. The agent cannot choose a shot it has not seen, so the clips come first: `python3 tools/index.py scan <footage folder> --place <place> --tz <zone where you filmed>` reads every video's headers into the store, `data/machine.rl` (duration, date, size, rotation; no ffprobe; it creates the store when there is none). To look at a clip the agent needs frames: with ffmpeg installed nothing to set, otherwise set `config.json` → `frames_cmd` (`python3 tools/index.py` explains the contract; ask your agent to write one for your machine). Then let it look and tag: "look at the new clips and tag what you see" (`index.py frames <label>`, `index.py tag <label> <what> --at <from>-<to>`). Start with one outing, not the whole drive.
5. Open the folder in Claude Code. Edit `CLAUDE.md` → "The owners' rules" and `lessons/` to your own rules, and fill `data/concepts.md` and `data/facts.md` (the agent can draft concepts from `python3 tools/index.py fresh <animal>`). Have your agent write a renderer for your machine and set it as `config.render_cmd` (see "Not included").
6. Connect YouTube when you want real scheduled uploads and the numbers: follow [docs/youtube.md](docs/youtube.md) (a Google Cloud project, a Desktop OAuth client in `~/.config/yt-agent/`, `python3 tools/yt.py auth`, then `whoami`). Then set `config.json` → `"uploader": "python3 tools/yt.py upload"` and `"publish_mode": "youtube"`. Until then, `publish` hands the files off for you to post.
7. Say **"make a Short"** and do it together a few times. The agent follows `make-short`; you correct it, and each correction becomes a lesson.
8. When that works, register the scheduled runs: [scheduled-tasks/README.md](scheduled-tasks/README.md). Start with the 04:00 Short run.

Python 3.10 or newer, standard library only. Try the state machine on the examples:

```
python3 tools/index.py init
python3 tools/short.py queue
python3 tools/short.py audit 2026-01-06
python3 tools/memory.py apply review --short 2026-01-06
python3 tools/memory.py recall shark
python3 tools/index.py fresh shark
python3 tools/run.py tools
```

## YouTube

`tools/yt.py` is the uploader and the numbers: `auth` (a one-time browser sign-in; the token stays in `~/.config/yt-agent/`), `whoami` (the setup check), `upload <folder> <publish_at> [--replace <id>]` (private and scheduled, then the thumbnail; what `short.py publish` runs), `stats --days 28` (our Shorts' views and first-seconds retention, for the insights run; each check is saved in `data/machine.rl` as a reading, so `views <id>` shows a Short's growth from check to check and `stats --show` the newest numbers with no API call) and `search "<query>"` (outside Shorts to study). Setup: [docs/youtube.md](docs/youtube.md).

## Not included, on purpose

- **A renderer.** How you cut, grade, stabilise and caption depends on your footage and your machine. Ask your agent to write one; set its command as `config.render_cmd` (it takes a Short's folder and writes `short.mp4` and `thumb.jpg` there; `python3 tools/short.py render <date>` runs it). Likewise `config.frames_cmd` when there is no ffmpeg.
- **Email.** If you want a morning email, have your agent add it with whatever mail access you use; `report_email` is there for it.
- **Music.** Where your tracks come from depends on your rights and your channel. Put files in a folder of your own and name them in `spec.json` → `music`; if you want a nightly music step (our 02:00 run picks songs that are popular now for the Shorts ahead), write it as a skill and add it after `night-insights` in `scheduled-tasks/insights-run.md`.

## Memory

Every session starts empty, so what the agent learns has to be written down and found again. `tools/memory.py` is
the one place it does both, with plain commands; the Cypher lives inside it as named questions.

| verb | what it does |
|---|---|
| `recall <thing>` | everything about a topic, animal, place, clip, Short date, lesson id or run: the lessons (subtopics included), the Shorts, the owners' comments, the journal notes that name it |
| `apply <step> --short <date>` | the lessons to read before a step: the owners' rules, then those about this Short's animal, place, clips and topics, then the rest by title; NEW marks one learned after the draft |
| `remember "<rule>" --title … --why … --topics … --steps … --kind …` | a new lesson. One with no topic is refused, and so is an unknown topic, with the nearest ones; a near-duplicate is shown and nothing is written unless `--new`, or `--replaces K###`, which retires the old one |
| `why K###` | where a lesson came from (the owners' words, the Shorts, the notes) and what it replaced or was replaced by |
| `check <date>`, `check --spec <file>` | whether a Short, or a hook before it is built, shows seconds, a scene or a song another Short already used (the audit runs it on every draft) |
| `topics`, `topics add` | the vocabulary, with lesson and note counts |
| `gaps` | the same fix noted twice on one topic (and whether a lesson has closed it, or did not hold), requests nobody answered, notes no run has read, comments open for days, lessons with no topic |
| `note <run> "<text>" [--to <run>] [--about <thing>,…] [--fix] [--ask]` | a journal note: what it is about (a Short's date, a lesson id, a clip, a topic), whether it records a fix, whether it is a request |
| `brief`, `retire` | the start-of-run brief and retiring a lesson, so the memory has one entry point |

What the agent writes stays in files: a lesson is a record in `lessons/`, a note a line in the journal, a topic a row
in `data/topics.tsv`. The graph links them (a note written `--about 2026-01-06,C0004,crop` is linked to that Short,
that clip and the topic `framing`, and to nothing its words happen to contain), and is rebuilt from the files whenever
one changes. Examples: [docs/graph.md](docs/graph.md#the-memory).

## Two kinds of data

Files where people need to read and diff; Relate where only machines write; no second copy.

- **Written by people and the agent:** lessons, a Short's `plan.json`, `spec.json`, `meta.json`, `review.json`,
  `upload.json`, `comments.json`, the journal, `data/topics.tsv`, `data/concepts.md`, `data/facts.md`,
  `playbook.md`, the briefs. Plain files: you read them, git shows what changed, the agent reads them with its own
  tools. The graph is rebuilt from them.
- **Written only by machines:** one permanent Relate store, `data/machine.rl`, in two parts: the footage index and
  what was seen in each clip (through `tools/index.py`), and our Shorts' YouTube numbers with their history (through
  `tools/yt.py stats`). Nobody reads these by hand, so they live only in the store; a TSV beside it would be one more
  thing to keep in sync. Read them with `python3 tools/index.py rows clips|tags`, `python3 tools/yt.py views <id>` and `stats --show`,
  or ask the store in Cypher (`tools/store.py` shows how). Every write builds the new store aside, reads it back,
  keeps one backup (`data/machine-backup.rl`) and swaps it in atomically. Coming from a version with two stores
  (`data/footage.rl`, `data/stats.rl`): `python3 tools/store.py merge-old` once.

## Graph and shot review

`tools/catalogue.py` builds a graph, the transient store, from the files and the permanent one (Shorts, shots, clips, places, animals,
comments, lessons) and answers questions the files can't answer quickly. `tools/shots.py` serves a page where you
comment on any shot of any Short; the review run reads your comments first. See [docs/graph.md](docs/graph.md).

## License

MIT, see [LICENSE](LICENSE).
