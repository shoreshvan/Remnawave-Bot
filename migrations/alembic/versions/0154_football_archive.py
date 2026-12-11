"""Hide removed matches while preserving cancellation notifications."""
import sqlalchemy as sa
from alembic import op

revision = '0154_football_archive'
down_revision = '0153_football_announcements'
branch_labels = depends_on = None


def upgrade():
    op.add_column('football_matches', sa.Column('archived', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column('football_matches', 'archived')
