import pytest

from eris_monitor.testing import World


@pytest.fixture()
def world():
    w = World()
    yield w
    w.db.dispose()
