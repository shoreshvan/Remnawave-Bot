"""Create football prediction tables."""

import sqlalchemy as sa
from alembic import op

revision = '0147_football_predictions'
down_revision = '0146_wallet_bonus_name'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        'football_matches',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('home_team', sa.String(100), nullable=False),
        sa.Column('away_team', sa.String(100), nullable=False),
        sa.Column('starts_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('prize_type', sa.String(16), nullable=False),
        sa.Column('prize_value', sa.Integer(), nullable=False),
        sa.Column('max_winners', sa.Integer(), nullable=False),
        sa.Column('home_goals', sa.Integer()),
        sa.Column('away_goals', sa.Integer()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("status IN ('open', 'drawn', 'void')", name='ck_football_match_status'),
        sa.CheckConstraint("prize_type IN ('days', 'traffic')", name='ck_football_match_prize_type'),
        sa.CheckConstraint('prize_value > 0 AND max_winners > 0', name='ck_football_match_prize'),
    )
    op.create_table(
        'football_predictions',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('match_id', sa.Integer(), sa.ForeignKey('football_matches.id', ondelete='CASCADE'), nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id', ondelete='CASCADE'), nullable=False),
        sa.Column('choice', sa.String(8), nullable=False),
        sa.Column('is_winner', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('match_id', 'user_id', name='uq_football_prediction_user'),
        sa.CheckConstraint("choice IN ('home', 'draw', 'away')", name='ck_football_prediction_choice'),
    )
    op.create_index('ix_football_predictions_match_id', 'football_predictions', ['match_id'])


def downgrade():
    op.drop_index('ix_football_predictions_match_id', table_name='football_predictions')
    op.drop_table('football_predictions')
    op.drop_table('football_matches')
