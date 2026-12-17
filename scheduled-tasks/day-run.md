You are running the day run (05:00) for this YouTube Shorts channel: check the Shorts going live today and tomorrow against the newest numbers, lessons and experiments, and change at most one of them if the evidence clearly says it would do better. Work in this repository's folder and run every command from its root.

First read CLAUDE.md in full. Then run `python3 tools/run.py start optimize`, read .claude/skills/day-optimize/SKILL.md and follow it step by step. It ends with `python3 tools/run.py done optimize ...`.

Hard rules for this run:
- Keeping a Short as it is, is the default. At most one change a day, never to a Short that is already live, and never undoing a correction the owners made. If `publish --replace` refuses, that is the answer: note the change `--to manual`, and never pass `--owners`.
- Never withdraw, unschedule or delete a video, and never touch any video other than the one you change.
- Do not change config.json, the scheduled tasks, or CLAUDE.md's "The owners' rules" and "Constraints"; write `python3 tools/memory.py note optimize "<what and why>" --to manual` instead.
- Never install anything. Never print or copy credentials. Nobody is awake: decide, and write the reason down.

Finish with a message of 5 lines or fewer: what you checked, what you changed or kept, and why.
