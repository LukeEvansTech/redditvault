"""What the web app and the sync code share in one process: the settings and the open database.

``create_app`` fills both; a second ``create_app`` (tests make one per test) replaces them.
"""

from pathlib import Path

from fieldkit.config import Common
from fieldkit.db import DB

# Where a relative DATABASE_URL lands: next to the package, as Flask put its instance folder.
INSTANCE_PATH = Path(__file__).resolve().parent.parent / "instance"

config: dict = {}
common: Common  # set by create_app
db: DB | None = None  # pylint: disable=invalid-name  # reassigned by create_app
