"""Add report_schedules table for scheduled emailed PDF reports."""
import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "report_schedules" not in inspector.get_table_names():
        op.create_table(
            "report_schedules",
            sa.Column("id", sa.String(), nullable=False),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("report_type", sa.String(), nullable=False),
            sa.Column("target_id", sa.String(), nullable=True),
            sa.Column("hcp_id", sa.String(), nullable=True),
            sa.Column("tenant_name", sa.String(), nullable=True),
            sa.Column("period", sa.String(), nullable=False),
            sa.Column("frequency", sa.String(), nullable=False),
            sa.Column("day_of_week", sa.Integer(), nullable=True),
            sa.Column("day_of_month", sa.Integer(), nullable=True),
            sa.Column("hour_wib", sa.Integer(), nullable=False),
            sa.Column("recipients", sa.JSON(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False),
            sa.Column("last_run_at", sa.DateTime(), nullable=True),
            sa.Column("last_status", sa.String(), nullable=True),
            sa.Column("last_error", sa.String(), nullable=True),
            sa.Column("created_by", sa.String(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if "report_schedules" in inspector.get_table_names():
        op.drop_table("report_schedules")
