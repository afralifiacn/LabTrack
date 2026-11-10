"""Reproduce the exact pre-Sprint-3C schema from its frozen snapshot."""

from alembic import op

from migrations.legacy_schema import LEGACY_METADATA


revision = "0001_pre_alembic_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    LEGACY_METADATA.create_all(bind=op.get_bind(), checkfirst=False)


def downgrade() -> None:
    LEGACY_METADATA.drop_all(bind=op.get_bind(), checkfirst=False)