# RedditVault

Browse and organize your Reddit saved items on the shared Redditvault design,
light and dark.

## Features

- **Connect Reddit** - Reddit OAuth fetches the tokens; the cluster gateway
  signs you in
- **Auto-sync** - Pulls all your saved posts and comments
- **Smart Categories** - Items grouped by topic (Self-Hosting, AI, Gaming, etc.)
- **Track Progress** - Mark items as reviewed
- **Search** - Find anything across all your saves
- **Shared design** - The same look as the other apps, with no CDN

## Access

The app has no sign-in of its own. Reach it only through an authenticating
gateway, or on localhost. The Docker examples below publish the port on
127.0.0.1 only; do not change that to a public address, because anyone who can
reach the port can read your saved items and create API keys.

The pages and the key routes also refuse any `Host` header that is not an
allowed host, which stops a hostile name that resolves to your machine from
reading the vault. By default the allowed hosts are `localhost`, `127.0.0.1`,
`[::1]` and the host of `REDDIT_REDIRECT_URI`. Set `ALLOWED_HOSTS` to a
comma-separated list of host names (no ports) to replace that list. `/health`,
`/metrics` and the API-key routes accept any host.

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
  ghcr.io/lukeevantech/redditvault:latest
```

### Run with Docker Compose

```yaml
services:
  redditvault:
    image: ghcr.io/lukeevantech/redditvault:latest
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
