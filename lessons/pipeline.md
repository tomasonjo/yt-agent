# Lessons · The runs, the scripts and what breaks

One lesson per record. The format, the steps and the kinds: `README.md`. Read them through `python3 tools/lessons.py brief <run>` and `step <step>`, not whole.

### K010 · The review never reviews its own work
for: shorts · steps: review, publish · kind: rule · date: 2026-01-02 · about: handover
A Short is drafted by one night's run and reviewed by the next night's, in a fresh session that did not make it. Never approve a Short drafted in the same session.
Why: the session that made a Short sees what it meant, not what is on screen. A day's wait costs nothing when Shorts are scheduled weeks ahead.

### K011 · Hold after 3 rounds
for: shorts · steps: review · kind: rule · date: 2026-01-02 · about: handover
When three rounds of fixes do not make a Short good, or it needs something only the owners can settle, hold it with a note that says what is wrong and what it needs. A day without a Short is better than a Short that breaks an owners' rule.
Why: a fourth round is usually a new Short in disguise; the draft run can start that properly.

### K012 · Second time, make it permanent
for: shorts · steps: review, tools · kind: rule · date: 2026-01-02 · about: audit, journal
A fix noted a second time on one topic (the notes written with `--fix --about <topic>`; `python3 tools/memory.py gaps` counts them) moves up: into the skill step that would have caught it, or into a check in `short.py audit`, with a lesson for the reason.
Why: a journal note is read for two days; a check runs on every Short from now on.

### K013 · The approval covers exact files
for: shorts · steps: publish, tools · kind: gotcha · date: 2026-01-04 · about: publish
`approve` stores a signature of spec.json, plan.json and meta.json. Any change after it, even a title fix, puts the Short in "changed after approval" and `publish` refuses it until a review approves it again.
Why: an approved Short that is changed afterwards is not the Short that was reviewed.
