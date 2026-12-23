import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import ui

s = ui.query("SELECT * FROM v_supplier_scorecard ORDER BY spend DESC")
options, _ = ui.decisions()
s["sd"] = np.sqrt(s["lead_days_variance"].astype(float).clip(lower=0))
s["preferred"] = s["supplier_id"].map(options[options["best"]].groupby("supplier_id").size()).fillna(0).astype(int)

st.dataframe(pd.DataFrame({
    "Supplier": s["supplier"], "Orders": s["orders"], "Spend": s["spend"], "On time": s["on_time_rate"] * 100,
    "Promised days": s["avg_promised_days"], "Real days": s["avg_lead_days"], "Varies by": s["sd"],
    "Rejected": s["reject_rate"] * 100, "Late now": s["late_open_lines"], "Best choice for": s["preferred"]}),
    hide_index=True, width="stretch", column_config={
        "Spend": ui.money_column("Spend"), "On time": st.column_config.NumberColumn(format="%.0f%%", help="Lines complete by the promised date"),
        "Promised days": st.column_config.NumberColumn(format="%.1f"), "Real days": st.column_config.NumberColumn(format="%.1f"),
        "Varies by": st.column_config.NumberColumn("± days", format="%.1f"),
        "Rejected": st.column_config.NumberColumn(format="%.1f%%"),
        "Late now": st.column_config.NumberColumn(help="Order lines past their promised date"),
        "Best choice for": st.column_config.NumberColumn("Best for", help="Products where this supplier has the lowest yearly cost")})

done = s.dropna(subset=["avg_lead_days"]).sort_values("avg_lead_days", ascending=False)
if done.empty:
    st.info("Lead times appear here once deliveries have been received.")
else:
    st.subheader("Promised and real lead times")
    colour = ui.colours()
    fig = go.Figure()
    fig.add_scatter(x=done["avg_lead_days"], y=done["supplier"], mode="markers", name="Real (line shows usual spread)",
                    marker=dict(color=colour["main"], size=11), error_x=dict(array=done["sd"], color=colour["main"], thickness=2, width=0),
                    customdata=done["sd"], hovertemplate="%{y}: %{x:.1f} days, ± %{customdata:.1f}<extra></extra>")
    fig.add_scatter(x=done["avg_promised_days"], y=done["supplier"], mode="markers", name="Promised",
                    marker=dict(color=colour["second"], size=11, symbol="diamond"), hovertemplate="%{y}: %{x:.1f} days promised<extra></extra>")
    fig.update_xaxes(title_text="Days from order to complete delivery", title_font_color=colour["soft"], rangemode="tozero")
    ui.chart(fig, height=90 + 38 * len(done), legend=True)
