import io
import zipfile

import pandas as pd
import streamlit as st

import ui
from scm import db, forecasting, importer, seed

conn = ui.conn()
load, export, reset = st.tabs(["Load your data", "Export", "Demo data"])

with load:
    st.write("Upload CSV files to replace everything in the app. Nothing changes unless every file passes the checks.")
    files = {}
    for name in importer.SPEC:
        a, b = st.columns([3, 1], vertical_alignment="center")
        optional = " (optional)" if name in importer.OPTIONAL else ""
        files[name] = a.file_uploader(f"**{name}.csv**{optional}: {importer.HELP[name]}", type="csv", key=f"upload-{name}")
        b.download_button("Template", importer.template(name), f"{name}.csv", "text/csv", key=f"template-{name}", width="stretch")
    symbol = st.selectbox("Currency", ["₹", "$", "€", "£"])
    ready = all(files[n] is not None for n in importer.SPEC if n not in importer.OPTIONAL)
    agreed = st.checkbox("Replace the data now in the app")
    if st.button("Load files", type="primary", disabled=not (ready and agreed)):
        try:
            frames = {n: pd.read_csv(f, dtype=str, encoding="utf-8-sig") if f is not None else None for n, f in files.items()}
            with st.spinner("Checking files, loading and training the forecast"):
                counts = importer.load(conn, frames, symbol)
                forecasting.run(conn)
            ui.flash("Loaded " + ", ".join(f"{n:,} {k.replace('_', ' ')}" for k, n in counts.items()) + " rows.")
            st.rerun()
        except importer.ImportProblem as error:
            st.error("Nothing was changed. Please fix these and try again:\n\n" + "\n".join(f"- {p}" for p in error.problems))
        except (UnicodeDecodeError, pd.errors.ParserError, pd.errors.EmptyDataError):
            st.error("Nothing was changed. One of the files could not be read as a CSV file.")

with export:
    st.write("Download the main tables as CSV files, ready for Excel.")
    views = {"inventory": "SELECT * FROM v_inventory", "purchase_order_lines": "SELECT * FROM v_po_lines",
             "supplier_scorecard": "SELECT * FROM v_supplier_scorecard", "forecast": "SELECT * FROM forecasts",
             "stock_movements": "SELECT * FROM stock_movements"}
    if st.button("Prepare download"):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
            for name, sql in views.items():
                z.writestr(f"{name}.csv", db.query(conn, sql).to_csv(index=False).encode("utf-8-sig"))
        st.download_button("Download inventory_export.zip", buffer.getvalue(), "inventory_export.zip", "application/zip", type="primary")

with reset:
    st.write("Rebuild the demo company with two years of simulated trading that ends yesterday. This deletes everything now in the app.")
    sure = st.checkbox("Delete the current data")
    if st.button("Rebuild demo data", disabled=not sure):
        with st.spinner("Building the demo and training the forecast"):
            seed.build(conn)
            forecasting.run(conn)
        ui.flash("Demo data rebuilt.")
        st.rerun()
