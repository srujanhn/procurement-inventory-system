"""Opens every page the way a browser session would and runs the main workflow."""
import pytest
from streamlit.testing.v1 import AppTest

from pathlib import Path
from scm import db

ROOT = Path(__file__).resolve().parent.parent
PAGES = ["overview", "reorder", "orders", "inventory", "forecast", "suppliers", "data"]


@pytest.fixture
def app(demo, tmp_path, monkeypatch):
    path = tmp_path / "app.db"
    target = db.connect(path)
    demo.backup(target)
    target.close()
    monkeypatch.setenv("SCM_DB", str(path))
    return AppTest.from_file(str(ROOT / "app.py"), default_timeout=90)


@pytest.mark.parametrize("page", PAGES)
def test_page_opens_without_errors(app, page):
    app.run()
    app.switch_page(f"views/{page}.py").run()
    assert not app.exception


def test_create_orders_from_recommendations(app):
    app.run()
    app.switch_page("views/reorder.py").run()
    button = next(b for b in app.button if b.label == "Create purchase orders")
    button.click().run()
    assert not app.exception
    assert "Created" in app.success[0].value
    conn = db.connect(db.db_path())
    assert db.scalar(conn, "SELECT COUNT(*) FROM purchase_orders WHERE source = 'recommendation'") > 0
