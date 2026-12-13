# RedditVault (redditsaveditems)

A FastAPI webapp. It connects Reddit by OAuth (the cluster gateway signs the
person in), syncs saved items into SQLite, and serves pages on the shared
fieldkit design for browsing, searching and marking items reviewed; Unsave marks
a row archived and archived rows are hidden unless asked. There are no API keys.
`webapp/phone.py` answers JSON for a phone app under `/api/v1` with the pages'
queries and writes; every word either shows lives in `webapp/words.py`, and
`tests/fixtures/phone/*.json` are its exact answers (`RECORD_PHONE=1` rewrites
them).

Status: active, last commit 2026-01-15 (feat: add unsave functionality).

## Key files / entry points

- `webapp/` — FastAPI app: `app.py` (factory), `views.py` (pages; the host and
  same-origin checks come from `fieldkit.guard`), `auth.py` (Reddit connect), `reddit.py` (the
  Reddit client over `fieldkit.net`, no Flask), `sync.py` (pulls saved items;
  `python -m webapp serve` is what the image runs;
  `python -m webapp sync [--full]` runs one sync; the app also runs one daily and on
  Sync now, all behind the run lock), `store.py` (SQLite through fieldkit.db),
  `categories.py`, `config.py`.
- `duplicates_to_unsave.md`, `services_to_review.md` — working notes generated
  from the data, not source.
- `Dockerfile`, `docker-compose.yml` — container build/run for the webapp.
- `saved_items.json`, `saved_items_categorized.json` — exported data snapshots
  (large, not meant to be edited by hand).

## Commands

```bash
docker-compose up --build   # run the webapp
# after changing requirements.in (the fieldkit pin lives there); keep the tag, not the commit,
# on the compiled fieldkit line, so Renovate moves both files together:
uv pip compile requirements.in -o webapp/requirements.txt --python-version 3.15
```
