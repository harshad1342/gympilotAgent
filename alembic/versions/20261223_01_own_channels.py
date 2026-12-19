"""v9: per-gym sending channels. WhatsApp shows the gym's own number; the daily report can use the gym's own mailbox."""
from alembic import op
import sqlalchemy as sa

revision = "20261223_01"
down_revision = "20261222_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    tables = set(insp.get_table_names())
    if "gym_whatsapp" in tables:
        have = {c["name"] for c in insp.get_columns("gym_whatsapp")}
        for name in ("display_phone", "verified_name"):
            if name not in have:
                op.add_column("gym_whatsapp", sa.Column(name, sa.String(), nullable=False, server_default=""))
    if "gym_mail" not in tables:
        op.create_table(
            "gym_mail",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("gym_id", sa.Integer, nullable=False, unique=True),
            sa.Column("host", sa.String, nullable=False),
            sa.Column("port", sa.Integer, nullable=False, server_default="587"),
            sa.Column("username", sa.String, nullable=False),
            sa.Column("password", sa.String, nullable=False),
            sa.Column("from_addr", sa.String, nullable=False),
        )


def downgrade() -> None:
    pass
