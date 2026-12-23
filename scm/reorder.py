"""Reorder decisions: which supplier, when to order and how much.

Stock is reviewed once a week. An order placed now must cover demand until the *next* review's
order could arrive, so the protected period is lead time + review interval.

    safety stock  = z * sqrt(forecast error variance + daily demand^2 * lead time variance)
    reorder point = forecast over the protected period + safety stock
    order size    = economic order quantity, rounded up to the supplier's minimum and pack size
    yearly cost   = purchases + rejects + ordering + holding (cycle stock and safety stock)

The cheapest *yearly cost* wins, so a low price can lose to a supplier who is slow or unreliable.
"""
from __future__ import annotations

import math
from datetime import date, timedelta
from statistics import NormalDist

import numpy as np
import pandas as pd

from . import db

REVIEW_DAYS = 7
SERVICE = {"A": 0.98, "B": 0.95, "C": 0.90}     # chance of not running out in an order cycle, by ABC class
MAX_COVER_DAYS = 90                             # never buy more than this unless the minimum order forces it
MIN_DELIVERIES = 6                              # below this a supplier's record is blended with its other products
# The manual rule used as a comparison: order a month's worth from the lowest quote once stock
# falls below the quoted lead time plus two weeks.
FIXED_RULE = {"buffer_days": 14, "cover_days": 30}


def round_up(qty, moq, pack):
    """Round up to a multiple of the pack size that also meets the minimum order."""
    return np.ceil(np.maximum(qty, moq) / pack) * pack


def lead_times(conn, before: str | None = None) -> pd.DataFrame:
    """Expected lead time, its spread and reject rate for each supplier-product pair.

    Actual deliveries are compared with the quote. A pair with few deliveries leans on the
    supplier's overall record, and a supplier with no record is assumed to keep its quote +/- 25%.
    """
    before = before or "9999-12-31"
    terms = db.query(conn, "SELECT * FROM supplier_products ORDER BY supplier_id, product_id")
    past = db.query(conn, """
        SELECT v.supplier_id, v.product_id, 1.0 * v.lead_days / MAX(sp.quoted_lead_days, 1) AS ratio
        FROM v_po_lines v JOIN supplier_products sp USING (supplier_id, product_id)
        WHERE v.completed_date < ? AND v.status = 'received'""", (before,))
    rejects = db.query(conn, """
        SELECT po.supplier_id, 1.0 * SUM(r.qty_rejected) / SUM(r.qty_accepted + r.qty_rejected) AS reject_rate
        FROM receipts r JOIN po_lines l USING (line_id) JOIN purchase_orders po USING (po_id)
        WHERE r.received_date < ? GROUP BY po.supplier_id""", (before,))

    past["ratio"] = past["ratio"].astype(float)
    overall = past.groupby("supplier_id")["ratio"].agg(s_mean="mean", s_sd="std", s_n="count").reset_index()
    pair = past.groupby(["supplier_id", "product_id"])["ratio"].agg(p_mean="mean", deliveries="count").reset_index()
    out = (terms.merge(overall, on="supplier_id", how="left").merge(pair, on=["supplier_id", "product_id"], how="left")
           .merge(rejects, on="supplier_id", how="left"))
    out["deliveries"] = out["deliveries"].fillna(0).astype(int)
    out["reject_rate"] = out["reject_rate"].astype(float).fillna(0.0)
    s_mean = out["s_mean"].fillna(1.0)
    s_sd = out["s_sd"].where(out["s_n"] >= 3).fillna(0.25)
    weight = out["deliveries"] / (out["deliveries"] + MIN_DELIVERIES)
    ratio = weight * out["p_mean"].fillna(s_mean) + (1 - weight) * s_mean
    quoted = out["quoted_lead_days"].clip(lower=1)
    out["lead_mean"], out["lead_sd"] = quoted * ratio, quoted * s_sd
    return out.drop(columns=["s_mean", "s_sd", "s_n", "p_mean"])


def demand_over(cum: np.ndarray, column: np.ndarray, days: np.ndarray) -> np.ndarray:
    """Forecast total over the first `days` days; beyond the horizon it continues at the average rate."""
    horizon = len(cum)
    full = np.vstack([np.zeros(cum.shape[1]), cum])
    inside = np.clip(days, 0, horizon)
    lo = np.floor(inside).astype(int)
    hi = np.minimum(lo + 1, horizon)
    value = full[lo, column] + (inside - lo) * (full[hi, column] - full[lo, column])
    return value + np.maximum(days - horizon, 0) * full[-1, column] / horizon


def evaluate_options(options: pd.DataFrame, cum: np.ndarray, column: np.ndarray, error: tuple[float, float],
                     service: np.ndarray) -> pd.DataFrame:
    """Work out the stocking policy and yearly cost of buying each product from each of its suppliers.

    `options` needs lead_mean, lead_sd, reject_rate, unit_cost, moq, pack_size, order_cost, holding_rate.
    `column` says which column of `cum` (running forecast totals) belongs to each row.
    """
    o = options.copy()
    daily = np.maximum(cum[-1, column] / len(cum), 1e-6)
    period = o["lead_mean"].to_numpy() + REVIEW_DAYS
    demand = demand_over(cum, column, period)
    sigma = np.sqrt(error[0] * demand + error[1] * demand ** 2 + (daily * o["lead_sd"].to_numpy()) ** 2)
    z = np.array([NormalDist().inv_cdf(s) for s in service])
    o["safety_stock"] = np.ceil(z * sigma)
    o["reorder_point"] = np.ceil(demand + o["safety_stock"])

    yearly = daily * 365
    usable = 1 - o["reject_rate"].clip(upper=0.9)
    holding = o["holding_rate"] * o["unit_cost"]
    eoq = np.sqrt(2 * yearly * o["order_cost"] / holding)
    o["order_size"] = round_up(np.minimum(np.maximum(eoq, daily * REVIEW_DAYS), daily * MAX_COVER_DAYS) / usable,
                               o["moq"], o["pack_size"]).astype(int)
    o["daily_demand"], o["lead_demand"] = daily, demand
    o["purchase_cost"] = yearly * o["unit_cost"] / usable
    o["ordering_cost"] = yearly / usable / o["order_size"] * o["order_cost"]
    o["holding_cost"] = holding * (o["order_size"] / 2 + o["safety_stock"])
    o["yearly_cost"] = o["purchase_cost"] + o["ordering_cost"] + o["holding_cost"]
    return o


def supplier_options(conn) -> pd.DataFrame:
    """Every supplier for every product, costed. `best` marks the cheapest per product."""
    from .forecasting import cumulative, latest
    run = latest(conn)
    if run is None:
        raise ValueError("Run a forecast first.")
    ids, cum = cumulative(conn)
    options = (lead_times(conn)
               .merge(db.query(conn, "SELECT supplier_id, name AS supplier, order_cost FROM suppliers"), on="supplier_id")
               .merge(db.query(conn, "SELECT product_id, holding_rate FROM products"), on="product_id")
               .merge(db.query(conn, "SELECT product_id, abc FROM v_abc"), on="product_id"))
    options = options[options["product_id"].isin(ids)].reset_index(drop=True)
    column = options["product_id"].map({p: i for i, p in enumerate(ids)}).to_numpy(int)
    service = options["abc"].map(SERVICE).to_numpy()
    out = evaluate_options(options, cum, column, tuple(run["params"]["window_error"]), service)
    out["service_level"] = service
    out["best"] = out.index.isin(out.groupby("product_id")["yearly_cost"].idxmin())
    return out


def recommend(conn, options: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per product: its status today and, where needed, what to order."""
    from .forecasting import cumulative
    options = supplier_options(conn) if options is None else options
    r = db.query(conn, "SELECT * FROM v_inventory").merge(options[options["best"]].drop(columns=["best", "unit_cost"]),
                                                         on="product_id")
    cost = options.loc[options["best"], ["product_id", "unit_cost"]].rename(columns={"unit_cost": "order_unit_cost"})
    r = r.merge(cost, on="product_id")

    shortfall = np.maximum(r["reorder_point"] - r["position"], 0) / (1 - r["reject_rate"].clip(upper=0.9))
    need = r["position"] <= r["reorder_point"]
    r["order_qty"] = np.where(need, round_up(np.maximum(r["order_size"], shortfall), r["moq"], r["pack_size"]), 0).astype(int)
    r["order_value"] = r["order_qty"] * r["order_unit_cost"]

    ids, cum = cumulative(conn)
    column = {p: i for i, p in enumerate(ids)}
    r["days_left"] = [days_until_empty(cum[:, column[p]], s) for p, s in zip(r["product_id"], r["on_hand"])]
    # Enough is on order, but the shelf will be empty before it arrives (or the delivery is overdue).
    until = (pd.to_datetime(r["next_delivery"]) - pd.Timestamp(db.scalar(conn, "SELECT as_of FROM v_as_of"))).dt.days
    chase = (r["on_order"] > 0) & (r["days_left"] < np.where(until >= 0, until, REVIEW_DAYS))
    surplus = r["position"] > r["reorder_point"] + 2 * r["order_size"]
    r["status"] = np.select([r["on_hand"] <= 0, need, chase, surplus],
                            ["Out of stock", "Order now", "Chase delivery", "Overstocked"], "Healthy")
    return r.sort_values(["days_left", "sku"]).reset_index(drop=True)


def days_until_empty(cum: np.ndarray, stock: float) -> float:
    """Days of selling the stock on hand will last, at the forecast rate."""
    if stock <= 0:
        return 0.0
    horizon, total = len(cum), cum[-1]
    if stock >= total:
        return min(horizon + (stock - total) / max(total / horizon, 1e-6), 999.0)
    k = int(np.searchsorted(cum, stock, side="right"))
    before = cum[k - 1] if k else 0.0
    return k + (stock - before) / max(cum[k] - before, 1e-9)


def simulate(conn, days: int = 168, runs: int = 20, seed: int = 0) -> pd.DataFrame | None:
    """Replay recent months under this policy and under the fixed rule, from the same starting stock.

    The policy only sees what was known at the time: the model and lead times are cut off at the start
    date and forecasts refresh weekly. Both policies face the same demand and the same delivery luck,
    drawn from each supplier's real record. Returns None when there is too little history.
    """
    from . import forecasting as fc
    h = fc.load_history(conn)
    start = len(h.dates) - days
    if start < fc.MIN_HISTORY + fc.HORIZON:
        return None
    past = h.upto(start)
    start_day = h.dates[start].date().isoformat()

    # True demand is unknown on stock-out days, so fill those with the weekday average around them.
    demand = pd.DataFrame(h.demand, index=h.dates)
    fill = demand.groupby(h.dates.day_of_week).transform(lambda s: s.rolling(9, min_periods=1, center=True).mean())
    demand = demand.fillna(fill).fillna(0).round().to_numpy()[start:]

    test = fc.backtest(past, folds=1)
    use_ml = fc.MODEL in test["names"]
    model = fc.train(past) if use_ml else None
    name = fc.MODEL if use_ml else fc.BASELINES[0]
    error = fc.error_model(test["actual"], test["predicted"][name], [7, 14, 28, 56])

    n = len(h.product_ids)
    column_of = {p: i for i, p in enumerate(h.product_ids)}
    options = (lead_times(conn, before=start_day)
               .merge(db.query(conn, "SELECT supplier_id, order_cost FROM suppliers"), on="supplier_id")
               .merge(db.query(conn, "SELECT product_id, holding_rate FROM products"), on="product_id"))
    columns = options["product_id"].map(column_of).to_numpy(int)
    abc = _abc(np.nansum(past.demand[-365:], axis=0) * h.price)
    service = np.array([SERVICE[c] for c in abc])[columns]
    actual = {s: g["ratio"].to_numpy(float) for s, g in db.query(conn, """
        SELECT v.supplier_id, 1.0 * v.lead_days / MAX(sp.quoted_lead_days, 1) AS ratio
        FROM v_po_lines v JOIN supplier_products sp USING (supplier_id, product_id)
        WHERE v.status = 'received'""").groupby("supplier_id")}

    on_hand = fc.closing_stock(conn, h.dates[start - 1:start], h.product_ids)[0]
    inbound = np.zeros((days + 400, n))
    for row in conn.execute("""SELECT l.product_id, r.received_date, r.qty_accepted FROM receipts r
                               JOIN po_lines l USING (line_id) JOIN purchase_orders po USING (po_id)
                               WHERE po.order_date < ? AND r.received_date >= ?""", (start_day, start_day)):
        inbound[(date.fromisoformat(row[1]) - h.dates[start].date()).days, column_of[row[0]]] += row[2]

    cheapest = options.loc[options.groupby("product_id")["unit_cost"].idxmin()]
    cheapest = cheapest.set_index(cheapest["product_id"].map(column_of)).sort_index()
    if len(cheapest) < n:
        return None                                    # a product has no supplier, so it cannot be replayed

    # Plans depend only on demand history, so each weekly plan is worked out once.
    plans = {"Forecast-based": {}, "Fixed rule": {}}
    reviews = [t for t in range(days) if h.dates[start + t].day_of_week == 0]
    for t in reviews:
        seen = h.upto(start + t + 1)
        units = fc.predict(model, seen) if use_ml else fc.baseline(name, seen)
        o = evaluate_options(options, np.maximum(units, 0).cumsum(axis=0), columns, error, service)
        best = o.loc[o.groupby("product_id")["yearly_cost"].idxmin()]
        plans["Forecast-based"][t] = best.set_index(best["product_id"].map(column_of)).sort_index()
        daily = fc._mean(seen.demand[-28:], fc._mean(seen.demand, 0.0))
        plans["Fixed rule"][t] = cheapest.assign(
            reorder_point=daily * (cheapest["quoted_lead_days"].to_numpy() + FIXED_RULE["buffer_days"]),
            order_size=round_up(daily * FIXED_RULE["cover_days"], cheapest["moq"], cheapest["pack_size"]))

    price = h.price
    results = []
    for policy, plan in plans.items():
        rng = np.random.default_rng(seed)
        stock = np.repeat(on_hand[None], runs, axis=0).astype(float)
        due = np.repeat(inbound[None], runs, axis=0)
        # the same draw per run, day and product is used by both policies
        luck = rng.random((runs, days, n))
        sold = lost = lost_margin = empty = value = premium = holding = ordering = orders = 0.0
        for t in range(days):
            stock += due[:, t]
            sales = np.minimum(stock, demand[t])
            stock -= sales
            shelf = plan[max((r for r in reviews if r <= t), default=reviews[0])]
            cost = shelf["unit_cost"].to_numpy()
            sold += sales.sum(); lost += (demand[t] - sales).sum()
            lost_margin += ((demand[t] - sales) * (price - cost)).sum()
            empty += (stock <= 0).sum()
            value += (stock * cost).sum()
            holding += (stock * cost * shelf["holding_rate"].to_numpy() / 365).sum()
            if t in plan:
                p = plan[t]
                position = stock + due[:, t + 1:].sum(axis=1)
                rop, size = p["reorder_point"].to_numpy(), p["order_size"].to_numpy()
                usable = 1 - p["reject_rate"].to_numpy()
                order = position <= rop
                short = np.maximum(rop - position, 0) / usable if policy == "Forecast-based" else 0
                qty = np.where(order, round_up(np.maximum(size, short), p["moq"].to_numpy(), p["pack_size"].to_numpy()), 0)
                for i in range(n):
                    if not order[:, i].any():
                        continue
                    record = actual.get(p["supplier_id"].iat[i], np.array([1.0]))
                    lead = np.maximum(1, np.round(p["quoted_lead_days"].iat[i] * np.quantile(record, luck[:, t, i]))).astype(int)
                    due[np.arange(runs), np.minimum(t + lead, due.shape[1] - 1), i] += np.floor(qty[:, i] * usable[i])
                # what a usable unit really costs, compared with the lowest quote
                extra = p["unit_cost"].to_numpy() / usable - cheapest["unit_cost"].to_numpy()
                premium += (qty * usable * extra).sum()
                ordering += (order * p["order_cost"].to_numpy()).sum()
                orders += order.sum()
        results.append({
            "Policy": policy, "Demand met": sold / (sold + lost),
            "Stock-out days": empty / runs / (days * n), "Average stock value": value / runs / days,
            "Order lines": orders / runs, "Ordering cost": ordering / runs, "Holding cost": holding / runs,
            "Lost margin": lost_margin / runs, "Rejects and price above lowest quote": premium / runs})
    out = pd.DataFrame(results)
    out["Total cost"] = out["Ordering cost"] + out["Holding cost"] + out["Lost margin"] + out["Rejects and price above lowest quote"]
    out.attrs.update(start=start_day, end=h.dates[-1].date().isoformat(), days=days, runs=runs)
    return out


def _abc(revenue: np.ndarray) -> np.ndarray:
    order = np.argsort(-revenue)
    before = np.cumsum(revenue[order]) - revenue[order]
    total = max(revenue.sum(), 1e-9)
    out = np.empty(len(revenue), dtype="<U1")
    out[order] = np.select([before < 0.80 * total, before < 0.95 * total], ["A", "B"], "C")
    return out


def expected_date(order_date: date, lead_mean: float) -> date:
    return order_date + timedelta(days=math.ceil(lead_mean))
