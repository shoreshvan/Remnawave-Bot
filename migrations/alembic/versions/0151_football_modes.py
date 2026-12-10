"""Exact-score matches and subscription prizes."""
from alembic import op
import sqlalchemy as sa

revision = '0151_football_modes'
down_revision = '0150_football_notifications'
branch_labels = depends_on = None


def upgrade():
    with op.batch_alter_table('football_matches') as b:
        b.drop_constraint('ck_football_match_prize_type', type_='check')
        b.create_check_constraint('ck_football_match_prize_type', "prize_type IN ('days','traffic','subscription')")
        b.add_column(sa.Column('prediction_mode', sa.String(12), nullable=False, server_default='outcome'))
        b.add_column(sa.Column('gift_tariff_id', sa.Integer()))
        b.create_foreign_key('fk_football_gift_tariff', 'tariffs', ['gift_tariff_id'], ['id'])
    op.add_column('football_predictions', sa.Column('exact_score', sa.String(5)))


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM football_matches WHERE prediction_mode='exact' OR prize_type='subscription'")):
        raise RuntimeError('Archive exact matches and subscription prizes before downgrade')
    op.drop_column('football_predictions', 'exact_score')
    with op.batch_alter_table('football_matches') as b:
        b.drop_constraint('fk_football_gift_tariff', type_='foreignkey')
        b.drop_column('gift_tariff_id')
        b.drop_column('prediction_mode')
        b.drop_constraint('ck_football_match_prize_type', type_='check')
        b.create_check_constraint('ck_football_match_prize_type', "prize_type IN ('days','traffic')")
