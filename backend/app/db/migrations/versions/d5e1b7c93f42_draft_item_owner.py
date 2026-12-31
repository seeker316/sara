"""whose a personal item on a draft is

Revision ID: d5e1b7c93f42
Revises: c4f8a2d61e57
Create Date: 2026-12-31 20:10:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd5e1b7c93f42'
down_revision: Union[str, None] = 'c4f8a2d61e57'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('draftitem', schema=None) as batch_op:
        batch_op.add_column(sa.Column('owner_id', sa.Integer(), nullable=True))
        batch_op.create_foreign_key('fk_draftitem_owner_id_person', 'person', ['owner_id'], ['id'])


def downgrade() -> None:
    with op.batch_alter_table('draftitem', schema=None) as batch_op:
        batch_op.drop_constraint('fk_draftitem_owner_id_person', type_='foreignkey')
        batch_op.drop_column('owner_id')
