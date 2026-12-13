"""``python -m webapp serve``: the pages, the phone's routes and the daily sync, on port 5000.
``python -m webapp sync [--full]``: run one sync through the run ledger, then exit."""

import argparse
import json
import sys

from . import store
from .app import create_app
from .sync import sync_user_items


def main(argv: list[str] | None = None) -> int:
    """Sync the first (the only) user's saved items. Exit 0 on success, 1 on any error."""
    parser = argparse.ArgumentParser(prog="python -m webapp")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="serve the web app and run the scheduled syncs")
    sync = sub.add_parser("sync", help="run one sync of the saved items")
    sync.add_argument("--full", action="store_true", help="update items already stored")
    args = parser.parse_args(argv)

    if args.command == "serve":
        import uvicorn  # pylint: disable=import-outside-toplevel

        # 5000 is also what the image exposes and its health check reads
        uvicorn.run(create_app(), host="0.0.0.0", port=5000)  # nosec B104
        return 0
    create_app()
    user = store.find_user()
    if user is None:
        print("No user in the database: connect Reddit through the web app first.")
        return 1
    result = sync_user_items(user.id, args.full)
    print(json.dumps(result))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
