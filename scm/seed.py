"""Builds the demo company: a fictional distributor with two years of simulated trading.

Demand is simulated day by day and purchasing follows a simple manual rule (see reorder.FIXED_RULE),
so stock, late deliveries and stock-outs all come out of one consistent ledger.
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from . import db
from .reorder import FIXED_RULE, round_up

DAYS = 730
FUTURE_PROMO_DAYS = 56

# name, city, cost per order line, lead time vs quote, lead time spread, reject rate, price vs average
SUPPLIERS = [
    ("Kaveri Trade Supply", "Bengaluru", 450, 1.00, 0.10, 0.004, 1.05),
    ("Northline Wholesale", "Delhi", 650, 1.25, 0.32, 0.020, 0.92),
    ("Sahyadri Industrial", "Pune", 500, 1.08, 0.16, 0.008, 1.00),
    ("Coromandel Goods", "Chennai", 520, 1.05, 0.14, 0.010, 0.99),
    ("Harbour Imports", "Mumbai", 1100, 1.18, 0.28, 0.025, 0.86),
    ("Deccan Direct", "Hyderabad", 420, 1.02, 0.12, 0.006, 1.03),
    ("Eastgate Distributors", "Kolkata", 700, 1.35, 0.38, 0.030, 0.90),
    ("Aravalli Components", "Jaipur", 480, 1.10, 0.20, 0.012, 0.97),
]
QUOTED_LEAD = [6, 14, 9, 10, 24, 7, 15, 11]

# category: (weekday profile Mon..Sun, seasonal swing, peak day of year, suppliers, products (name, price))
CATALOGUE = {
    "Electrical": ([1.1, 1.1, 1.05, 1.0, 1.1, 1.0, 0.65], 0.12, 300, [0, 1, 2, 4], [
        ("LED bulb 9W", 110), ("LED tube light 20W", 260), ("Extension board 4-way", 390),
        ("Modular switch", 65), ("Copper wire 1.5 sqmm 90m", 1650), ("MCB 16A", 210),
        ("Ceiling fan 1200mm", 1950), ("Rechargeable torch", 480)]),
    "Hardware": ([1.15, 1.1, 1.1, 1.05, 1.1, 1.0, 0.5], 0.10, 60, [2, 4, 5, 7], [
        ("Claw hammer", 340), ("Screwdriver set", 420), ("Measuring tape 5m", 160),
        ("Drill bit set", 560), ("Door hinge pair", 130), ("PVC pipe 1in 3m", 230),
        ("Teflon tape pack", 45), ("Padlock 50mm", 290)]),
    "Stationery": ([1.25, 1.15, 1.1, 1.0, 1.0, 0.9, 0.6], 0.38, 165, [0, 3, 6, 5], [
        ("A4 paper ream", 310), ("Ball pen box", 120), ("Notebook 200 pages", 75),
        ("Box file", 145), ("Stapler", 185), ("Whiteboard marker set", 160),
        ("Scientific calculator", 990), ("Sticky notes pack", 85)]),
    "Cleaning": ([1.0, 1.0, 1.0, 1.0, 1.05, 1.2, 0.75], 0.15, 290, [3, 5, 6, 7], [
        ("Floor cleaner 5L", 480), ("Handwash refill 1.5L", 220), ("Microfibre cloth pack", 199),
        ("Garbage bags roll", 95), ("Toilet cleaner 1L", 180), ("Mop with bucket", 1250),
        ("Dishwash liquid 2L", 340), ("Glass cleaner 500ml", 105)]),
    "Packaging": ([1.2, 1.15, 1.1, 1.05, 1.1, 0.9, 0.5], 0.30, 295, [1, 2, 3, 7], [
        ("Carton box medium", 38), ("Bubble wrap 50m", 720), ("Packing tape", 55),
        ("Stretch film roll", 410), ("Courier bags pack", 260), ("Label roll", 150),
        ("Tape dispenser", 320), ("Paper cushioning roll", 890)]),
}


def build(conn, end: date | None = None, days: int = DAYS, seed: int = 7) -> None:
    """Replace everything in the database with the demo company."""
    end = end or date.today() - timedelta(days=1)
    rng = np.random.default_rng(seed)
    start = end - timedelta(days=days - 1)
    dates = [start + timedelta(days=i) for i in range(days + FUTURE_PROMO_DAYS)]
    iso = [d.isoformat() for d in dates]

    products, terms, profile = [], {}, []
    for category, (weekday, swing, peak, supplier_ids, items) in CATALOGUE.items():
        for n, (name, price) in enumerate(items, 1):
            pid = len(products) + 1
            products.append((pid, f"{category[:3].upper()}-{n:03d}", name, category, price, 0.22))
            profile.append((weekday, swing * rng.uniform(0.7, 1.3), peak + rng.integers(-15, 16)))
            base = price * rng.uniform(0.58, 0.68)
            for s in rng.choice(supplier_ids, size=rng.integers(2, 4), replace=False):
                pack = 1 if price > 900 else int(rng.choice([5, 10, 12]))
                terms[(int(s), pid)] = dict(
                    cost=round(base * SUPPLIERS[s][6] * rng.uniform(0.97, 1.03), 2),
                    lead=max(2, int(QUOTED_LEAD[s] + rng.integers(-1, 3))),
                    moq=pack * int(rng.integers(1, 5)), pack=pack)

    n = len(products)
    price = np.array([p[4] for p in products])
    level = np.clip(rng.lognormal(2.9, 0.55, n) * (250 / price) ** 0.35, 2, 70)
    growth = rng.uniform(-0.15, 0.35, n)

    # Promotions: about five weeks a year per product, planned up to eight weeks ahead.
    discount = np.zeros((len(dates), n))
    promotions = []
    for i in range(n):
        day = int(rng.integers(10, 70))
        while day + 7 <= len(dates):
            pct = int(rng.choice([10, 15, 20, 25]))
            discount[day:day + 7, i] = pct
            promotions.append((i + 1, iso[day], iso[day + 6], pct))
            day += int(rng.integers(50, 105))

    with db.transaction(conn):
        db.clear(conn)
        for key, value in {"dataset": "demo", "currency": "₹"}.items():
            db.set_meta(conn, key, value)
        conn.executemany("INSERT INTO suppliers VALUES (?,?,?,?)",
                         [(i, s[0], s[1], s[2]) for i, s in enumerate(SUPPLIERS, 1)])
        conn.executemany("INSERT INTO products VALUES (?,?,?,?,?,?)", products)
        conn.executemany("INSERT INTO supplier_products VALUES (?,?,?,?,?,?)",
                         [(s + 1, p, t["cost"], t["lead"], t["moq"], t["pack"]) for (s, p), t in terms.items()])
        conn.executemany("INSERT INTO promotions (product_id, start_date, end_date, discount_pct) VALUES (?,?,?,?)",
                         promotions)

        cheapest = [min((s for s, p in terms if p == i + 1), key=lambda s: terms[(s, i + 1)]["cost"])
                    for i in range(n)]
        options = [[s for s, p in terms if p == i + 1] for i in range(n)]
        stock = np.ceil(level * 35).astype(int)
        on_order = np.zeros(n, int)
        sold = np.zeros((days, n), int)
        in_stock = np.zeros((days, n), bool)
        arrivals: dict[int, list] = {}
        conn.executemany("INSERT INTO stock_movements (product_id, movement_date, kind, qty) VALUES (?,?,'opening',?)",
                         [(i + 1, iso[0], int(stock[i])) for i in range(n)])

        for t in range(days):
            today = dates[t]
            for line_id, i, accepted, rejected in arrivals.pop(t, []):   # goods in, before trading
                conn.execute("INSERT INTO receipts (line_id, received_date, qty_accepted, qty_rejected) "
                             "VALUES (?,?,?,?)", (line_id, iso[t], accepted, rejected))
                stock[i] += accepted
                on_order[i] -= accepted + rejected

            doy = today.timetuple().tm_yday
            season = np.array([1 + sw * np.cos(2 * np.pi * (doy - pk) / 365) for _, sw, pk in profile])
            weekday = np.array([w[today.weekday()] for w, _, _ in profile])
            mean = level * (1 + growth * t / 365) * season * weekday * (1 + 0.028 * discount[t])
            demand = rng.negative_binomial(8, 8 / (8 + mean))
            sold[t] = np.minimum(demand, stock)
            stock -= sold[t]
            in_stock[t] = stock > 0
            conn.executemany("INSERT INTO stock_movements (product_id, movement_date, kind, qty) VALUES (?,?,'sale',?)",
                             [(i + 1, iso[t], -int(sold[t, i])) for i in range(n) if sold[t, i]])

            if today.weekday() == 0:                                     # weekly purchasing round
                recent = slice(max(0, t - 27), t + 1)
                daily = sold[recent].sum(axis=0) / np.maximum(in_stock[recent].sum(axis=0), 1)
                daily = np.where(in_stock[recent].any(axis=0), daily, level)
                basket: dict[int, list] = {}
                for i in range(n):
                    s = cheapest[i] if rng.random() < 0.6 else int(rng.choice(options[i]))
                    term = terms[(s, i + 1)]
                    if stock[i] + on_order[i] <= daily[i] * (term["lead"] + FIXED_RULE["buffer_days"]):
                        qty = int(round_up(daily[i] * FIXED_RULE["cover_days"], term["moq"], term["pack"]))
                        basket.setdefault(s, []).append((i, qty, term))
                for s, lines in basket.items():
                    _place(conn, rng, dates, t, s, lines, arrivals)
                    for i, qty, _ in lines:
                        on_order[i] += qty


def _place(conn, rng, dates, t, s, lines, arrivals) -> None:
    quoted = max(term["lead"] for _, _, term in lines)
    _, _, _, bias, spread, reject, _ = SUPPLIERS[s]
    actual = max(1, round(quoted * bias * rng.lognormal(0, spread)))
    po = conn.execute("INSERT INTO purchase_orders (supplier_id, order_date, expected_date) VALUES (?,?,?)",
                      (s + 1, dates[t].isoformat(), (dates[t] + timedelta(days=quoted)).isoformat())).lastrowid
    for i, qty, term in lines:
        line = conn.execute("INSERT INTO po_lines (po_id, product_id, qty_ordered, unit_cost) VALUES (?,?,?,?)",
                            (po, i + 1, qty, term["cost"])).lastrowid
        deliveries = [(actual, qty)]
        if qty >= 10 and rng.random() < 0.12:                            # split delivery
            first = int(qty * 0.6)
            deliveries = [(actual, first), (actual + int(rng.integers(2, 8)), qty - first)]
        for lead, part in deliveries:
            rejected = int(rng.binomial(part, reject))
            arrivals.setdefault(t + lead, []).append((line, i, part - rejected, rejected))
