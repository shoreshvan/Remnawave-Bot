"""Match titles, team badges and manual prediction closure."""
from alembic import op
import sqlalchemy as sa

revision = '0152_football_presentation'
down_revision = '0151_football_modes'
branch_labels = depends_on = None


def upgrade():
    for name in ('title', 'home_badge', 'away_badge'):
        op.add_column('football_matches', sa.Column(name, sa.String(256)))
    op.add_column('football_matches', sa.Column('entries_closed', sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    for name in ('entries_closed', 'away_badge', 'home_badge', 'title'):
        op.drop_column('football_matches', name)
