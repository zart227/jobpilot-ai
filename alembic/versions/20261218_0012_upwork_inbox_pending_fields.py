"""Add platform and external chat identifier to Telegram inbox pending cards."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "20261218_0012"
down_revision = "20261103_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("telegram_inbox_pending")}
    if "platform" not in columns:
        op.add_column(
            "telegram_inbox_pending",
            sa.Column(
                "platform",
                sa.String(32),
                nullable=False,
                server_default=sa.text("'kwork'"),
            ),
        )
    if "external_thread_id" not in columns:
        op.add_column(
            "telegram_inbox_pending",
            sa.Column("external_thread_id", sa.String(255), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("telegram_inbox_pending")}
    if "external_thread_id" in columns:
        op.drop_column("telegram_inbox_pending", "external_thread_id")
    if "platform" in columns:
        op.drop_column("telegram_inbox_pending", "platform")
