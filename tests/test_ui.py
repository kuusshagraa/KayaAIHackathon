"""Streamlit tests need localhost socket access on Windows."""
import pytest
from pathlib import Path

pytestmark = pytest.mark.ui


def test_dashboard_gap_scenario_and_recalculation(tmp_path,monkeypatch):
    monkeypatch.setenv("BIDLEVEL_STORE",str(tmp_path))
    from streamlit.testing.v1 import AppTest
    app=AppTest.from_file(Path(__file__).resolve().parents[1]/"app.py",default_timeout=45).run()
    assert not app.exception
    assert [m.value for m in app.metric][:3]==["3","6","0"]
    next(b for b in app.button if b.label=="Try an unpriced warranty gap").click().run()
    assert not app.exception
    assert app.metric[2].value=="1"
    assert app.session_state["report"].decision.status=="withheld"
    # Apply the review form with the unresolved gap. It stays unknown, not zero.
    next(b for b in app.button if b.label=="Apply review & recalculate").click().run()
    assert not app.exception
    assert app.session_state["report"].report_version==2
    assert app.session_state["report"].decision.status=="withheld"
    assert len(app.session_state["report"].audit_events)==1
    next(b for b in app.button if "Reset sample comparison" in b.label).click().run()
    assert not app.exception
    assert app.session_state["report"].decision.status=="provisional"
    app.radio[0].set_value("Analyze your PDFs").run()
    assert not app.exception
    assert next(b for b in app.button if b.label=="Analyze bids").disabled
    selector=next(s for s in app.selectbox if s.label=="AI provider")
    assert selector.value=="gemini"
    assert next(t for t in app.text_input if t.label=="Model").value.startswith("gemini-")
    gemini_key=next(t for t in app.text_input if t.label=="Gemini API key (this session only)")
    gemini_key.set_value("unit-test-gemini-key").run()
    next(s for s in app.selectbox if s.label=="AI provider").set_value("claude").run()
    assert not app.exception
    assert next(t for t in app.text_input if t.label=="Model").value.startswith("claude-")
    assert next(t for t in app.text_input if t.label=="Claude API key (this session only)").value==""


def test_open_saved_live_analysis_excludes_newer_demo(tmp_path,monkeypatch):
    monkeypatch.setenv("BIDLEVEL_STORE",str(tmp_path))
    from bidlevel.ingest import Store
    from bidlevel.pipeline import demo
    from streamlit.testing.v1 import AppTest
    store=Store(tmp_path)
    live=demo(store).model_copy(update={"mode":"live","project":"Saved live analysis"})
    store.save(live)
    demo(store)  # A newer demo must not conceal the completed live run.
    (store.root/'runs'/'partial-test.json').write_text('{}',encoding='utf-8')
    app=AppTest.from_file(Path(__file__).resolve().parents[1]/"app.py",default_timeout=45).run()
    app.radio[0].set_value("Analyze your PDFs").run()
    next(b for b in app.button if b.label=="Open latest completed analysis").click().run()
    assert not app.exception
    assert app.session_state["report"].run_id==live.run_id
    assert app.session_state["report"].mode=="live"
    assert app.session_state["report"].project=="Saved live analysis"


def test_baseline_approval_from_review_form(tmp_path,monkeypatch):
    monkeypatch.setenv("BIDLEVEL_STORE",str(tmp_path))
    from streamlit.testing.v1 import AppTest
    app=AppTest.from_file(Path(__file__).resolve().parents[1]/"app.py",default_timeout=45).run()
    before=app.session_state["report"]
    assert before.inputs.baseline_approval is None and before.decision.review_gates
    next(c for c in app.checkbox if c.label.startswith("I checked this requirement list")).check()
    next(b for b in app.button if b.label=="Apply review & recalculate").click().run()
    assert not app.exception and not app.error
    after=app.session_state["report"]
    assert after.report_version==2
    assert after.scope==before.scope  # an untouched editor does not change the baseline
    assert after.inputs.baseline_approval.scope_fingerprint==after.decision.scope_fingerprint
    assert not any(g.startswith("Approve the requirement baseline") for g in after.decision.review_gates)
