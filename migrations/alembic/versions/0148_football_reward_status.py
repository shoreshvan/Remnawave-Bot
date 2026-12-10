"""Track fulfillment of football prizes."""

import sqlalchemy as sa
from alembic import op

revision = '0148_football_reward_status'
down_revision = '0147_football_predictions'
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table('football_predictions') as batch:
        batch.add_column(sa.Column('reward_status', sa.String(16)))
        batch.create_check_constraint(
            'ck_football_reward_status', "reward_status IS NULL OR reward_status IN ('pending', 'delivered')"
        )


def downgrade():
    with op.batch_alter_table('football_predictions') as batch:
        batch.drop_constraint('ck_football_reward_status', type_='check')
        batch.drop_column('reward_status')
