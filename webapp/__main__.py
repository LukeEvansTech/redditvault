"""``python -m webapp serve``: the pages, the phone's routes and the daily sync, on port 5000.
``python -m webapp sync [--full] [--no-notify]``: run one sync through the run ledger, then exit.
``python -m webapp push-test``: send a test alert to every registered phone.
``python -m webapp push-forget DEVICE``: remove one phone, by the characters push-test shows.
"""

import argparse
import json
import sys

from fieldkit import logs, push

from . import runtime, store
from .app import create_app
from .sync import sync_user_items


def main(argv: list[str] | None = None) -> int:
    """Sync the first (the only) user's saved items. Exit 0 on success, 1 on any error."""
    parser = argparse.ArgumentParser(prog="python -m webapp")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="serve the web app and run the scheduled syncs")
    sync = sub.add_parser("sync", help="run one sync of the saved items")
    sync.add_argument("--full", action="store_true", help="update items already stored")
    sync.add_argument(
        "--no-notify", action="store_true", help="send no alert if the sync fails"
    )
    sub.add_parser("push-test", help="send a test alert to every registered phone")
    forget = sub.add_parser("push-forget", help="remove one registered phone")
    forget.add_argument("device", help="the start of its token, as push-test shows")
    args = parser.parse_args(argv)
    logs.setup()

    if args.command == "serve":
        import uvicorn  # pylint: disable=import-outside-toplevel

        # 5000 is also what the image exposes and its health check reads
        uvicorn.run(
            create_app(), host="0.0.0.0", port=5000, log_config=None  # nosec B104
        )
        return 0
    create_app()
    if args.command == "push-test":
        results = push.test(runtime.db, runtime.common)
        print(push.report(results))
        return 0 if any(r.status == 200 for r in results) else 1
    if args.command == "push-forget":
        said = push.forget_device(runtime.db, args.device)
        print(said)
        return 0 if said == "removed" else 1
    user = store.find_user()
    if user is None:
        print("No user in the database: connect Reddit through the web app first.")
        return 1
    result = sync_user_items(user.id, args.full, alert=not args.no_notify)
    print(json.dumps(result))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
