"""The refactored report must reproduce the original app's numbers where nothing was meant to change.

Runs the ORIGINAL app.py logic (tests/legacy_app.py) on a clean fixture (no dirty rows, so the
fixes for silently-dropped rows / duplicates don't apply) and compares sheet by sheet.
"""
import pandas as pd
import pytest

from srlab.data import load
from srlab.reports.excel import build_tables

pytest.importorskip("streamlit")
from tests.legacy_harness import legacy_load, legacy_reports  # noqa: E402

# sheets whose grouping semantics were intentionally changed are excluded:
#   SR by Card Geo (null country -> UNKNOWN instead of IPG); time-period sheets compare keys only
UNCHANGED = ["SR Overall", "SR by Paymode", "SR by PG", "SR by Bank", "SR by Paymode+PG", "SR by Paymode+Bank",
             "SR by Paymode+PG+Bank", "SR by Card Type", "SR by UPI Handle", "SR by PSP App", "SR by Bank Tier",
             "SR by Amount Category", "Failures Analysis", "Failures (Paymode+Bank)", "Failures (Paymode+PG)"]
NUM = ["Volume", "Success", "UserDrops", "SR (%)", "SR without User Drops (%)", "% of Volume (Global)"]


@pytest.fixture(scope="module")
def both(clean_small_path):
    legacy = legacy_reports(legacy_load(clean_small_path))
    df, _ = load(clean_small_path)
    new = {rt: build_tables(df, tc, rt) for rt, tc in {"Overview": None, "Daily": "Day"}.items()}
    return legacy, new


def _norm(d: pd.DataFrame) -> pd.DataFrame:
    d = d.copy()
    keys = [c for c in d.columns if not pd.api.types.is_numeric_dtype(d[c]) or c in ("merchantid", "Day")]
    for c in keys:
        d[c] = d[c].astype(str).replace({"nan": "", "None": "", "NaT": ""})
    return d.sort_values(keys).reset_index(drop=True)


@pytest.mark.parametrize("sheet", UNCHANGED)
def test_overview_sheet_matches_legacy(both, sheet):
    legacy, new = both
    a, b = _norm(legacy["Overview"][sheet]), _norm(new["Overview"][sheet])
    keys = [c for c in a.columns if c in b.columns and (not pd.api.types.is_numeric_dtype(a[c]) or c == "merchantid")]
    assert len(a) == len(b), sheet
    m = a.merge(b, on=keys, suffixes=("_old", "_new"))
    assert len(m) == len(a), f"{sheet}: segment keys differ"
    for c in [c for c in NUM if f"{c}_old" in m.columns]:
        assert (m[f"{c}_old"].astype(float) - m[f"{c}_new"].astype(float)).abs().max() < 0.011, (sheet, c)


def test_daily_sr_matches_legacy(both):
    legacy, new = both
    a = legacy["Daily"]["SR Daily"].copy(); b = new["Daily"]["SR Daily"].copy()
    for d in (a, b):
        d["merchantid"] = d["merchantid"].astype(str); d["Day"] = pd.to_datetime(d["Day"]).dt.date
    m = a.merge(b, on=["merchantid", "Day"], suffixes=("_old", "_new"))
    assert len(m) == len(a) == len(b)
    assert (m["Volume_old"] - m["Volume_new"]).abs().max() == 0
    assert (m["SR (%)_old"] - m["SR (%)_new"]).abs().max() < 0.011
