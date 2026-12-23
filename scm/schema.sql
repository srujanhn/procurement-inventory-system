-- Procurement and inventory schema (SQLite).
-- stock_movements is the single source of truth for stock: on-hand is always the
-- sum of the ledger, never a number stored separately.

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE suppliers (
    supplier_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    city        TEXT NOT NULL DEFAULT '',
    -- fixed cost of placing one order line: admin, inspection, share of freight
    order_cost  REAL NOT NULL DEFAULT 0 CHECK (order_cost >= 0)
);

CREATE TABLE products (
    product_id   INTEGER PRIMARY KEY,
    sku          TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    category     TEXT NOT NULL,
    unit_price   REAL NOT NULL CHECK (unit_price > 0),
    -- yearly cost of holding stock, as a share of unit cost
    holding_rate REAL NOT NULL DEFAULT 0.22 CHECK (holding_rate > 0)
);

-- A product can be bought from several suppliers, each on its own terms.
CREATE TABLE supplier_products (
    supplier_id      INTEGER NOT NULL REFERENCES suppliers,
    product_id       INTEGER NOT NULL REFERENCES products,
    unit_cost        REAL    NOT NULL CHECK (unit_cost > 0),
    quoted_lead_days INTEGER NOT NULL CHECK (quoted_lead_days >= 0),
    moq              INTEGER NOT NULL DEFAULT 1 CHECK (moq >= 1),
    pack_size        INTEGER NOT NULL DEFAULT 1 CHECK (pack_size >= 1),
    PRIMARY KEY (supplier_id, product_id)
);

CREATE TABLE promotions (
    promotion_id INTEGER PRIMARY KEY,
    product_id   INTEGER NOT NULL REFERENCES products,
    start_date   TEXT NOT NULL,
    end_date     TEXT NOT NULL,
    discount_pct REAL NOT NULL CHECK (discount_pct > 0 AND discount_pct < 100),
    CHECK (end_date >= start_date)
);

CREATE TABLE purchase_orders (
    po_id         INTEGER PRIMARY KEY,
    supplier_id   INTEGER NOT NULL REFERENCES suppliers,
    order_date    TEXT NOT NULL,
    expected_date TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'open'
                  CHECK (status IN ('open', 'partial', 'received', 'cancelled')),
    source        TEXT NOT NULL DEFAULT 'manual',
    CHECK (expected_date >= order_date)
);

CREATE TABLE po_lines (
    line_id     INTEGER PRIMARY KEY,
    po_id       INTEGER NOT NULL REFERENCES purchase_orders,
    product_id  INTEGER NOT NULL REFERENCES products,
    qty_ordered INTEGER NOT NULL CHECK (qty_ordered > 0),
    unit_cost   REAL    NOT NULL CHECK (unit_cost > 0),
    UNIQUE (po_id, product_id)
);

-- One row per delivery. A line can arrive in several deliveries.
CREATE TABLE receipts (
    receipt_id    INTEGER PRIMARY KEY,
    line_id       INTEGER NOT NULL REFERENCES po_lines,
    received_date TEXT    NOT NULL,
    qty_accepted  INTEGER NOT NULL CHECK (qty_accepted >= 0),
    qty_rejected  INTEGER NOT NULL DEFAULT 0 CHECK (qty_rejected >= 0),
    CHECK (qty_accepted + qty_rejected > 0)
);

CREATE TABLE stock_movements (
    movement_id   INTEGER PRIMARY KEY,
    product_id    INTEGER NOT NULL REFERENCES products,
    movement_date TEXT    NOT NULL,
    kind          TEXT    NOT NULL CHECK (kind IN ('opening', 'sale', 'receipt', 'adjustment')),
    qty           INTEGER NOT NULL,          -- signed: sales are negative
    receipt_id    INTEGER REFERENCES receipts,
    note          TEXT    NOT NULL DEFAULT '',
    CHECK (kind <> 'sale' OR qty < 0)
);

CREATE TABLE forecast_runs (
    run_id     INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    as_of      TEXT NOT NULL,                -- last day of history the model saw
    model      TEXT NOT NULL,
    params     TEXT NOT NULL                 -- JSON: error model used for safety stock
);

CREATE TABLE forecasts (
    run_id        INTEGER NOT NULL REFERENCES forecast_runs,
    product_id    INTEGER NOT NULL REFERENCES products,
    forecast_date TEXT NOT NULL,
    units         REAL NOT NULL,
    low           REAL NOT NULL,
    high          REAL NOT NULL,
    PRIMARY KEY (run_id, product_id, forecast_date)
);

CREATE TABLE forecast_metrics (
    run_id        INTEGER NOT NULL REFERENCES forecast_runs,
    model         TEXT NOT NULL,
    product_id    INTEGER,                   -- NULL = all products together
    wape_daily    REAL NOT NULL,
    wape_4_weeks  REAL NOT NULL,
    bias          REAL NOT NULL
);

CREATE INDEX ix_mov_product_date ON stock_movements (product_id, movement_date);
CREATE INDEX ix_mov_date         ON stock_movements (movement_date);
CREATE INDEX ix_mov_kind         ON stock_movements (kind, movement_date);
CREATE INDEX ix_lines_po         ON po_lines (po_id);
CREATE INDEX ix_receipts_line    ON receipts (line_id);

-- ---------------------------------------------------------------- triggers

-- A delivery can never exceed what was ordered, and a cancelled order takes none.
CREATE TRIGGER receipts_guard BEFORE INSERT ON receipts
BEGIN
    SELECT RAISE(ABORT, 'This order is cancelled')
    WHERE (SELECT po.status FROM po_lines l JOIN purchase_orders po USING (po_id)
           WHERE l.line_id = NEW.line_id) = 'cancelled';
    SELECT RAISE(ABORT, 'Delivery is more than the quantity still outstanding')
    WHERE NEW.qty_accepted + NEW.qty_rejected
        + (SELECT COALESCE(SUM(qty_accepted + qty_rejected), 0)
           FROM receipts WHERE line_id = NEW.line_id)
        > (SELECT qty_ordered FROM po_lines WHERE line_id = NEW.line_id);
    SELECT RAISE(ABORT, 'Delivery date is before the order date')
    WHERE NEW.received_date <
          (SELECT po.order_date FROM po_lines l JOIN purchase_orders po USING (po_id)
           WHERE l.line_id = NEW.line_id);
END;

-- Accepted goods enter stock, and the order status follows its lines.
CREATE TRIGGER receipts_post AFTER INSERT ON receipts
BEGIN
    INSERT INTO stock_movements (product_id, movement_date, kind, qty, receipt_id)
    SELECT product_id, NEW.received_date, 'receipt', NEW.qty_accepted, NEW.receipt_id
    FROM po_lines WHERE line_id = NEW.line_id AND NEW.qty_accepted > 0;

    UPDATE purchase_orders
    SET status = CASE WHEN EXISTS (
            SELECT 1 FROM po_lines l
            WHERE l.po_id = purchase_orders.po_id
              AND l.qty_ordered > (SELECT COALESCE(SUM(r.qty_accepted + r.qty_rejected), 0)
                                   FROM receipts r WHERE r.line_id = l.line_id)
        ) THEN 'partial' ELSE 'received' END
    WHERE po_id = (SELECT po_id FROM po_lines WHERE line_id = NEW.line_id);
END;

-- ------------------------------------------------------------------- views

-- "Today" for the business: the last day with sales. A later delivery or stock correction does not
-- move it, because that would read as days on which nothing was sold.
CREATE VIEW v_as_of AS
SELECT COALESCE(MAX(CASE WHEN kind = 'sale' THEN movement_date END), MAX(movement_date)) AS as_of
FROM stock_movements;

-- One row per PO line with what has arrived, what is outstanding and how late it was.
CREATE VIEW v_po_lines AS
SELECT l.line_id, l.po_id, po.supplier_id, s.name AS supplier, l.product_id, p.sku, p.name AS product,
       po.order_date, po.expected_date, po.status, po.source,
       l.qty_ordered, l.unit_cost, l.qty_ordered * l.unit_cost AS line_value,
       COALESCE(r.accepted, 0) AS qty_accepted,
       COALESCE(r.rejected, 0) AS qty_rejected,
       CASE WHEN po.status = 'cancelled' THEN 0
            ELSE l.qty_ordered - COALESCE(r.accepted, 0) - COALESCE(r.rejected, 0)
       END AS qty_outstanding,
       -- a line is complete on the day its last delivery arrives
       CASE WHEN COALESCE(r.accepted, 0) + COALESCE(r.rejected, 0) = l.qty_ordered
            THEN r.last_received END AS completed_date,
       CASE WHEN COALESCE(r.accepted, 0) + COALESCE(r.rejected, 0) = l.qty_ordered
            THEN CAST(julianday(r.last_received) - julianday(po.order_date) AS INTEGER) END AS lead_days
FROM po_lines l
JOIN purchase_orders po USING (po_id)
JOIN suppliers s USING (supplier_id)
JOIN products p ON p.product_id = l.product_id
LEFT JOIN (SELECT line_id, SUM(qty_accepted) AS accepted, SUM(qty_rejected) AS rejected,
                  MAX(received_date) AS last_received
           FROM receipts GROUP BY line_id) r USING (line_id);

-- Stock on hand, stock on order, and the position that reorder decisions use.
CREATE VIEW v_inventory AS
WITH hand AS (
    SELECT product_id, SUM(qty) AS on_hand FROM stock_movements GROUP BY product_id
), orders AS (
    SELECT product_id, SUM(qty_outstanding) AS on_order,
           MIN(CASE WHEN qty_outstanding > 0 THEN expected_date END) AS next_delivery
    FROM v_po_lines GROUP BY product_id
), cost AS (  -- latest price actually paid, else the cheapest quote
    SELECT product_id, unit_cost FROM (
        SELECT l.product_id, l.unit_cost,
               ROW_NUMBER() OVER (PARTITION BY l.product_id ORDER BY po.order_date DESC, l.line_id DESC) AS rn
        FROM po_lines l JOIN purchase_orders po USING (po_id) WHERE po.status <> 'cancelled')
    WHERE rn = 1
)
SELECT p.product_id, p.sku, p.name AS product, p.category, p.unit_price,
       COALESCE(h.on_hand, 0)  AS on_hand,
       COALESCE(o.on_order, 0) AS on_order,
       COALESCE(h.on_hand, 0) + COALESCE(o.on_order, 0) AS position,
       o.next_delivery,
       COALESCE(c.unit_cost, (SELECT MIN(unit_cost) FROM supplier_products sp
                              WHERE sp.product_id = p.product_id)) AS unit_cost
FROM products p
LEFT JOIN hand h USING (product_id)
LEFT JOIN orders o USING (product_id)
LEFT JOIN cost c USING (product_id);

-- ABC class by share of the last 12 months' revenue (A = first 80%, B = next 15%).
CREATE VIEW v_abc AS
WITH revenue AS (
    SELECT p.product_id, COALESCE(SUM(-m.qty) * p.unit_price, 0) AS revenue
    FROM products p
    LEFT JOIN stock_movements m ON m.product_id = p.product_id AND m.kind = 'sale'
         AND m.movement_date > (SELECT date(as_of, '-365 days') FROM v_as_of)
    GROUP BY p.product_id
), ranked AS (
    SELECT product_id, revenue,
           SUM(revenue) OVER (ORDER BY revenue DESC, product_id) - revenue AS revenue_before,
           SUM(revenue) OVER () AS total
    FROM revenue
)
SELECT product_id, revenue,
       CASE WHEN total = 0 OR revenue_before < 0.80 * total THEN 'A'
            WHEN revenue_before < 0.95 * total THEN 'B' ELSE 'C' END AS abc
FROM ranked;

-- Supplier scorecard. SQLite has no STDDEV, so it returns the variance.
CREATE VIEW v_supplier_scorecard AS
SELECT s.supplier_id, s.name AS supplier, s.city,
       COUNT(DISTINCT v.po_id) AS orders,
       COALESCE(SUM(v.line_value), 0) AS spend,
       AVG(v.lead_days) AS avg_lead_days,
       AVG(1.0 * v.lead_days * v.lead_days) - AVG(v.lead_days) * AVG(v.lead_days) AS lead_days_variance,
       AVG(CASE WHEN v.completed_date IS NOT NULL
                THEN julianday(v.expected_date) - julianday(v.order_date) END) AS avg_promised_days,
       AVG(CASE WHEN v.completed_date IS NOT NULL THEN v.completed_date <= v.expected_date END) AS on_time_rate,
       1.0 * SUM(v.qty_rejected) / NULLIF(SUM(v.qty_accepted + v.qty_rejected), 0) AS reject_rate,
       SUM(CASE WHEN v.qty_outstanding > 0 AND v.expected_date < (SELECT as_of FROM v_as_of)
                THEN 1 ELSE 0 END) AS late_open_lines
FROM suppliers s
LEFT JOIN v_po_lines v ON v.supplier_id = s.supplier_id AND v.status <> 'cancelled'
GROUP BY s.supplier_id;
