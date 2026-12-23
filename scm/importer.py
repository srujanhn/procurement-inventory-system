"""Replace the demo with your own data from CSV files.

Every file is checked before anything is written, and problems are reported with their row number.
"""
from __future__ import annotations



import pandas as pd

from . import db

# file -> {column: (type, default)}; a default of ... means the column is required
SPEC = {
    "suppliers": {"supplier": ("text", ...), "city": ("text", ""), "order_cost": ("number", 0)},
    "products": {"sku": ("text", ...), "name": ("text", ...), "category": ("text", ...),
                 "unit_price": ("positive", ...), "on_hand": ("count", ...), "holding_rate": ("positive", 0.22)},
    "supplier_products": {"supplier": ("text", ...), "sku": ("text", ...), "unit_cost": ("positive", ...),
                          "quoted_lead_days": ("count", ...), "moq": ("count1", 1), "pack_size": ("count1", 1)},
    "sales": {"date": ("date", ...), "sku": ("text", ...), "units": ("count1", ...)},
    "purchases": {"po_number": ("text", ...), "supplier": ("text", ...), "sku": ("text", ...),
                  "order_date": ("date", ...), "expected_date": ("date", ...), "qty": ("count1", ...),
                  "unit_cost": ("positive", ...), "received_date": ("date", None), "qty_rejected": ("count", 0)},
}
OPTIONAL = {"purchases"}
HELP = {
    "suppliers": "Who you buy from. order_cost is the fixed cost of placing one order line.",
    "products": "What you sell, with the stock you have today.",
    "supplier_products": "Which supplier sells what, at what price and promised lead time.",
    "sales": "Units sold per product per day. Leave out days with no sales. A year or more works best.",
    "purchases": "Past and open orders, one row per product. Leave received_date blank if it has not arrived.",
}
EXAMPLES = {
    "suppliers": ["Acme Supply,Pune,500"],
    "products": ["SKU-001,LED bulb 9W,Electrical,110,240,0.22"],
    "supplier_products": ["Acme Supply,SKU-001,68.5,7,20,10"],
    "sales": ["2026-01-02,SKU-001,14"],
    "purchases": ["PO-1001,Acme Supply,SKU-001,2026-01-05,2026-01-12,200,68.5,2026-01-13,2"],
}


class ImportProblem(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


def template(name: str) -> str:
    return "\n".join([",".join(SPEC[name])] + EXAMPLES[name]) + "\n"


def _clean(name: str, raw: pd.DataFrame, problems: list[str]) -> pd.DataFrame | None:
    raw = raw.rename(columns=lambda c: str(c).strip().lower())
    missing = [c for c, (_, default) in SPEC[name].items() if default is ... and c not in raw.columns]
    if missing:
        problems.append(f"{name}: missing column {', '.join(missing)}")
        return None
    if raw.empty:
        problems.append(f"{name}: the file has no rows")
        return None
    out = pd.DataFrame(index=raw.index)
    for column, (kind, default) in SPEC[name].items():
        text = (raw[column] if column in raw.columns else pd.Series("", index=raw.index)).fillna("").astype(str).str.strip()
        blank = text == ""
        if kind == "text":
            value, bad = text, pd.Series(False, index=raw.index)
        elif kind == "date":
            value = pd.to_datetime(text.where(~blank), format="%Y-%m-%d", errors="coerce")
            bad = value.isna() & ~blank
        else:
            value = pd.to_numeric(text.where(~blank), errors="coerce")
            low = {"number": 0, "count": 0, "count1": 1, "positive": 1e-9}[kind]
            whole = kind.startswith("count")
            bad = ~blank & (value.isna() | (value < low) | (value == float("inf")) | (whole & (value % 1 != 0)))
        need = {"date": "a date like 2026-01-31", "count": "a whole number, 0 or more", "count1": "a whole number, 1 or more",
                "positive": "a number above 0", "number": "a number, 0 or more", "text": "a value"}[kind]
        if default is ...:
            bad |= blank
        for row in raw.index[bad][:3]:
            problems.append(f"{name} row {row + 2}: {column} should be {need}, found '{text[row]}'")
        if bad.sum() > 3:
            problems.append(f"{name}: {bad.sum() - 3} more rows have the same problem in {column}")
        if default is not ... and default is not None:
            value = value.mask(blank, default)
        out[column] = value
    return out


def check(files: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    problems: list[str] = []
    data = {}
    for name in SPEC:
        if files.get(name) is None:
            if name not in OPTIONAL:
                problems.append(f"{name}: file is missing")
            continue
        data[name] = _clean(name, files[name].reset_index(drop=True), problems)
    if problems:
        raise ImportProblem(problems)

    def unique(name, columns):
        for row in data[name].index[data[name].duplicated(columns)][:3]:
            problems.append(f"{name} row {row + 2}: {' + '.join(columns)} is repeated")

    def known(name, column, parent, parent_column=None):
        bad = ~data[name][column].isin(data[parent][parent_column or column])
        for value in data[name].loc[bad, column].unique()[:3]:
            problems.append(f"{name}: {column} '{value}' is not in the {parent} file")

    unique("suppliers", ["supplier"]), unique("products", ["sku"]), unique("supplier_products", ["supplier", "sku"])
    known("supplier_products", "supplier", "suppliers"), known("supplier_products", "sku", "products")
    known("sales", "sku", "products")
    lonely = set(data["products"]["sku"]) - set(data["supplier_products"]["sku"])
    if lonely:
        problems.append(f"supplier_products: no supplier listed for {', '.join(sorted(lonely)[:5])}")
    if "purchases" in data:
        p = data["purchases"]
        unique("purchases", ["po_number", "sku"])
        known("purchases", "supplier", "suppliers"), known("purchases", "sku", "products")
        for row in p.index[p["expected_date"] < p["order_date"]][:3]:
            problems.append(f"purchases row {row + 2}: expected_date is before order_date")
        for row in p.index[p["received_date"] < p["order_date"]][:3]:
            problems.append(f"purchases row {row + 2}: received_date is before order_date")
        for row in p.index[p["qty_rejected"] > p["qty"]][:3]:
            problems.append(f"purchases row {row + 2}: qty_rejected is more than qty")
        for po, g in p.groupby("po_number"):
            if g["supplier"].nunique() > 1 or g["order_date"].nunique() > 1:
                problems.append(f"purchases: {po} has more than one supplier or order date")
    if problems:
        raise ImportProblem(problems)
    return data


def load(conn, files: dict[str, pd.DataFrame], currency: str = "₹") -> dict[str, int]:
    """Check the files, then replace all data in one step. Returns row counts."""
    data = check(files)
    iso = lambda d: d.date().isoformat()                                                    # noqa: E731
    with db.transaction(conn):
        db.clear(conn)
        db.set_meta(conn, "dataset", "imported")
        db.set_meta(conn, "currency", currency)
        supplier, product = {}, {}
        for r in data["suppliers"].itertuples():
            supplier[r.supplier] = conn.execute("INSERT INTO suppliers (name, city, order_cost) VALUES (?,?,?)",
                                                (r.supplier, r.city, float(r.order_cost))).lastrowid
        for r in data["products"].itertuples():
            product[r.sku] = conn.execute(
                "INSERT INTO products (sku, name, category, unit_price, holding_rate) VALUES (?,?,?,?,?)",
                (r.sku, r.name, r.category, float(r.unit_price), float(r.holding_rate))).lastrowid
        conn.executemany("INSERT INTO supplier_products VALUES (?,?,?,?,?,?)", [
            (supplier[r.supplier], product[r.sku], float(r.unit_cost), int(r.quoted_lead_days), int(r.moq), int(r.pack_size))
            for r in data["supplier_products"].itertuples()])

        first = data["sales"]["date"].min()
        received = pd.Series(dtype=float)
        if "purchases" in data:
            p = data["purchases"]
            for _, g in p.groupby("po_number", sort=False):
                po = conn.execute("INSERT INTO purchase_orders (supplier_id, order_date, expected_date, source) "
                                  "VALUES (?,?,?,'imported')",
                                  (supplier[g["supplier"].iat[0]], iso(g["order_date"].iat[0]),
                                   iso(g["expected_date"].max()))).lastrowid
                for r in g.itertuples():
                    line = conn.execute("INSERT INTO po_lines (po_id, product_id, qty_ordered, unit_cost) VALUES (?,?,?,?)",
                                        (po, product[r.sku], int(r.qty), float(r.unit_cost))).lastrowid
                    if pd.notna(r.received_date):
                        conn.execute("INSERT INTO receipts (line_id, received_date, qty_accepted, qty_rejected) VALUES (?,?,?,?)",
                                     (line, iso(r.received_date), int(r.qty - r.qty_rejected), int(r.qty_rejected)))
            done = p[p["received_date"].notna()]
            if len(done):
                first = min(first, done["received_date"].min())
                received = (done["qty"] - done["qty_rejected"]).groupby(done["sku"]).sum()

        # Work the opening balance back from today's stock, so the ledger ends at the count you gave.
        sold = data["sales"].groupby("sku")["units"].sum()
        opening = (first - pd.Timedelta(days=1)).date().isoformat()
        conn.executemany("INSERT INTO stock_movements (product_id, movement_date, kind, qty) VALUES (?,?,'opening',?)", [
            (product[r.sku], opening, int(r.on_hand + sold.get(r.sku, 0) - received.get(r.sku, 0)))
            for r in data["products"].itertuples()])
        conn.executemany("INSERT INTO stock_movements (product_id, movement_date, kind, qty) VALUES (?,?,'sale',?)", [
            (product[r.sku], iso(r.date), -int(r.units)) for r in data["sales"].itertuples()])
    return {name: len(frame) for name, frame in data.items()}
