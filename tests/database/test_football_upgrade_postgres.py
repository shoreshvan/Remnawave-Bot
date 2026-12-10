import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.database.models import User
from tests.database.test_retired_gateway_migration_postgres import _load
from tests.fixtures.postgres_db import postgres_engine


@pytest.mark.postgres
@pytest.mark.asyncio
async def test_exact_upgrade_preserves_existing_entry(postgres_database):
    migration = _load('0151_football_modes.py')
    async with postgres_engine(postgres_database, [User.__table__]) as engine:
        async with engine.begin() as conn:
            def exercise(db):
                with Operations.context(MigrationContext.configure(db)):
                    migration.downgrade()
                    db.execute(User.__table__.insert().values(id=1))
                    match = db.scalar(sa.text("""
                        INSERT INTO football_matches(home_team, away_team, starts_at, status, prize_type,
                            prize_value, max_winners) VALUES ('A','B',NOW(),'open','days',2,1) RETURNING id
                    """))
                    db.execute(sa.text("""
                        INSERT INTO football_predictions(match_id,user_id,choice) VALUES (:id,1,'draw')
                    """), {'id': match})
                    migration.upgrade()
                    row = db.execute(sa.text("""
                        SELECT prediction_mode, choice, exact_score FROM football_matches m
                        JOIN football_predictions p ON m.id=p.match_id WHERE m.id=:id
                    """), {'id': match}).one()
                    assert tuple(row) == ('outcome', 'draw', None)
                    db.execute(sa.text("UPDATE football_matches SET prediction_mode='exact' WHERE id=:id"), {'id': match})
                    with pytest.raises(RuntimeError, match='Archive'):
                        migration.downgrade()
            await conn.run_sync(exercise)
