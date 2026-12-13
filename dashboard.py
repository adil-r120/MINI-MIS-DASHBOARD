"""Root Streamlit entrypoint: `streamlit run dashboard.py`."""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure src/ is importable when launched directly via `streamlit run dashboard.py`
_SRC_DIR = Path(__file__).resolve().parent / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from mini_mis.dashboard.app import render_dashboard  # noqa: E402

render_dashboard()
