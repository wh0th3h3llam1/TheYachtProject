import os

import psycopg
import pytest
import pytest_asyncio

from eris import db
from eris.live import Hub
from eris.pipeline import Pipeline
from eris.store import Store

TEST_URL = os.environ.get("TEST_DATABASE_URL")


@pytest_asyncio.fixture
async def store():
    if not TEST_URL:
        pytest.skip("set TEST_DATABASE_URL to run database tests")
    with psycopg.connect(TEST_URL, autocommit=True) as c:
        c.execute("drop schema public cascade; create schema public;")
    pool = await db.open_pool(TEST_URL)
    info = await db.migrate(pool)
    yield Store(pool, has_rollup=info["timescaledb"])
    await pool.close()


@pytest_asyncio.fixture
async def pipeline(store):
    p = Pipeline(store, Hub())
    await p.warm_start()
    return p
