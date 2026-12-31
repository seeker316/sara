"""planner, round 2: important reminders, monthly and yearly repeats, summaries from a time

Revision ID: 9c4e2a71d0b3
Revises: 5d1c0f7a2b9e
Create Date: 2026-12-31 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = '9c4e2a71d0b3'
down_revision: Union[str, None] = '5d1c0f7a2b9e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('reminder', schema=None) as batch_op:
        batch_op.add_column(sa.Column('anchor_day', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('important', sa.Boolean(), nullable=False, server_default=sa.false()))
        batch_op.add_column(sa.Column('nags', sa.Integer(), nullable=False, server_default='0'))
        batch_op.add_column(sa.Column('nag_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True))

    with op.batch_alter_table('person', schema=None) as batch_op:
        batch_op.add_column(sa.Column('morning_queued_on', sa.Date(), nullable=True))
        batch_op.alter_column('morning_at', existing_type=sqlmodel.sql.sqltypes.AutoString(), existing_nullable=True,
                              server_default='05:00')
    # morning_at now means "from": the untouched default moves from 08:00 to 05:00
    op.execute("UPDATE person SET morning_at = '05:00' WHERE morning_at = '08:00'")


def downgrade() -> None:
    op.execute("UPDATE person SET morning_at = '08:00' WHERE morning_at = '05:00'")
    with op.batch_alter_table('person', schema=None) as batch_op:
        batch_op.alter_column('morning_at', existing_type=sqlmodel.sql.sqltypes.AutoString(), existing_nullable=True,
                              server_default='08:00')
        batch_op.drop_column('morning_queued_on')

    with op.batch_alter_table('reminder', schema=None) as batch_op:
        batch_op.drop_column('nag_at')
        batch_op.drop_column('nags')
        batch_op.drop_column('important')
        batch_op.drop_column('anchor_day')
