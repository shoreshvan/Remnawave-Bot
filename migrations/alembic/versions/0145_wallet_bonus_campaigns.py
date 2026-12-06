"""Time-limited wallet top-up bonuses."""
import sqlalchemy as sa
from alembic import op

revision = '0145_wallet_bonus'
down_revision = '0144_iranian_v530'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'wallet_bonus_campaigns',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('ends_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('minimum_kopeks', sa.BigInteger(), nullable=False),
        sa.Column('percent', sa.Integer(), nullable=False),
        sa.Column('gateways', sa.JSON(), nullable=False),
        sa.CheckConstraint('percent BETWEEN 1 AND 100 AND minimum_kopeks >= 0 AND ends_at > starts_at'),
    )
    op.create_index('ix_wallet_bonus_campaigns_ends_at', 'wallet_bonus_campaigns', ['ends_at'])


def downgrade() -> None:
    op.drop_table('wallet_bonus_campaigns')
