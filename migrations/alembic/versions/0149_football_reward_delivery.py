"""Persist prize application and its subscription target."""

import sqlalchemy as sa
from alembic import op

revision = '0149_football_reward_delivery'
down_revision = '0148_football_reward_status'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('football_predictions') as batch:
        batch.drop_constraint('ck_football_reward_status', type_='check')
        batch.add_column(sa.Column('reward_subscription_id', sa.Integer(), nullable=True))
        batch.create_foreign_key('fk_football_reward_subscription', 'subscriptions', ['reward_subscription_id'], ['id'], ondelete='SET NULL')
        batch.create_check_constraint('ck_football_reward_status', "reward_status IS NULL OR reward_status IN ('pending', 'applied', 'delivered')")


def downgrade():
    with op.batch_alter_table('football_predictions') as batch:
        batch.drop_constraint('ck_football_reward_status', type_='check')
        batch.drop_constraint('fk_football_reward_subscription', type_='foreignkey')
        batch.drop_column('reward_subscription_id')
        batch.create_check_constraint('ck_football_reward_status', "reward_status IS NULL OR reward_status IN ('pending', 'delivered')")
