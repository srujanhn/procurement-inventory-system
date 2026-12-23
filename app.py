"""Procurement and inventory app. Start it with:  streamlit run app.py"""
import streamlit as st

import ui

st.set_page_config(page_title="Procurement and inventory", page_icon=":material/inventory_2:", layout="wide")
ui.prepare()

page = st.navigation([
    st.Page("views/overview.py", title="Overview", icon=":material/dashboard:", default=True),
    st.Page("views/reorder.py", title="Reorder", icon=":material/shopping_cart:"),
    st.Page("views/orders.py", title="Purchase orders", icon=":material/receipt_long:"),
    st.Page("views/inventory.py", title="Inventory", icon=":material/inventory_2:"),
    st.Page("views/forecast.py", title="Demand forecast", icon=":material/trending_up:"),
    st.Page("views/suppliers.py", title="Suppliers", icon=":material/local_shipping:"),
    st.Page("views/data.py", title="Data", icon=":material/database:"),
])
ui.sidebar()
st.title(page.title)
ui.show_flash()
page.run()
