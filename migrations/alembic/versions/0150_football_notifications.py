"""Track football result and reward notifications."""

import sqlalchemy as sa
from alembic import op

revision = '0150_football_notifications'
down_revision = '0149_football_reward_delivery'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column('football_predictions', sa.Column('result_notified_at', sa.DateTime(timezone=True)))
    op.add_column('football_predictions', sa.Column('reward_notified_at', sa.DateTime(timezone=True)))


def downgrade():
    op.drop_column('football_predictions', 'reward_notified_at')
    op.drop_column('football_predictions', 'result_notified_at')
