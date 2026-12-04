import pytest
from streamlit.testing.v1 import AppTest


def _app(reports):
    from webui.quality_review import render_quality_reviews
    render_quality_reviews(reports)


@pytest.mark.parametrize("status,completed", [("failed", False), ("malformed", True), ("failed", True)])
def test_review_issues_are_visible_without_exposing_internal_fields(status, completed):
    report = {"video_index": 1, "status": status, "remote_review_completed": completed,
              "asset_id": "private-asset", "report_path": "/private/report.json",
              "findings": [None, {"timestamp": "00:02", "severity": "moderate",
                                  "category": "script_match", "detail": "Subject not visible"}]}
    app = AppTest.from_function(_app, args=([report],)).run()
    assert not app.exception
    assert app.warning and not app.error and not app.success
    assert len(app.table) == 1
    assert "Subject not visible" in app.table[0].value["Detail"].values
    assert not app.code


def test_passed_review_and_gate_status():
    report = {"video_index": 2, "status": "passed", "remote_review_completed": True}
    app = AppTest.from_function(_app, args=([report],)).run()
    assert app.success and not app.warning and not app.error
    report.update(status="failed", publishing_blocker=True)
    app = AppTest.from_function(_app, args=([report],)).run()
    assert app.error and app.warning


@pytest.mark.parametrize("reports", [None, "malformed", [None, "bad"], []])
def test_malformed_or_missing_reports_are_ignored(reports):
    app = AppTest.from_function(_app, args=(reports,)).run()
    assert not app.exception and not app.expander


def test_snapshot_calls_quality_panel():
    import ast
    from pathlib import Path
    tree = ast.parse(Path("webui/Main.py").read_text(encoding="utf-8"))
    snapshot = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_render_generation_task_snapshot")
    assert any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
               and n.func.id == "render_quality_reviews" for n in ast.walk(snapshot))


def test_cached_review_and_budget_skip_are_explained():
    reports = [{"video_index": 1, "status": "passed", "remote_review_completed": True, "cache_hit": True},
               {"video_index": 2, "status": "skipped", "skip_reason": "qa_daily_budget_reached"}]
    app = AppTest.from_function(_app, args=(reports,)).run()
    assert not app.exception
    assert any("Reused a saved review" in c.value for c in app.caption)
    assert "Daily video-analysis budget reached" in app.info[0].value


def _usage_app():
    from webui.quality_review import render_efficiency_status
    render_efficiency_status()


def test_usage_sidebar_shows_local_reservations(monkeypatch, tmp_path):
    from app.services import twelvelabs_cache as cache
    monkeypatch.setenv("MPT_TWELVELABS_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("MPT_TWELVELABS_QA_DAILY_VIDEO_SECONDS", "900")
    monkeypatch.setenv("MPT_TWELVELABS_EMBED_DAILY_REQUESTS", "300")
    assert cache.reserve_video(6)
    assert cache.reserve_embedding()
    app = AppTest.from_function(_usage_app).run()
    assert not app.exception
    assert app.sidebar.expander[0].label == "TwelveLabs usage"
    assert any("6 / 900" in c.value for c in app.sidebar.caption)
    assert any("1 / 300" in c.value for c in app.sidebar.caption)
