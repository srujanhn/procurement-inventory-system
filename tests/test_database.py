from datetime import timedelta

import pytest

from scm import db, procurement as pr
from conftest import END


def product(conn, on_hand_min=50):
    return conn.execute("SELECT * FROM v_inventory WHERE on_hand >= ? ORDER BY product_id", (on_hand_min,)).fetchone()


def new_po(conn, qty=100):
    p = product(conn)
    supplier = db.scalar(conn, "SELECT supplier_id FROM supplier_products WHERE product_id = ?", (p["product_id"],))
    po = pr.create_po(conn, supplier, END, END + timedelta(days=7), [(p["product_id"], qty, 10.0)])
    return p, po, db.scalar(conn, "SELECT line_id FROM po_lines WHERE po_id = ?", (po,))


def stock(conn, product_id):
    return conn.execute("SELECT on_hand, on_order FROM v_inventory WHERE product_id = ?", (product_id,)).fetchone()


def status(conn, po):
    return db.scalar(conn, "SELECT status FROM purchase_orders WHERE po_id = ?", (po,))


def test_demo_stock_never_goes_negative(demo):
    lowest = db.scalar(demo, """SELECT MIN(level) FROM (
        SELECT SUM(SUM(qty)) OVER (PARTITION BY product_id ORDER BY movement_date) AS level
        FROM stock_movements GROUP BY product_id, movement_date)""")
    assert lowest == 0


def test_demo_ends_on_the_requested_day_with_nothing_received_later(demo):
    assert pr.as_of(demo) == END
    assert db.scalar(demo, "SELECT MAX(received_date) FROM receipts") <= END.isoformat()


def test_order_and_partial_deliveries_move_stock_and_status(scratch):
    p, po, line = new_po(scratch)
    pid, hand, ordered = p["product_id"], p["on_hand"], p["on_order"]
    assert tuple(stock(scratch, pid)) == (hand, ordered + 100)
    pr.receive(scratch, END, [(line, 60, 0)])
    assert status(scratch, po) == "partial"
    assert tuple(stock(scratch, pid)) == (hand + 60, ordered + 40)
    pr.receive(scratch, END + timedelta(days=9), [(line, 35, 5)])          # rejects never enter stock
    assert status(scratch, po) == "received"
    assert tuple(stock(scratch, pid)) == (hand + 95, ordered)
    assert db.scalar(scratch, "SELECT lead_days FROM v_po_lines WHERE line_id = ?", (line,)) == 9


def test_over_delivery_is_refused_and_changes_nothing(scratch):
    p, po, line = new_po(scratch)
    pr.receive(scratch, END, [(line, 60, 0)])
    with pytest.raises(ValueError, match="more than the quantity"):
        pr.receive(scratch, END, [(line, 41, 0)])
    assert stock(scratch, p["product_id"])["on_hand"] == p["on_hand"] + 60


def test_one_bad_line_undoes_the_whole_delivery(scratch):
    p, _, line = new_po(scratch)
    with pytest.raises(ValueError):
        pr.receive(scratch, END, [(line, 50, 0), (line, 51, 0)])
    assert stock(scratch, p["product_id"])["on_hand"] == p["on_hand"]


def test_late_delivery_booking_does_not_invent_days_without_sales(scratch):
    _, _, line = new_po(scratch)
    pr.receive(scratch, END + timedelta(days=30), [(line, 100, 0)])
    assert pr.as_of(scratch) == END


def test_delivery_before_order_date_is_refused(scratch):
    _, _, line = new_po(scratch)
    with pytest.raises(ValueError, match="before the order date"):
        pr.receive(scratch, END - timedelta(days=1), [(line, 10, 0)])


def test_cancelled_order_leaves_the_pipeline_and_takes_no_goods(scratch):
    p, po, line = new_po(scratch)
    pr.cancel_po(scratch, po)
    assert stock(scratch, p["product_id"])["on_order"] == p["on_order"]
    with pytest.raises(ValueError, match="cancelled"):
        pr.receive(scratch, END, [(line, 10, 0)])


def test_cannot_cancel_after_a_delivery(scratch):
    _, po, line = new_po(scratch)
    pr.receive(scratch, END, [(line, 10, 0)])
    with pytest.raises(ValueError):
        pr.cancel_po(scratch, po)


def test_cannot_sell_more_than_is_in_stock(scratch):
    p = product(scratch)
    with pytest.raises(ValueError, match="in stock"):
        pr.record_movement(scratch, p["product_id"], "sale", p["on_hand"] + 1, END)
    pr.record_movement(scratch, p["product_id"], "sale", p["on_hand"], END)
    assert stock(scratch, p["product_id"])["on_hand"] == 0


@pytest.mark.parametrize("lines", [[], [(1, 0, 5.0)], [(1, 5, 0)], [(1, 5, 5.0), (1, 6, 5.0)]])
def test_bad_orders_are_not_saved(scratch, lines):
    before = db.scalar(scratch, "SELECT COUNT(*) FROM purchase_orders")
    with pytest.raises(ValueError):
        pr.create_po(scratch, 1, END, END, lines)
    assert db.scalar(scratch, "SELECT COUNT(*) FROM purchase_orders") == before


def test_scorecard_counts_a_late_and_an_on_time_line(empty):
    empty.executescript("""
        INSERT INTO suppliers VALUES (1, 'S', '', 0);
        INSERT INTO products VALUES (1, 'A', 'A', 'c', 10, 0.2);
        INSERT INTO purchase_orders (po_id, supplier_id, order_date, expected_date)
            VALUES (1, 1, '2026-01-01', '2026-01-11'), (2, 1, '2026-02-01', '2026-02-11');
        INSERT INTO po_lines VALUES (1, 1, 1, 10, 5), (2, 2, 1, 10, 5);
        INSERT INTO receipts (line_id, received_date, qty_accepted, qty_rejected)
            VALUES (1, '2026-01-09', 10, 0), (2, '2026-02-15', 8, 2);""")
    row = empty.execute("SELECT * FROM v_supplier_scorecard").fetchone()
    assert row["on_time_rate"] == 0.5
    assert row["avg_lead_days"] == 11                                   # 8 and 14 days
    assert row["lead_days_variance"] == pytest.approx(9)
    assert row["reject_rate"] == pytest.approx(0.1)
    assert row["spend"] == 100


def test_abc_view_matches_python(demo):
    import numpy as np
    from scm.reorder import _abc
    v = db.query(demo, "SELECT * FROM v_abc ORDER BY product_id")
    assert v["abc"].tolist() == _abc(v["revenue"].to_numpy(np.float64)).tolist()
