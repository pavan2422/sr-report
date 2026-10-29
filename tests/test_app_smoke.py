"""Headless Streamlit smoke test: every tab renders, and the main buttons run, on demo data."""
import pytest
from streamlit.testing.v1 import AppTest


@pytest.fixture(scope="module")
def at():
    a = AppTest.from_file(str(__import__("pathlib").Path(__file__).resolve().parents[1] / "app.py"), default_timeout=300)
    a.run()
    a.sidebar.radio[0].set_value("Demo (synthetic data)").run()
    return a


def test_loads_and_renders_all_tabs(at):
    assert not at.exception, [e.message for e in at.exception]
    labels = [t.label for t in at.tabs]
    for name in ["🔎 Investigate", "📈 Explore", "⚖️ Compare", "🚨 Anomalies", "📊 Report Generator",
                 "🔍 Insights & RCA (classic)", "📝 Smart Summary (classic)", "🧪 Data quality"]:
        assert name in labels
    assert any("transactions loaded" in s.value for s in at.success)


def test_investigation_runs_and_finds_incident(at):
    btn = [b for b in at.button if b.label == "Run investigation"][0]
    btn.click().run()
    assert not at.exception, [e.message for e in at.exception]
    md = " ".join(m.value for m in at.markdown)
    assert "PG_BETA" in md and "UPI_COLLECT" in md


def test_report_generator_builds_workbooks(at):
    [b for b in at.button if b.label.startswith("🚀 Run Report")][0].click().run()
    assert not at.exception, [e.message for e in at.exception]
    assert "report_results" in at.session_state and set(at.session_state["report_results"]) >= {"Overview", "Daily", "Weekly", "Monthly"}
