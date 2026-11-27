"""The Lambda build (docs/lambda-plan.md): counts every instance shares, and attached files' bytes in S3."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"


def upgrade() -> None:
    op.create_table(
        "counters",
        sa.Column("key", sa.Text, primary_key=True),
        sa.Column("count", sa.Integer, nullable=False),
        sa.Column("started", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    in_progress = sa.text("status = 'in_progress'")
    op.create_index("messages_in_progress", "messages", ["conversation_id"], postgresql_where=in_progress)
    op.drop_column("files", "data")


def downgrade() -> None:
    op.execute("delete from files")  # their bytes are in S3, not here to put back
    op.add_column("files", sa.Column("data", sa.LargeBinary, nullable=False))
    op.drop_index("messages_in_progress", "messages")
    op.drop_table("counters")
