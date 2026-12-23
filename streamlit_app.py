"""Entry point for a public demo, for example on Streamlit Community Cloud.

Every visitor gets a private copy of the demo company in memory, so nobody sees or changes anyone
else's data and nothing is saved. To run the app for yourself, use app.py, which keeps your data.
"""
import os

os.environ.setdefault("OMP_NUM_THREADS", "2")      # free hosting allows at most 2 cores

import ui   # noqa: E402

ui.run(shared_demo=True)
