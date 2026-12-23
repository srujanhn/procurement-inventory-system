"""The hosted demo: each visitor has a private copy, and nothing reaches the local database file."""
from pathlib import Path

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

import ui
from scm import db

ROOT = Path(__file__).resolve().parent.parent
RECOMMENDED = "SELECT COUNT(*) FROM purchase_orders WHERE source = 'recommendation'"


@pytest.fixture
def visit(demo, tmp_path, monkeypatch):
    st.cache_data.clear()
    monkeypatch.setenv("SCM_DB", str(tmp_path / "must-not-exist.db"))
    monkeypatch.setattr(ui, "_demo_snapshot", lambda: demo.serialize())
    return lambda: AppTest.from_file(str(ROOT / "streamlit_app.py"), default_timeout=90).run()


def orders(app):
    return db.scalar(app.session_state.conn, RECOMMENDED)


def test_visitors_never_see_each_others_changes(visit, tmp_path):
    one, two = visit(), visit()
    one.switch_page("views/reorder.py").run()
    next(b for b in one.button if b.label == "Create purchase orders").click().run()
    assert not one.exception
    assert orders(one) > 0 and orders(two) == 0
    two.switch_page("views/reorder.py").run()
    assert not two.exception
    assert any(b.label == "Create purchase orders" for b in two.button)      # still has its own list to order
    assert orders(visit()) == 0                                             # and so does the next visitor
    assert not (tmp_path / "must-not-exist.db").exists()


def test_same_counts_but_different_data_are_not_mixed_up(visit):
    """Two visitors who each add one sale have equal row counts; their results must still differ."""
    one, two = visit(), visit()
    for app, qty in ((one, 1), (two, 2)):
        product = db.scalar(app.session_state.conn, "SELECT product_id FROM v_inventory WHERE on_hand > 100")
        app.session_state.conn.execute(
            "INSERT INTO stock_movements (product_id, movement_date, kind, qty) SELECT ?, as_of, 'sale', ? FROM v_as_of",
            (product, -qty))
        app.switch_page("views/inventory.py").run()
        table = app.dataframe[0].value.set_index("SKU")["In stock"]
        sku, left = app.session_state.conn.execute("SELECT sku, on_hand FROM v_inventory WHERE product_id = ?", (product,)).fetchone()
        assert table[sku] == left
