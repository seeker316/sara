"""settings, whose shopping items are, and "no" as an answer

Revision ID: bbb8f64afcc9
Revises: 4c9a04561a56
Create Date: 2026-12-27 15:00:04.481026

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = 'bbb8f64afcc9'
down_revision: Union[str, None] = '4c9a04561a56'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('setting',
    sa.Column('key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('value', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
    sa.Column('updated_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
    sa.PrimaryKeyConstraint('key')
    )
    with op.batch_alter_table('shoppingitem', schema=None) as batch_op:
        batch_op.add_column(sa.Column('for_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_shoppingitem_for_id_person', 'person', ['for_id'], ['id'])
    with op.batch_alter_table('voicecommand', schema=None) as batch_op:
        batch_op.add_column(sa.Column('if_no', sqlmodel.sql.sqltypes.AutoString(), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('voicecommand', schema=None) as batch_op:
        batch_op.drop_column('if_no')
    with op.batch_alter_table('shoppingitem', schema=None) as batch_op:
        batch_op.drop_constraint('fk_shoppingitem_for_id_person', type_='foreignkey')
        batch_op.drop_column('for_id')

    op.drop_table('setting')
