"""Opt-in match announcements and delivery records."""
from alembic import op
import sqlalchemy as sa

revision = '0153_football_announcements'
down_revision = '0152_football_presentation'
branch_labels = depends_on = None


def upgrade():
    for table, field in [('users', 'football_alerts'), ('football_matches', 'channel_requested'),
                         ('football_matches', 'subscribers_requested')]:
        op.add_column(table, sa.Column(field, sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table('football_announcements',
        sa.Column('match_id', sa.Integer(), sa.ForeignKey('football_matches.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('destination', sa.String(16), primary_key=True),
        sa.Column('chat_id', sa.String(128), primary_key=True),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('message_id', sa.BigInteger()))
    op.create_index('ix_football_announcements_status', 'football_announcements', ['status'])


def downgrade():
    op.drop_table('football_announcements')
    op.drop_column('football_matches', 'subscribers_requested')
    op.drop_column('football_matches', 'channel_requested')
    op.drop_column('users', 'football_alerts')
