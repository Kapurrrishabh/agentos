"""enforce append-only triggers on audit_logs (Gate 1, G1-11 / B18)

Revision ID: c9d7e4f6a810
Revises: b8c6d3e5f709
Create Date: 2026-12-21

"""

from collections.abc import Sequence

from alembic import op

revision: str = "c9d7e4f6a810"
down_revision: str | Sequence[str] | None = "b8c6d3e5f709"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Pure DDL for offline --sql compatibility. Preserves existing audit_logs rows.
    # Deliberately omits IF NOT EXISTS so same-named weaker triggers fail closed.
    op.execute(
        """
        CREATE TRIGGER trg_audit_logs_no_replace
        BEFORE INSERT ON audit_logs
        WHEN EXISTS (SELECT 1 FROM audit_logs WHERE id = NEW.id)
        BEGIN
            SELECT RAISE(ABORT, 'AUDIT_LOG_APPEND_ONLY');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_logs_no_update
        BEFORE UPDATE ON audit_logs
        BEGIN
            SELECT RAISE(ABORT, 'AUDIT_LOG_APPEND_ONLY');
        END;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_logs_no_delete
        BEFORE DELETE ON audit_logs
        BEGIN
            SELECT RAISE(ABORT, 'AUDIT_LOG_APPEND_ONLY');
        END;
        """
    )


def downgrade() -> None:
    # Drops only the append-only triggers; never deletes or rewrites audit_logs rows.
    op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_no_replace;")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_no_update;")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_no_delete;")
