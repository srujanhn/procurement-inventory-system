import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scm import db, forecasting, seed   # noqa: E402

END = date(2026, 6, 30)


def new_db():
    conn = db.connect(":memory:")
    db.create_schema(conn)
    return conn


@pytest.fixture(scope="session")
def demo():
    """The full demo company with a forecast. Read-only: tests that write use `scratch`."""
    conn = new_db()
    seed.build(conn, end=END)
    forecasting.run(conn)
    return conn


@pytest.fixture
def scratch(demo):
    conn = db.connect(":memory:")
    demo.backup(conn)
    return conn


@pytest.fixture
def empty():
    return new_db()
