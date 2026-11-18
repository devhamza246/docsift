"""corrections.reviewer and unique active sha256

Revision ID: 0002
Revises: 0001
"""
from alembic import op
import sqlalchemy as sa

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('corrections', sa.Column('reviewer', sa.String(length=128), nullable=True))
    op.create_index(
        'uq_documents_sha256_active', 'documents', ['sha256'], unique=True,
        postgresql_where=sa.text("status <> 'failed'"),
    )


def downgrade() -> None:
    op.drop_index('uq_documents_sha256_active', table_name='documents', postgresql_where=sa.text("status <> 'failed'"))
    op.drop_column('corrections', 'reviewer')
