from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection


PROJECT_ROOT = Path(__file__).resolve().parents[2]
HEAD_REVISION = "0002_sprint3c_inventory"


def upgrade_database(connection: Connection, revision: str = "head") -> None:
    """Apply Alembic revisions using an explicitly supplied connection."""
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.attributes["connection"] = connection
    command.upgrade(config, revision)