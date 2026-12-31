"""meal planning: kept recipes and the meal plan

Revision ID: c4f8a2d61e57
Revises: b7d3e5f19a20
Create Date: 2026-12-31 22:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import sqlmodel


# revision identifiers, used by Alembic.
revision: str = 'c4f8a2d61e57'
down_revision: Union[str, None] = 'b7d3e5f19a20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'recipe',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('key', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('name', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('servings', sa.Integer(), nullable=False),
        sa.Column('minutes', sa.Integer(), nullable=True),
        sa.Column('ingredients', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('steps', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('model_id', sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('recipe', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_recipe_key'), ['key'], unique=True)

    op.create_table(
        'mealplan',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('day', sa.Date(), nullable=False),
        sa.Column('meal', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('dish', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('recipe_id', sa.Integer(), nullable=True),
        sa.Column('servings', sa.Integer(), nullable=False),
        sa.Column('person_id', sa.Integer(), nullable=True),
        sa.Column('status', sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column('cooked_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=True),
        sa.Column('created_at', sqlmodel.sql.sqltypes.UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(['person_id'], ['person.id']),
        sa.ForeignKeyConstraint(['recipe_id'], ['recipe.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('mealplan', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_mealplan_day'), ['day'], unique=False)
        batch_op.create_index(batch_op.f('ix_mealplan_person_id'), ['person_id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('mealplan', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_mealplan_person_id'))
        batch_op.drop_index(batch_op.f('ix_mealplan_day'))
    op.drop_table('mealplan')
    with op.batch_alter_table('recipe', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_recipe_key'))
    op.drop_table('recipe')
