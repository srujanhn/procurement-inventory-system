"""Shared pieces of the interface: database session, cached results, formatting and chart style."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from scm import db, forecasting, procurement, reorder, seed

STATUS = {"Out of stock": "⛔ Out of stock", "Order now": "🟠 Order now",
          "Chase delivery": "🚚 Chase delivery", "Healthy": "✅ Healthy", "Overstocked": "🔷 Overstocked"}
ORDER_STATUS = {"open": "Open", "partial": "Part delivered", "received": "Received", "cancelled": "Cancelled"}


# ------------------------------------------------------------------ data

@st.cache_resource(show_spinner="First start: building the demo company and training the forecast (about 15 seconds)")
def _prepare(path: str) -> bool:
    conn = db.connect(path)
    if not db.has_schema(conn):
        db.create_schema(conn)
    if not db.scalar(conn, "SELECT COUNT(*) FROM products"):
        seed.build(conn)
    if forecasting.latest(conn) is None:
        forecasting.run(conn)
    conn.close()
    return True


def prepare() -> None:
    _prepare(str(db.db_path()))


def conn():
    """One connection per browser session."""
    if "conn" not in st.session_state:
        st.session_state.conn = db.connect()
    return st.session_state.conn


def stamp() -> tuple:
    """Changes whenever stock, orders or the forecast change, so cached results are never stale."""
    return tuple(conn().execute("""
        SELECT (SELECT MAX(movement_id) FROM stock_movements), (SELECT COUNT(*) FROM stock_movements),
               (SELECT MAX(po_id) FROM purchase_orders),
               (SELECT COUNT(*) FROM purchase_orders WHERE status = 'cancelled'),
               (SELECT MAX(receipt_id) FROM receipts), (SELECT MAX(created_at) FROM forecast_runs),
               (SELECT GROUP_CONCAT(value) FROM meta)""").fetchone()) + (str(db.db_path()),)


@st.cache_data(show_spinner=False, max_entries=20)
def _decisions(_conn, key):
    options = reorder.supplier_options(_conn)
    return options, reorder.recommend(_conn, options)


def decisions() -> tuple[pd.DataFrame, pd.DataFrame]:
    """(every supplier option with its costs, one recommendation per product)"""
    return _decisions(conn(), stamp())


@st.cache_data(show_spinner=False, max_entries=20)
def _query(_conn, sql, params, key):
    return db.query(_conn, sql, params)


def query(sql: str, params: tuple = ()) -> pd.DataFrame:
    return _query(conn(), sql, params, stamp())


@st.cache_data(show_spinner="Replaying the last 24 weeks under both policies", max_entries=5)
def _policy_test(_conn, key):
    result = reorder.simulate(_conn)
    return result, ({} if result is None else dict(result.attrs))


def policy_test():
    return _policy_test(conn(), stamp())


# ------------------------------------------------------------------ messages and formatting

def flash(message: str) -> None:
    """Show a message after the page reloads."""
    st.session_state.flash = message


def show_flash() -> None:
    if message := st.session_state.pop("flash", None):
        st.success(message)


def currency() -> str:
    return db.get_meta(conn(), "currency", "₹")


def money(value: float) -> str:
    sign = currency()
    if sign == "₹" and abs(value) >= 1e5:
        return f"₹{value / 1e7:,.2f} Cr" if abs(value) >= 1e7 else f"₹{value / 1e5:,.1f} L"
    if abs(value) >= 1e6:
        return f"{sign}{value / 1e6:,.1f}M"
    return f"{sign}{value:,.0f}"


def money_axis(values):
    """Values and tick format for a money axis, in the same units as money()."""
    if currency() == "₹":
        return values / 1e5, dict(tickprefix="₹", ticksuffix=" L", tickformat=",.0f")
    return values, dict(tickprefix=currency(), tickformat="~s")


def money_column(label: str, decimals: int = 0, **kwargs):
    return st.column_config.NumberColumn(f"{label} ({currency()})", format=f"%,.{decimals}f", **kwargs)


def count(n: int, noun: str) -> str:
    return f"{n:,} {noun}" + ("" if n == 1 else "s")


def day(value) -> str:
    return "" if pd.isna(value) else f"{pd.Timestamp(value):%d %b %Y}"


def sidebar() -> None:
    today = procurement.as_of(conn())
    with st.sidebar:
        if db.get_meta(conn(), "dataset") == "demo":
            st.caption("Demo company with simulated trading data. Load your own on the Data page.")
        st.caption(f"Sales recorded up to {day(today)}")
        age = (today - pd.Timestamp(forecasting.latest(conn())["as_of"]).date()).days
        if age >= 7:
            st.warning(f"The forecast is {age} days behind your sales. Refresh it on the Demand forecast page.")


def product_picker(label: str = "Product", key: str = "product", first: int | None = None) -> int:
    items = query("SELECT product_id, sku || '  ' || name AS label FROM products ORDER BY sku")
    names = dict(zip(items["product_id"], items["label"]))
    return st.selectbox(label, list(names), format_func=names.get, key=key, index=list(names).index(first) if first else 0)


# ------------------------------------------------------------------ charts

def colours() -> dict:
    dark = st.context.theme.type == "dark"
    if dark:
        return {"main": "#338ced", "second": "#e76624", "muted": "#6b6b6b", "text": "#efefef", "soft": "#9c9c9c",
                "grid": "#383838", "surface": "#0e1117", "wash": "rgba(51,140,237,0.18)", "promo": "rgba(210,142,5,0.20)"}
    return {"main": "#257de0", "second": "#f47230", "muted": "#bdbdbd", "text": "#191919", "soft": "#666666",
            "grid": "#e8e8e8", "surface": "#ffffff", "wash": "rgba(37,125,224,0.14)", "promo": "rgba(242,166,0,0.18)"}


def chart(fig: go.Figure, height: int = 300, y_title: str = "", legend: bool = False, grid: bool = True) -> None:
    c = colours()
    fig.update_layout(
        height=height, margin=dict(l=8, r=16, t=36 if legend else 12, b=8), showlegend=legend,
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", font=dict(color=c["text"], size=13),
        legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0, title=None), hoverlabel=dict(font_size=13),
        barcornerradius=4)
    fig.update_xaxes(showgrid=False, linecolor=c["grid"], tickfont_color=c["soft"], automargin=True)
    fig.update_yaxes(showgrid=grid, gridcolor=c["grid"], zeroline=False, tickfont_color=c["soft"], title_text=y_title,
                     title_font=dict(color=c["soft"], size=13), automargin=True)
    st.plotly_chart(fig, width="stretch", theme=None, config={"displayModeBar": False})
