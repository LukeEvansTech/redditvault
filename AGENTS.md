# RedditVault (redditsaveditems)

A FastAPI webapp. It connects Reddit by OAuth (the cluster gateway signs the
person in), syncs saved items into SQLite, and serves pages on the shared
fieldkit design for browsing, searching and marking items reviewed; Unsave marks
a row archived and archived rows are hidden unless asked. There are no API keys.
`webapp/phone.py` answers JSON for a phone app under `/api/v1` with the pages'
queries and writes; every word either shows lives in `webapp/words.py` (a report's are beside
its figures in `webapp/reports.py`), and
`tests/fixtures/phone/*.json` are its exact answers (`RECORD_PHONE=1` rewrites
them).

Its only alert is a failed sync, sent to the phone through `notify.send` (no mail, no `seen`
table: items are stored, never announced). Its run command is `sync`, the word on its pages
and the phone, as fieldkit's `APP.md` allows an app that differs.

## Key files / entry points

- `webapp/` — FastAPI app: `app.py` (factory), `views.py` (pages; the host and
  same-origin checks come from `fieldkit.guard`), `auth.py` (Reddit connect), `reddit.py` (the
  Reddit client over `fieldkit.net`, no Flask), `sync.py` (pulls saved items;
  `python -m webapp serve` is what the image runs;
  `python -m webapp sync [--full] [--no-notify]` runs one sync; the app also runs one daily
  and on Sync now, all behind the run lock; `python -m webapp push-test` sends a test alert and
  `python -m webapp push-forget DEVICE` removes one phone), `store.py` (SQLite through fieldkit.db),
  `threads.py` (the copies of whole threads: joining a newer to an older, and the rows of
  `/item/<id>/copy`), `media.py` (the pictures and videos in those copies: which there are, and
  fetching each into `media/` beside the database), `reports.py` (the
  figures of `/reports` and `/api/v1/reports`; no day of saving or reviewing is recorded, so it
  shows no pace of either), `categories.py`, `config.py`.
- `Dockerfile`, `docker-compose.yml` — container build/run for the webapp.

## Commands

```bash
docker-compose up --build   # run the webapp
# after changing requirements.in (the fieldkit pin lives there); keep the tag, not the commit,
# on the compiled fieldkit line, so Renovate moves both files together:
uv pip compile requirements.in -o webapp/requirements.txt --python-version 3.15
# tests, as CI runs them:
uv venv --python 3.15 .venv && uv pip install -p .venv -r webapp/requirements.txt -r requirements-dev.txt
.venv/bin/pytest -q
# format only the files you changed: black rewrites webapp/categories.py, which is not black-clean
black <changed files>
```

## Review rules

The family's rules are in fieldkit's `APP.md`; these are the ones this app can break.

- **A failed sync is not an empty one.** A sync that cannot read Reddit records the error on
  its run and its `reddit` source; nothing stored is archived or removed because a read
  failed.
- **A copy never loses words.** Every sync ends by copying the threads that are due
  (`store.due_threads`): each saved item's whole thread once, and a young one again a week
  later. `threads.join` keeps from the older copy whatever Reddit now shows as deleted or
  removed. Reddit's `morechildren` caps its answers without saying so, so a comment it leaves
  out is asked for again before it counts as missing.
- **One bad thread never holds up the others, or the sync.** Each is put off to tomorrow before
  it is read, so a failure sends it to the back. A refused one (403, 404) is dropped after three
  tries. Any other failure is on the run as the source `threads`, so the run reads as partial,
  and three in a row (or ten refusals) stop the copying for that sync. A thread that fails part way keeps what was
  read.
- **Pictures and videos follow the same rule**, after the threads, as the source
  `pictures and videos`. A gallery holds 20 and may be gone whole, so it takes 25 refusals to stop. They come
  from Reddit's file servers, not its API, and only from there: for a picture on another site it
  is Reddit's preview that is kept. A file is written beside its place and moved there whole, so a
  file with its own name is a complete one. Reddit keeps a video's picture and sound apart; they
  are joined without re-encoding, and a video is kept without its sound only once Reddit has
  refused the sound three times. Fetching stops while less than `media.ROOM` is free: the database
  is on the same disk.
- **The pages saved posts link to go to the archive last**, as the source `linked pages`
  (`fieldkit.archive`): only their address and title. A failure there leaves the sync a success
  and the page waiting. An unsave takes a page not sent yet off the queue and leaves a sent one.
- **One sync at a time, and a restart does not cost one.** Every way a sync starts (the
  schedule, Sync now, the phone, connecting, the start-up catch-up) takes `runs.only`.
  The scheduled one waits for the lock (`runs.scheduled`); the others are refused at once.
- **A failed sync tells the phone at once.** A crash sends fieldkit's `notify.crashed`
  ("Problem: the sync crashed", the error's type only); a failure the sync reports (Reddit
  refused, the token is gone) sends "Problem: the sync failed" with the run's own error. Both
  go before the run is finished, so a ledger write that fails cannot silence them. The cluster
  reads `redditvault_last_success_timestamp_seconds` from `/metrics` as the net under them.
- **A tap on Unsave or Save again ends before the phone stops listening at 20 s**: inside
  `reddit.TAP_TIME`, token refresh included. It waits out only a short 429 and otherwise says
  Reddit is busy. A sync keeps its own, longer waits.
- **Unsave changes the person's Reddit account.** The page asks first, in the server's words;
  the phone's swipe does not, so there is a way back: `/api/v1/unsaved` lists what was unsaved,
  the latest first (the times are in the `unsaved` table, as `saved_items` must not change),
  and `/api/v1/items/<id>/save` saves one on Reddit again, as the "Save again on Reddit" button
  on an archived row of the page does. A row is marked archived only after
  Reddit accepted the unsave, and taken out of the archive only after it accepted the save.
- **Identify each item by its fullname.** A post and a comment can share the short ID
  `abc`. Keep the `saved_items` schema unchanged. Each user can have only one row per
  `reddit_id`, so the first item keeps the short ID as its key and the second uses its
  fullname (for example, `t1_abc`). A key never changes. Look up items from Reddit by
  fullname. Keep the row key in links, the phone's `id`, `unsaved` and `fk_archive`.
  Use `store.short_id` to match IDs in a copied thread. Every item route accepts a
  fullname. A short ID in an address selects only the row with that key.
- **Secrets never reach a log, a page, a return value or the repository**: the Reddit client
  secret, the stored tokens and `SECRET_KEY`.
- **The phone shows what the server says.** Every word is in `webapp/words.py`, or for Reports
  in the sections `webapp/reports.py` sends to both, and
  `tests/fixtures/phone/` holds each answer, kept equal to its route by a test.

## Where it differs from `APP.md`, on purpose

- **The package is `webapp/`**, not `redditvault/`, and its modules keep their names
  (`app.py`, `views.py`, `phone.py`, `store.py`, `sync.py`). Renaming would touch every import,
  the image and the deployment for no change in behaviour.
- **It has a session cookie.** `SessionMiddleware` carries the short OAuth state through
  Reddit's redirect, and a notice queued for the next page. The person's sign-in is still the
  gateway's; this is only the Reddit connect.
- **Its settings keep their names**: `SECRET_KEY`, `DATABASE_URL`, `ALLOWED_HOSTS` and
  `REDDIT_*` have no `REDDITVAULT_` prefix, because the deployment sets them. The schedule's
  zone is `REDDITVAULT_TZ`, then `TZ`, then UTC.
- **The host check is closed by default**: with no `ALLOWED_HOSTS` it answers this machine's
  own names and the redirect address's host, never any host.
- **`requirements.txt` is under `webapp/`**, where the build and the tests read it.

## Tell fieldkit what you build

When a change adds or alters something that does not come from fieldkit (a page part, a mail
part, a helper, an API shape, an alert, how a scheduled run behaves; on the phone a view, a
modifier or a setting), open an issue before you merge:

- server or web or mail: `gh issue create -R LukeEvansTech/fieldkit --label from-app`
- phone: `gh issue create -R LukeEvansTech/fieldkit-ios --label from-app`

Title: `<app>: <what it is>`. Body: what it does, the pull request, and which other apps could
use it. Do not wait for an answer; merge as usual.

fieldkit is a public repository: no personal data, prices, customer names or cluster internals
in the issue.

Not needed for wording, prompts, sources, version pins, or a fix inside logic only this app has.

## Not done yet

- **No `deploy/`.** The family's `release.sh` waits for a workflow named `docker-publish.yml`;
  this repository's is `build.yml`.
