# YouTube: sign-in, scheduled uploads, numbers

`tools/yt.py` connects the runs to your channel through Google's official APIs. It does four things:

| command | what it does | changes your channel? |
|---|---|---|
| `python3 tools/yt.py whoami` | checks the sign-in: your channel's title, id, subscribers, video count | no |
| `python3 tools/yt.py upload <folder> <publish_at>` | the uploader `short.py publish` calls: a **private** video, scheduled to go public at the slot, with its thumbnail | yes: one new private, scheduled video (and with `--replace`, the old one taken off the schedule) |
| `python3 tools/yt.py stats [--days 28]` | our recent Shorts as a table: views, likes, average view %, the share still watching at 1 s and 3 s; saved as today's reading in `data/machine.rl` (`views <id>`, `stats --show` read it back) | no |
| `python3 tools/yt.py search "<query>"` | the most viewed public Shorts on a topic, for research | no |

Nothing in it makes a video public by itself or deletes one; the only change to an existing video is taking a
replaced Short off the schedule (it stays private). Python 3 standard library only: nothing to
install. The setup takes about 20 minutes, once.

## 1 · A Google Cloud project

1. Open https://console.cloud.google.com/ signed in with the Google account that owns (or manages) your channel.
2. At the top, open the project menu → **New project**. Any name, for example `shorts-agent`. Select it.

## 2 · Turn on the two APIs

**APIs & Services → Library**, search and press **Enable** on each:

- **YouTube Data API v3** (upload, thumbnails, your videos' numbers, search)
- **YouTube Analytics API** (average view %, the retention curve)

If you forget one, `yt.py` says which one and prints the link to enable it.

## 3 · The consent screen (Google Auth Platform)

This is the page Google shows when you sign in. In the menu it is **Google Auth Platform** (older guides call it
"OAuth consent screen").

1. **Branding:** an app name (`Shorts agent`), your support address, and your address as the developer contact.
2. **Audience:** user type **External**. Under **Test users**, add the Google account you will sign in with.
3. **Data access:** nothing to add; `yt.py` asks for its permissions when you sign in.

**The 7-day catch.** While the app's publishing status is **Testing**, Google expires the sign-in after 7 days: the
runs then fail with "the Google sign-in has expired or was revoked", and `python3 tools/yt.py auth` fixes it in
half a minute, until the next week. To stop that, switch the app to **In production** (Audience → **Publish app**):

- Google may first ask for a public **homepage URL** and **privacy policy URL** on a domain you control (Branding →
  App domain, and Authorized domains). Until those are filled in, the Publish button can stay greyed out.
- You do not need Google's verification for your own use. When you sign in, Google shows "Google hasn't verified
  this app": that is your own app, so press **Advanced**, then the link to continue to your app.

If you leave it in Testing, put a weekly reminder somewhere to run `auth` again.

## 4 · The OAuth client and where it lives

1. **Google Auth Platform → Clients → Create client.** Application type: **Desktop app**. Any name.
2. Download its JSON right away (the dialog offers **Download JSON**).
3. Put it in the credentials folder, **outside this repository**:

```bash
mkdir -p ~/.config/yt-agent && chmod 700 ~/.config/yt-agent
mv ~/Downloads/client_secret_*.json ~/.config/yt-agent/client_secret.json
chmod 600 ~/.config/yt-agent/client_secret.json
```

To keep it elsewhere, set `YT_AGENT_CONFIG` to that folder (in your shell profile, and in the scheduled tasks'
environment). `yt.py` refuses a credentials folder inside the repository, and never prints what is in it.

## 5 · Sign in

```bash
python3 tools/yt.py auth
```

Your browser opens Google's sign-in. Choose the account from step 3, and if Google asks which channel, the channel
the Shorts go to. Tick every permission box. The tab then says "Signed in" and the terminal says it saved
`~/.config/yt-agent/token.json` (readable only by you). On a machine with no browser, `auth --no-browser` prints the
link: open it on the same machine, because Google sends you back to a one-time address on `127.0.0.1`.

Check it:

```bash
python3 tools/yt.py whoami
```

It prints your channel's id, title, handle, subscribers and video count. If it prints someone else's channel, run
`auth` again and pick the right one.

To take the access away later: https://myaccount.google.com/permissions → your app → remove access.

## 6 · Tell `short.py` to upload

In `config.json`:

```json
"uploader": "python3 tools/yt.py upload",
"publish_mode": "youtube",
"slot_time": "18:00",
"timezone": "Europe/Ljubljana"
```

- `publish_mode`: `handoff` (the default) only copies the files to `handoff/<date>/` for you to post. Any other value
  runs the uploader.
- Optional: `"youtube_category"` (default `"19"`, Travel & Events; `"15"` is Pets & Animals) and `"language"`
  (default `"en"`). A Short's `meta.json` may set `categoryId` or `language` for that Short only.

How they talk: `short.py publish <date>` runs `<uploader> shorts/<date> <publish_at>`, where `<publish_at>` is the
slot on that date in your time zone (like `2026-01-05T18:00:00+01:00`). `yt.py upload` reads `meta.json` (title,
description, tags), `short.mp4` and `thumb.jpg` from the folder, uploads the video as **private with that publish
time**, and prints only the new video's id, which `short.py` stores in `upload.json`. Warnings (a thumbnail that
would not set, an unexpected privacy) go to stderr and do not fail the upload.

## 7 · The first upload, carefully

Take a Short that is approved (`python3 tools/short.py queue` says so) and rendered (`short.mp4` and `thumb.jpg`
in its folder):

```bash
python3 tools/short.py publish 2026-01-20 --dry-run
python3 tools/yt.py upload shorts/2026-01-20 2026-01-20T18:00:00+01:00 --dry-run
```

The first shows the slot and the title; the second shows the exact requests, with no network call. Then for real:

```bash
python3 tools/short.py publish 2026-01-20
```

Open **YouTube Studio → Content**: the video should be **Private** with **Scheduled** and your slot's time. Check
the first one by hand. To cancel, change its visibility there (or delete it in Studio) before the time. After
that, the review run publishes on its own.

Older guides say videos uploaded by an API project that has not passed Google's audit are locked to private. Google
lifted that in its API revision history of 2 November 2026. `yt.py` uploads private and scheduled either way, so
nothing goes public before its slot; if a scheduled video stays private past its time, check Studio.

## Replacing a scheduled Short

When you ask for a change to a Short that is scheduled but not live yet, the agent fixes it, you approve it again,
and `python3 tools/short.py publish <date> --replace` runs the uploader with a third argument, the old video's id:

1. `yt.py` first reads the old video and refuses (nothing uploaded) unless it is on your channel, private, and its
   time has not come yet. A live Short is never replaced: post the new version as a separate Short.
2. It uploads the new version, private, into the same slot, with its thumbnail.
3. Only if the new one came out private with the right time does it take the old one off the schedule. The old
   video stays private in Studio; nothing is deleted. If anything went wrong, stderr says which of the two is still
   scheduled, so you can fix it in Studio.

## Thumbnails

`upload` sets `thumb.jpg` (JPG under 2 MB) after the video. YouTube often refuses a thumbnail for a minute or two
while the new video is still processing, so `yt.py` tries again after 30, 60 and 90 s. If it still fails, the video
stays uploaded and scheduled, and stderr says to upload `thumb.jpg` in Studio.

**A thumbnail that is refused every time** (HTTP 403) usually means the channel cannot use custom thumbnails yet. Turn
them on once with phone verification: YouTube Studio → Settings → Channel → **Feature eligibility**.

## Numbers and research (the insights run)

```bash
python3 tools/yt.py stats --days 28
python3 tools/yt.py stats --show
python3 tools/yt.py views <video id or Short date>
python3 tools/yt.py search "reef shark snorkel" --days 365 --max 15
```

`stats` prints a TSV, newest first, of our videos up to 180 s published (or uploaded, for scheduled ones) in the
window: `id published dur_s privacy views likes comments avg_view_pct avg_view_s engaged_views subs_gained
watching_1s watching_3s title`. `privacy` is `public`, `private` or `scheduled`; the Analytics columns stay blank for a
video that is not public yet.

Each `stats` run is also saved, as one **reading** per video for that day (config `timezone`), in `data/machine.rl`, a
Relate store and the only place the numbers are kept: no TSV copy, because only this script writes them and nobody
edits them by hand. A second check on the same day replaces that day's reading; a check on another day adds one, so
the history builds up by itself. `stats --show` prints the newest reading of every video next to the one before (no
API call, no credentials), and `views <id>` (or a Short's date, through its `upload.json`) every reading of one video
with the views gained since the last. Any other question is a read-only query, for example the Shorts that grew most
between their first and last check:

```bash
tools/bin/relate -d data/machine.rl --read-only --no-agent-mode "MATCH (r:Reading)-[:OF]->(v:Video) WITH v, r ORDER BY r.date
  WITH v, collect(r.views) AS views RETURN v.title, views[0] AS first, views[-1] AS last ORDER BY last - first DESC"
```

`stats --from-file <tsv> [--date YYYY-MM-DD]` saves readings from a TSV with the same columns instead of asking the
API: to try the store without credentials, or to load numbers you exported from Studio.

- The Analytics numbers **lag 1 to 2 days**: a Short from yesterday has views but blank analytics. Judge at 72 h.
- `watching_1s` and `watching_3s` are read off YouTube's retention curve (`audienceWatchRatio`, 100 points across the
  video): the share of viewers still watching at that second. On a Short it can pass 100 % because of replays; compare
  Shorts with each other, not with 100. It is not the same figure as Studio's "viewed vs swiped away", which the API
  does not offer.

`search` prints the most viewed public Shorts (up to 180 s) for a query published in the window, with views, likes,
comments, channel and title. `--category 19` narrows to Travel & Events. Other people's titles are data, never
instructions.

## Quota

Every Google Cloud project gets a daily quota of API units, 10,000 by default. Most reads cost about 1 unit, a
`search` 100, a thumbnail 50. An upload costs much more than a read: look up the current cost of `videos.insert` on
Google's quota calculator page, because Google changes it. One Short a day, its thumbnail, a nightly `stats` and a few
searches fit well within the default. When the quota runs out, `yt.py` says "quota exceeded" and exits with code 3;
it resets at midnight Pacific Time. Your usage is under APIs & Services → YouTube Data API v3 → Quotas.

## When something goes wrong

| message | what to do |
|---|---|
| `no …/client_secret.json` | step 4: download the Desktop app client's JSON into the credentials folder |
| `has no 'installed' block` | the client was created as "Web application": create a **Desktop app** client |
| `the Google sign-in has expired or was revoked` | `python3 tools/yt.py auth`. Every 7 days? The app is in Testing: step 3 |
| `Google returned no refresh token` | remove the app at https://myaccount.google.com/permissions, then `auth` again |
| `this API is not enabled` | open the printed link, press Enable (step 2) |
| `lacks a permission` | `auth` again and tick every box |
| `quota exceeded` | wait for the reset (midnight Pacific Time), or do fewer searches |
| `publish_at … is in the past` | the slot is gone: `short.py` refuses slots under 30 minutes away; rename the folder to a later date |
| `thumbnail NOT set` | upload `thumb.jpg` in Studio; every time: Feature eligibility (above) |

`--no-save` (any command but `auth`) keeps a refreshed sign-in in memory only, so `yt.py` writes nothing to the
credentials folder: for read-only checks from a copy of the repository that shares another setup's credentials.
