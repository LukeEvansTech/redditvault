# RedditVault

Browse and organize your Reddit saved items on the shared Redditvault design,
light and dark.

## Features

- **Connect Reddit** - Reddit OAuth fetches the tokens; the cluster gateway
  signs you in
- **Auto-sync** - Pulls your saved posts and comments every day at 05:30, and on
  **Sync now**; the page shows when a sync is running, and **Runs** lists every sync
- **Smart Categories** - Items grouped by topic (Self-Hosting, AI, Gaming, etc.)
- **Track Progress** - Mark items as reviewed
- **Reports** - What is left to review, where saves come from, how old they are and how
  much of them is copied
- **Search** - Find anything across all your saves
- **Shared design** - The same look as the other apps, with no CDN

## Access

The app has no sign-in of its own. Reach it only through an authenticating
gateway, or on localhost. The Docker examples below publish the port on
127.0.0.1 only; do not change that to a public address, because anyone who can
reach the port can read your saved items.

Every route refuses any `Host` header that is not an allowed host (`fieldkit.guard`), which
stops a hostile name that resolves to your machine from reading the vault. The allowed hosts are
`localhost`, `127.0.0.1`, `[::1]` and the host of `REDDIT_REDIRECT_URI`, plus any in
`ALLOWED_HOSTS` (a comma-separated list of hostnames, no ports; write an international name in
its `xn--` form). A write must come from the app's own pages. `/health` and `/metrics` accept any
host.

## Quick Start

### Prerequisites

1. Create a Reddit app at <https://www.reddit.com/prefs/apps>
   - Type: **web app**
   - Redirect URI: `http://localhost:5050/auth/callback`

2. Note your `client_id` and `client_secret`

### Run with Docker

```bash
docker run -d \
  -p 127.0.0.1:5050:5000 \
  -v redditvault-data:/data \
  -e REDDIT_CLIENT_ID=your_client_id \
  -e REDDIT_CLIENT_SECRET=your_client_secret \
  -e REDDIT_REDIRECT_URI=http://localhost:5050/auth/callback \
  -e SECRET_KEY=$(openssl rand -hex 32) \
  ghcr.io/lukeevanstech/redditvault:latest
```

### Run with Docker Compose

```yaml
services:
  redditvault:
    image: ghcr.io/lukeevanstech/redditvault:latest
    ports:
      - "127.0.0.1:5050:5000"
    volumes:
      - ./data:/data
    environment:
      - REDDIT_CLIENT_ID=${REDDIT_CLIENT_ID}
      - REDDIT_CLIENT_SECRET=${REDDIT_CLIENT_SECRET}
      - REDDIT_REDIRECT_URI=http://localhost:5050/auth/callback
      - SECRET_KEY=${SECRET_KEY}
    restart: unless-stopped
```

## Environment Variables

- `REDDIT_CLIENT_ID`: Reddit app client ID. Required: Yes.
- `REDDIT_CLIENT_SECRET`: Reddit app client secret. Required: Yes.
- `REDDIT_REDIRECT_URI`: OAuth callback URL. Required: Yes.
- `SECRET_KEY`: Signs the OAuth state cookie (generate with
  `openssl rand -hex 32`). Required: Yes.
- `DATABASE_URL`: SQLite path (default: `sqlite:////data/reddit_saved.db`).
  Required: No.
- `REDDITVAULT_SCHEDULER`: `on` (default) runs the daily sync inside the app;
  `off`, `0`, `false` or `no` turns the in-app schedule off, for when the
  cluster CronJob does the syncing. Required: No.
- `REDDITVAULT_SCHEDULE`: cron expression for the daily sync (default:
  `30 5 * * *`). Required: No.
- `REDDITVAULT_TZ`: time zone the schedule is read in (default: `TZ`, then
  `UTC`). Required: No.
- `REDDITVAULT_ARCHIVE_TOKEN`: a raindrop.io token. With it, the page a saved
  post links to is sent there. It opens the whole account. Required: No.

## Syncing

With the schedule on, the app runs an incremental sync once a day and, when it
starts, one more if a scheduled time passed while it was down. **Sync now** and
connecting Reddit start a sync in the background and return at once. Every
trigger takes the same lock, so two syncs never overlap. A sync never
un-archives an item, and a failed sync is recorded as failed in the run ledger.

Each sync ends by copying the whole thread of every saved item that has no copy yet: the
post and every comment Reddit gives, compressed in the database. A thread under a month old
is copied once more a week later, and words since deleted on Reddit are kept from the first
copy. **Saved copy** on an item opens it. The first sync after an upgrade copies every
thread, which takes hours for a large vault; if it is cut off, the next sync carries on.

Then it fetches the pictures and videos in those copies, in posts and comments alike, into
`media/` beside the database, and the saved copy shows them. Allow a few megabytes a thread.
Fetching stops while less than 1.5 GB is free. Giphy reactions, embedded players (YouTube) and
the pages a post links to are not kept here.

With `REDDITVAULT_ARCHIVE_TOKEN` the sync ends by sending the address and title of the page
each saved post links to, to raindrop.io, which keeps a copy of the page. Links to Reddit, to a
picture or to a video are left out, and so are links inside a post's text or a comment. The first
sync sends those of every post still saved; one that fails is sent by the next sync. Unsaving a post leaves
the archive's copy alone. `/metrics` says when the oldest page still to be sent was queued
(`redditvault_archive_oldest_unsent_timestamp_seconds`, 0 for none).

There are no API keys. Besides its pages, `/health` and `/metrics`, the app
answers JSON for a phone app under `/api/v1` (`webapp/phone.py`): the same lists,
filters, words and writes as the pages, plus the sync's status and runs. The
gateway in front signs the phone in, as it signs in the browser; a write carries
the state the phone showed (`seen`) and a stale one is refused with 409. The
exact answers are in `tests/fixtures/phone/`.

A failed sync alerts the registered phones. A phone that has not opened the app for 90 days is
dropped at the next send and registers again when it is opened; `APNS_KEEP_DAYS` changes the
number of days, and `0` keeps every phone. `python -m webapp push-forget DEVICE` removes one
phone, named by the first characters of its token, which `python -m webapp push-test` shows.

## Development

```bash
# Clone
git clone https://github.com/LukeEvansTech/redditvault.git
cd redditvault

# Create .env
cp .env.example .env
# Edit .env with your Reddit credentials

# Run
docker-compose up --build
```

## License

MIT
