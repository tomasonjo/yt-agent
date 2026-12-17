# The scheduled runs

Each file here is the whole prompt of one scheduled run. The prompts are thin on purpose: they name the skill to
follow and the hard rules of that run. The procedure lives in `.claude/skills/`, so the same skill works from a chat
("run the nightly review") and from a schedule, and you change it in one place.

| file | when | what it runs |
|---|---|---|
| `insights-run.md` | 02:00 | the `night-insights` skill |
| `short-run.md` | 04:00 | the `night-review` skill, then the `night-draft` skill, in one session |
| `day-run.md` | 05:00 (optional) | the `day-optimize` skill |

Start with none of them. Make a few Shorts with the agent in a chat first ("make a Short"), until the skills, the
audit and your renderer work. Then add the Short run, and the others when you want them.

## Claude Code desktop app

1. Open this folder as a project in the Claude Code desktop app.
2. Open **Scheduled tasks** and create a new task for each run.
3. Paste the contents of the prompt file as the task's prompt, choose the folder, set the time (daily, at the time above) and the model.
4. Run each task once by hand and read what it did (`python3 tools/run.py show`).

The tasks start only while the app is open and the computer is awake; a run that was missed starts at the next launch.
Keep the footage reachable (a drive that sleeps or unplugs at night stops the draft run).

## cron or launchd, with `claude -p`

Any scheduler can start a run in print mode, from the repo root, for example from cron at 04:00:

```
0 4 * * *  cd /path/to/yt-agent && mkdir -p data/runs && claude -p "$(cat scheduled-tasks/short-run.md)" --permission-mode acceptEdits >> data/runs/short-run.log 2>&1
```

Nobody is there to answer a permission prompt, so decide up front what an unattended run may do:
`.claude/settings.json` allows `Bash(python3 *)`; add the commands your renderer and uploader need, and let
`--permission-mode acceptEdits` cover file edits in the folder. A run that needs something not allowed stops at that
step, which is the safe failure. Skipping all permission checks is only for a machine or container you can throw away.

Two things we saw in unattended test runs:
- **Trust the folder once.** `.claude/settings.json` is ignored until the folder is trusted ("Ignoring 1
  permissions.allow entry ... this workspace has not been trusted"): open Claude Code in it interactively once and
  accept the trust dialog, or pass the same rules on the command line (`--allowedTools "Bash(python3 *)" Read Write
  Edit Glob Grep`).
- **Edits to the skills need their own permission.** `acceptEdits` did not cover `.claude/skills/`, so a run that
  wanted to add a line to `make-short` (a lesson learned twice) was refused and left a note `--to manual` instead.
  That is a reasonable default (you review recipe changes); to let the runs do it, allow `Edit(.claude/skills/**)`.
Check `claude --help` for the flags your version supports.
