"""Baseline (v8 schema). Replaces the 14 earlier incremental migrations.

Fresh database: creates every table. Existing v8 database (already at 20261221_01): nothing changes.
Databases older than v8: upgrade to v8 first (or run the app once with AUTO_CREATE=1), then `alembic stamp 20261221_01`.
"""
from alembic import op

from gympilot_core.database import Base

revision = "20261221_01"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    pass
