"""Everything that changes orders or stock. Bad input raises ValueError with a message fit to show."""
from __future__ import annotations

import sqlite3
from datetime import date

import pandas as pd

from . import db
from .reorder import expected_date


def as_of(conn) -> date:
    return date.fromisoformat(db.scalar(conn, "SELECT as_of FROM v_as_of"))


def _insert_po(conn, supplier_id: int, order_date: date, expected: date, lines, source: str) -> int:
    if not lines:
        raise ValueError("Add at least one product to the order.")
    if expected < order_date:
        raise ValueError("The expected date is before the order date.")
    if len({product_id for product_id, _, _ in lines}) < len(lines):
        raise ValueError("Each product can appear only once on an order.")
    po_id = conn.execute(
        "INSERT INTO purchase_orders (supplier_id, order_date, expected_date, source) VALUES (?,?,?,?)",
        (int(supplier_id), order_date.isoformat(), expected.isoformat(), source)).lastrowid
    for product_id, qty, unit_cost in lines:
        if qty != int(qty) or qty <= 0:
            raise ValueError("Quantities must be whole numbers above zero.")
        if unit_cost <= 0:
            raise ValueError("Unit cost must be above zero.")
        conn.execute("INSERT INTO po_lines (po_id, product_id, qty_ordered, unit_cost) VALUES (?,?,?,?)",
                     (po_id, int(product_id), int(qty), float(unit_cost)))
    return po_id


def create_po(conn, supplier_id: int, order_date: date, expected: date, lines) -> int:
    """`lines` is a list of (product_id, quantity, unit_cost)."""
    with db.transaction(conn):
        return _insert_po(conn, supplier_id, order_date, expected, lines, "manual")


def create_from_recommendations(conn, picked: pd.DataFrame, order_date: date) -> list[int]:
    """Turn chosen recommendations into purchase orders, one per supplier. All are saved or none."""
    created = []
    with db.transaction(conn):
        for supplier_id, rows in picked.groupby("supplier_id"):
            lines = list(rows[["product_id", "order_qty", "order_unit_cost"]].itertuples(index=False, name=None))
            created.append(_insert_po(conn, supplier_id, order_date,
                                      expected_date(order_date, rows["lead_mean"].max()), lines, "recommendation"))
    if not created:
        raise ValueError("Select at least one product to order.")
    return created


def receive(conn, received: date, deliveries) -> None:
    """Book a delivery. `deliveries` is a list of (line_id, accepted, rejected), saved together or not at all.

    Database triggers add the accepted goods to stock and update the order status.
    """
    deliveries = [d for d in deliveries if d[1] or d[2]]
    if not deliveries:
        raise ValueError("Enter the quantity delivered.")
    if any(accepted < 0 or rejected < 0 for _, accepted, rejected in deliveries):
        raise ValueError("Quantities cannot be negative.")
    try:
        with db.transaction(conn):
            conn.executemany(
                "INSERT INTO receipts (line_id, received_date, qty_accepted, qty_rejected) VALUES (?,?,?,?)",
                [(int(line), received.isoformat(), int(ok), int(bad)) for line, ok, bad in deliveries])
    except sqlite3.IntegrityError as error:
        raise ValueError(f"{error}.") from error


def cancel_po(conn, po_id: int) -> None:
    with db.transaction(conn):
        changed = conn.execute("UPDATE purchase_orders SET status = 'cancelled' WHERE po_id = ? AND status = 'open'",
                               (int(po_id),)).rowcount
        if not changed:
            raise ValueError("Only an open order with no deliveries can be cancelled.")


def record_movement(conn, product_id: int, kind: str, qty: int, day: date, note: str = "") -> None:
    """Record a sale (positive quantity sold) or a stock adjustment (signed)."""
    if kind not in ("sale", "adjustment"):
        raise ValueError("Unknown movement type.")
    if qty == 0 or (kind == "sale" and qty < 0):
        raise ValueError("Enter a quantity above zero.")
    change = -int(qty) if kind == "sale" else int(qty)
    with db.transaction(conn):
        on_hand = db.scalar(conn, "SELECT on_hand FROM v_inventory WHERE product_id = ?", (int(product_id),))
        if on_hand + change < 0:
            raise ValueError(f"Only {on_hand:,} in stock.")
        conn.execute("INSERT INTO stock_movements (product_id, movement_date, kind, qty, note) VALUES (?,?,?,?,?)",
                     (int(product_id), day.isoformat(), kind, change, note.strip()))
