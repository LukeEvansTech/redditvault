# RedditVault (redditsaveditems)

A FastAPI webapp. It connects Reddit by OAuth (the cluster gateway signs the
person in), syncs saved items into SQLite, and serves pages on the shared
fieldkit design for browsing, searching and marking items reviewed; Unsave marks
a row archived and archived rows are hidden unless asked. There are no API keys.
`webapp/phone.py` answers JSON for a phone app under `/api/v1` with the pages'
queries and writes; every word either shows lives in `webapp/words.py`, and
`tests/fixtures/phone/*.json` are its exact answers (`RECORD_PHONE=1` rewrites
them).

## Key files / entry points

- `webapp/` — FastAPI app: `app.py` (factory), `views.py` (pages; the host and
  same-origin checks come from `fieldkit.guard`), `auth.py` (Reddit connect), `reddit.py` (the
  Reddit client over `fieldkit.net`, no Flask), `sync.py` (pulls saved items;
  `python -m webapp serve` is what the image runs;
  `python -m webapp sync [--full]` runs one sync; the app also runs one daily and on
  Sync now, all behind the run lock), `store.py` (SQLite through fieldkit.db),
  `categories.py`, `config.py`.
- `Dockerfile`, `docker-compose.yml` — container build/run for the webapp.

## Commands

```bash
docker-compose up --build   # run the webapp
# after changing requirements.in (the fieldkit pin lives there); keep the tag, not the commit,
# on the compiled fieldkit line, so Renovate moves both files together:
uv pip compile requirements.in -o webapp/requirements.txt --python-version 3.15
```

## Review rules

The family's rules are in fieldkit's `APP.md`; these are the ones this app can break.

- **A failed sync is not an empty one.** A sync that cannot read Reddit records the error on
  its run and its `reddit` source; nothing stored is archived or removed because a read
  failed.
- **One sync at a time, and a restart does not cost one.** Every way a sync starts (the
  schedule, Sync now, the phone, connecting, the start-up catch-up) takes `runs.only`.
- **Alert on the age of the last success.** The cluster reads
  `redditvault_last_success_timestamp_seconds` from `/metrics`; nothing alerts on errors.
- **Unsave changes the person's Reddit account.** It is asked first, in the server's words,
  and a row is marked archived only after Reddit accepted the unsave.
- **Secrets never reach a log, a page, a return value or the repository**: the Reddit client
  secret, the stored tokens and `SECRET_KEY`.
- **The phone shows what the server says.** Every word is in `webapp/words.py`, and
  `tests/fixtures/phone/` holds each answer, kept equal to its route by a test.

## Where it differs from `APP.md`, on purpose

- **The package is `webapp/`**, not `redditvault/`, and its modules keep their names
  (`app.py`, `views.py`, `phone.py`, `store.py`, `sync.py`). Renaming would touch every import,
  the image and the deployment for no change in behaviour.
- **It has a session cookie.** `SessionMiddleware` carries the short OAuth state through
  Reddit's redirect, and a notice queued for the next page. The person's sign-in is still the
  gateway's; this is only the Reddit connect.
- **The command is `sync [--full]`**, not `sweep`: it is the word on the pages and the phone.
- **It sends nothing**: no alert, no mail. So there is no Notifications tab, no `push-test`,
  no `seen` table (items are stored, never announced) and `delivered` is the default.
- **Its settings keep their names**: `SECRET_KEY`, `DATABASE_URL`, `ALLOWED_HOSTS` and
  `REDDIT_*` have no `REDDITVAULT_` prefix, because the deployment sets them. The schedule's
  zone is `REDDITVAULT_TZ`, then `TZ`, then UTC.
- **The host check is closed by default**: with no `ALLOWED_HOSTS` it answers this machine's
  own names and the redirect address's host, never any host.
- **`requirements.txt` is under `webapp/`**, where the build and the tests read it.

## Not done yet

- **No `deploy/`.** The family's `release.sh` waits for a workflow named `docker-publish.yml`;
  this repository's is `build.yml`.
- **The image carries no version.** Nothing sets `APP_VERSION`, so the pages and the phone
  show `0.0.0-dev`. The build has to pass the release tag to the image.
