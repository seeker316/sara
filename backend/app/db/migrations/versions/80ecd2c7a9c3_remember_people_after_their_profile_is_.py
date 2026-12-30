"""people: full names, and SARA remembering someone after their profile is deleted

Revision ID: 80ecd2c7a9c3
Revises: 16ead7daf51d
Create Date: 2026-12-31 00:55:34.015307

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = '80ecd2c7a9c3'
down_revision: Union[str, None] = '16ead7daf51d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('formerperson',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('first_name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('last_name', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
    sa.Column('deleted_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('formerperson', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_formerperson_name'), ['name'], unique=False)

    with op.batch_alter_table('bond', schema=None) as batch_op:
        batch_op.add_column(sa.Column('former_id', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('returned_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True))
        batch_op.create_index(batch_op.f('ix_bond_former_id'), ['former_id'], unique=False)
        batch_op.create_foreign_key('fk_bond_former_id_formerperson', 'formerperson', ['former_id'], ['id'])

    with op.batch_alter_table('person', schema=None) as batch_op:
        batch_op.add_column(sa.Column('first_name', sqlmodel.sql.sqltypes.AutoString(), nullable=False,
                                      server_default=''))
        batch_op.add_column(sa.Column('last_name', sqlmodel.sql.sqltypes.AutoString(), nullable=True))
        batch_op.add_column(sa.Column('name_asked_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True))
        batch_op.add_column(sa.Column('former_answered_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True))

    # people added before last names: their one name is the first name; SARA asks the last one
    op.execute("UPDATE person SET first_name = name")

    with op.batch_alter_table('personfact', schema=None) as batch_op:
        batch_op.add_column(sa.Column('former_id', sa.Integer(), nullable=True))
        batch_op.alter_column('person_id',
               existing_type=sa.INTEGER(),
               nullable=True)
        batch_op.create_index(batch_op.f('ix_personfact_former_id'), ['former_id'], unique=False)
        batch_op.create_foreign_key('fk_personfact_former_id_formerperson', 'formerperson', ['former_id'], ['id'])

    with op.batch_alter_table('profilechat', schema=None) as batch_op:
        batch_op.add_column(sa.Column('purpose', sqlmodel.sql.sqltypes.AutoString(), nullable=False,
                                      server_default='get_to_know'))

    with op.batch_alter_table('voicesample', schema=None) as batch_op:
        batch_op.add_column(sa.Column('former_id', sa.Integer(), nullable=True))
        batch_op.alter_column('person_id',
               existing_type=sa.INTEGER(),
               nullable=True)
        batch_op.create_index(batch_op.f('ix_voicesample_former_id'), ['former_id'], unique=False)
        batch_op.create_foreign_key('fk_voicesample_former_id_formerperson', 'formerperson', ['former_id'], ['id'])



def downgrade() -> None:
    # what was kept of deleted people has nowhere to go without them
    op.execute("DELETE FROM voicesample WHERE person_id IS NULL")
    op.execute("DELETE FROM personfact WHERE person_id IS NULL")
    op.execute("DELETE FROM bond WHERE former_id IS NOT NULL")
    with op.batch_alter_table('voicesample', schema=None) as batch_op:
        batch_op.drop_constraint('fk_voicesample_former_id_formerperson', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_voicesample_former_id'))
        batch_op.alter_column('person_id',
               existing_type=sa.INTEGER(),
               nullable=False)
        batch_op.drop_column('former_id')

    with op.batch_alter_table('profilechat', schema=None) as batch_op:
        batch_op.drop_column('purpose')

    with op.batch_alter_table('personfact', schema=None) as batch_op:
        batch_op.drop_constraint('fk_personfact_former_id_formerperson', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_personfact_former_id'))
        batch_op.alter_column('person_id',
               existing_type=sa.INTEGER(),
               nullable=False)
        batch_op.drop_column('former_id')

    with op.batch_alter_table('person', schema=None) as batch_op:
        batch_op.drop_column('former_answered_at')
        batch_op.drop_column('name_asked_at')
        batch_op.drop_column('last_name')
        batch_op.drop_column('first_name')

    with op.batch_alter_table('bond', schema=None) as batch_op:
        batch_op.drop_constraint('fk_bond_former_id_formerperson', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_bond_former_id'))
        batch_op.drop_column('returned_at')
        batch_op.drop_column('former_id')

    with op.batch_alter_table('formerperson', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_formerperson_name'))

    op.drop_table('formerperson')
