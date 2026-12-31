"""voice recognition: voiceprints, and the "who was that?" a command waits on

Revision ID: b7d3e5f19a20
Revises: 9c4e2a71d0b3
Create Date: 2026-12-31 20:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = 'b7d3e5f19a20'
down_revision: Union[str, None] = '9c4e2a71d0b3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'voiceprint',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('person_id', sa.Integer(), nullable=True),
        sa.Column('former_id', sa.Integer(), nullable=True),
        sa.Column('embedding', sa.LargeBinary(), nullable=False),
        sa.Column('model', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('source', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('voice_sample_id', sa.Integer(), nullable=True),
        sa.Column('command_id', sa.Integer(), nullable=True),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['former_id'], ['formerperson.id']),
        sa.ForeignKeyConstraint(['person_id'], ['person.id']),
        sa.ForeignKeyConstraint(['voice_sample_id'], ['voicesample.id']),
        sa.ForeignKeyConstraint(['command_id'], ['voicecommand.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('voiceprint', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_voiceprint_person_id'), ['person_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_voiceprint_former_id'), ['former_id'], unique=False)

    with op.batch_alter_table('voicecommand', schema=None) as batch_op:
        batch_op.add_column(sa.Column('asked_who', sqlmodel.sql.sqltypes.AutoString(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('voicecommand', schema=None) as batch_op:
        batch_op.drop_column('asked_who')
    with op.batch_alter_table('voiceprint', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_voiceprint_former_id'))
        batch_op.drop_index(batch_op.f('ix_voiceprint_person_id'))
    op.drop_table('voiceprint')
