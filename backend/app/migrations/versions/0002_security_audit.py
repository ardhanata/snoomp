"""Add credential port/host-key columns and widen users.token_version."""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    cred_columns = {c["name"] for c in inspector.get_columns("credentials")}
    if "allowed_ports" not in cred_columns:
        op.add_column("credentials", sa.Column("allowed_ports", sa.JSON(), nullable=True))
    if "ssh_host_keys" not in cred_columns:
        op.add_column("credentials", sa.Column("ssh_host_keys", sa.JSON(), nullable=True))
    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column(
            "token_version",
            existing_type=sa.Integer(),
            type_=sa.BigInteger(),
            existing_nullable=False,
            existing_server_default="0",
        )


def downgrade() -> None:
    connection = op.get_bind()
    inspector = sa.inspect(connection)
    with op.batch_alter_table("users") as batch_op:
        batch_op.alter_column(
            "token_version",
            existing_type=sa.BigInteger(),
            type_=sa.Integer(),
            existing_nullable=False,
            existing_server_default="0",
        )
    cred_columns = {c["name"] for c in inspector.get_columns("credentials")}
    if "ssh_host_keys" in cred_columns:
        op.drop_column("credentials", "ssh_host_keys")
    if "allowed_ports" in cred_columns:
        op.drop_column("credentials", "allowed_ports")
