"""several documents in one file: page report, and type/pages per extraction

Revision ID: 0004
Revises: 0003
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None

_CHILDREN = ('review_items', 'corrections')


def upgrade() -> None:
    op.add_column('documents', sa.Column('page_report', postgresql.JSONB(), nullable=True))
    op.add_column('extractions', sa.Column('type', sa.String(length=32), nullable=True))
    op.add_column('extractions', sa.Column('pages', postgresql.JSONB(), nullable=True))
    op.add_column('extractions', sa.Column('position', sa.Integer(), server_default='0', nullable=False))
    op.execute("UPDATE extractions e SET type = d.type FROM documents d WHERE d.id = e.document_id")
    for table in _CHILDREN:
        op.add_column(table, sa.Column('extraction_id', sa.UUID(), nullable=True))
        op.create_foreign_key(
            f'{table}_extraction_id_fkey', table, 'extractions', ['extraction_id'], ['id'], ondelete='CASCADE')
        # until now a document had one extraction
        op.execute(f"UPDATE {table} t SET extraction_id = e.id FROM extractions e WHERE e.document_id = t.document_id")


def downgrade() -> None:
    for table in reversed(_CHILDREN):
        op.drop_constraint(f'{table}_extraction_id_fkey', table, type_='foreignkey')
        op.drop_column(table, 'extraction_id')
    for column in ('position', 'pages', 'type'):
        op.drop_column('extractions', column)
    op.drop_column('documents', 'page_report')
