"""Support names for wallet bonus campaigns."""
import sqlalchemy as sa
from alembic import op

revision = '0146_wallet_bonus_name'
down_revision = '0145_wallet_bonus'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('wallet_bonus_campaigns', sa.Column('name', sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column('wallet_bonus_campaigns', 'name')
