"""v9: every subscription plan is sold for ONE billing cycle (monthly or yearly) at ONE price.

* Adds sub_plans.billing_cycle (default 'monthly').
* A plan that has a yearly price in annual_plan_prices becomes a YEARLY plan priced at that yearly amount.
  A plan without one stays MONTHLY at its existing price. The old monthly price of a converted plan is
  written to audit_logs (action PLAN_CONVERTED) before it is replaced.
* annual_plan_prices rows are removed once they have been folded in (the table itself is kept, unused).

The same conversion runs idempotently when the app starts, so a rolling deploy cannot leave a mixed plan behind.
"""
import json

from alembic import op
import sqlalchemy as sa

revision = "20261222_01"
down_revision = "20261221_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "sub_plans" not in tables:
        return
    columns = {c["name"] for c in inspector.get_columns("sub_plans")}
    if "billing_cycle" not in columns:
        op.add_column("sub_plans", sa.Column("billing_cycle", sa.String(), nullable=False, server_default="monthly"))
    if "annual_plan_prices" not in tables:
        return
    rows = bind.execute(sa.text(
        "SELECT p.id, p.price, a.price FROM annual_plan_prices a JOIN sub_plans p ON p.id = a.plan_id WHERE a.price > 0"
    )).fetchall()
    audit_ok = "audit_logs" in tables
    for plan_id, monthly, yearly in rows:
        bind.execute(sa.text("UPDATE sub_plans SET billing_cycle = 'yearly', price = :yearly WHERE id = :id"),
                     {"yearly": yearly, "id": plan_id})
        if audit_ok:
            bind.execute(sa.text(
                "INSERT INTO audit_logs (actor_role, action, entity, entity_id, before_json, after_json, created_at) "
                "VALUES ('SYSTEM', 'PLAN_CONVERTED', 'subscription_plan', :id, :before, :after, CURRENT_TIMESTAMP)"),
                {"id": str(plan_id), "before": json.dumps({"monthly_price": monthly, "yearly_price": yearly}),
                 "after": json.dumps({"billing_cycle": "yearly", "price": yearly})})
    bind.execute(sa.text("DELETE FROM annual_plan_prices"))


def downgrade() -> None:
    # Prices were merged into one value per plan; the previous monthly+yearly pairs cannot be rebuilt.
    op.drop_column("sub_plans", "billing_cycle")
