"""Atomic JSON exporter for mis_summary.json."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from mini_mis.mis.pipeline import MisReport


def export_mis_summary_json(report: MisReport, output_dir: Path) -> Path:
    """Write mis_summary.json atomically with exact official structure."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    out_file = output_dir / "mis_summary.json"

    payload = report.to_summary_dict()
    serialized = json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n"

    fd, tmp_name = tempfile.mkstemp(prefix=".mis_", suffix=".tmp", dir=str(output_dir))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(serialized)
        os.replace(tmp_name, out_file)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise

    return out_file
