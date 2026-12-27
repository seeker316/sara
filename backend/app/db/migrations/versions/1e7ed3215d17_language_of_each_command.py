"""language of each command

Revision ID: 1e7ed3215d17
Revises: bbb8f64afcc9
Create Date: 2026-12-27 16:25:06.849081

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = '1e7ed3215d17'
down_revision: Union[str, None] = 'bbb8f64afcc9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('voicecommand', schema=None) as batch_op:
        batch_op.add_column(sa.Column('language', sqlmodel.sql.sqltypes.AutoString(), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('voicecommand', schema=None) as batch_op:
        batch_op.drop_column('language')

