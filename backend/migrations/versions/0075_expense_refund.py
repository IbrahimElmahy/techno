import sqlalchemy as sa
from alembic import op

revision = "0075_expense_refund"
down_revision = "0074_care_commission"
branch_labels = None
depends_on = None


def upgrade() -> None:
    insp = sa.inspect(op.get_bind())
    cols = {c["name"] for c in insp.get_columns("voucher")}
    if "refund_of_id" not in cols:
        op.add_column("voucher", sa.Column("refund_of_id", sa.BigInteger(),
                                           sa.ForeignKey("voucher.id"), nullable=True))
        op.create_index("ix_voucher_refund_of_id", "voucher", ["refund_of_id"])


def downgrade() -> None:
    op.drop_index("ix_voucher_refund_of_id", table_name="voucher")
    op.drop_column("voucher", "refund_of_id")
