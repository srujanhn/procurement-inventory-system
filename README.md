# Procurement and inventory management

A supply chain tool that forecasts demand with machine learning, tracks purchase orders and supplier
deliveries in SQL, and works out what to reorder, from whom and how much.

**[Open the live demo](https://procurement-inventory-system.streamlit.app)**. If it is asleep, click the button to wake it and give it a minute.

Built with Python, SQLite, scikit-learn and Streamlit. The demo company and its trading data are simulated.

![Overview page](docs/overview.png)

## Run it

You need Python 3.11 or newer.

```
git clone https://github.com/srujanhn/procurement-inventory-system.git
cd procurement-inventory-system
python -m venv .venv
.venv\Scripts\activate          # Windows. On macOS or Linux: source .venv/bin/activate
pip install -r requirements.txt
streamlit run app.py
```

The app opens at http://localhost:8501. The first start builds a demo company and trains the forecast,
which takes roughly 15 seconds. Everything is stored in `data/inventory.db`.

On Windows you can double-click `start.bat` instead.

`streamlit_app.py` is a second entry point for public hosting. It gives each visitor a private copy of the demo
in memory and saves nothing, while `app.py` keeps your data between runs.

## Pages

| Page | What it does |
|---|---|
| Overview | Stock value, what runs out first, late deliveries, monthly purchases |
| Reorder | Weekly recommendations you can edit and turn into purchase orders, with the reasoning |
| Purchase orders | Track orders, receive full or partial deliveries, place or cancel orders |
| Inventory | Stock status by product, stock history, sales and stock corrections |
| Demand forecast | 8-week forecast per product with an 80% range, and accuracy against simple methods |
| Suppliers | Promised against real lead times, reliability, rejects and spend |
| Data | Load your own CSV files, export tables, rebuild the demo |

![Reorder page](docs/reorder.png)

## How it works

**Database.** `scm/schema.sql` holds the tables, triggers and views. Stock is always the sum of a movement
ledger, so it can never disagree with its history. Triggers add received goods to stock, move each order from
open to part delivered to received, and refuse deliveries larger than the order.

**Forecast.** One gradient-boosted model (`HistGradientBoostingRegressor`, Poisson loss) learns from all products
together. It uses recent sales levels, weekday pattern, season, last year's pattern, planned promotions, category and
price. Days that ended out of stock are left out, because sales on those days understate demand. The model is tested on
four past 8-week periods against three simple methods, and whichever has the lowest 4-week error is used.

**Reorder rules.** Stock is reviewed weekly, so an order must cover the lead time plus one week.

- Safety stock = z × √(forecast error variance + daily demand² × lead time variance)
- Reorder point = forecast over that period + safety stock
- Order size = economic order quantity, rounded up to the supplier's minimum and pack size
- Supplier = lowest yearly cost, counting price, rejects, ordering and holding, not just the lowest quote

Service targets are 98%, 95% and 90% for A, B and C products. They and the other settings are at the top of
`scm/reorder.py`.

## Results on the demo data

The demo company is fictional and its trading data is simulated, so these figures show that the method works. They are
not results from a real business.

| Method | Error in 4-week totals | Error per day |
|---|---|---|
| Machine learning | 10.7% | 33.9% |
| Weekday average | 16.4% | 38.2% |
| 4-week average | 16.4% | 39.8% |
| Same day last week | 19.7% | 48.8% |

Replaying the last 24 weeks from the same starting stock:

| | Recommendations | Manual rule |
|---|---|---|
| Demand met | 99.4% | 96.4% |
| Stock-out days | 0.8% | 4.0% |
| Average stock value | ₹46.1 L | ₹32.5 L |
| Lost margin | ₹1.0 L | ₹8.6 L |
| Holding cost | ₹4.7 L | ₹3.3 L |
| Ordering cost | ₹1.9 L | ₹1.6 L |
| Rejects and price above lowest quote | ₹6.3 L | ₹5.8 L |
| Total cost | ₹13.9 L | ₹19.3 L |

The recommendations hold more stock on purpose: the extra holding cost is smaller than the margin lost to stock-outs.

## Limits

- Safety stock assumes roughly normal errors, and lead times are treated as independent of demand.
- Promotions are part of the demo but cannot be added or imported in the app yet.
- The app has no sign-in and suits one person or a small trusted team on one computer.

## Tests

```
pip install -r requirements-dev.txt
pytest
```
