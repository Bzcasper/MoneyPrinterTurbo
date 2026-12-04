"""Display automated video-review results without exposing internal artifacts."""
import sqlite3
from collections.abc import Mapping


def render_quality_reviews(reports):
    import streamlit as st

    if not isinstance(reports, (list, tuple)):
        return
    for report in reports[:5]:
        if not isinstance(report, Mapping):
            continue
        index = report.get("video_index", "?")
        status = report.get("status", "unknown")
        blocked = report.get("publishing_blocker") is True
        with st.expander(
            f"TwelveLabs quality review — Video {index}",
            expanded=blocked or status in {"failed", "malformed"},
        ):
            st.caption("Automated analysis, not human approval.")
            if report.get("cache_hit") is True:
                st.caption("Reused a saved review; no new video analysis.")
            if blocked:
                st.error("Publishing is blocked by the configured QA gate.")
            else:
                st.caption("This review does not block publishing.")
            if status == "passed" and report.get("remote_review_completed") is True:
                st.success("Video review passed.")
            elif status == "failed" and report.get("remote_review_completed") is True:
                st.warning("Video review found issues. Check the findings before publishing.")
            elif status in {"failed", "malformed"}:
                st.warning("Video review did not complete successfully. The generated video is retained.")
            elif status == "skipped":
                reason = report.get("skip_reason")
                messages = {
                    "qa_daily_budget_reached": "Daily video-analysis budget reached; review skipped.",
                    "qa_duration_limit": "Video exceeds the configured review-duration limit; review skipped.",
                }
                st.info(messages.get(reason, "Video review was skipped."))
            else:
                st.info("Video review is pending or incomplete.")
            findings = report.get("findings")
            if isinstance(findings, list):
                rows = [
                    {
                        "Timestamp": str(finding.get("timestamp", ""))[:80],
                        "Severity": str(finding.get("severity", ""))[:80],
                        "Category": str(finding.get("category", ""))[:160],
                        "Detail": str(finding.get("detail", ""))[:2500],
                    }
                    for finding in findings[:30]
                    if isinstance(finding, Mapping)
                ]
                if rows:
                    st.table(rows)


def render_efficiency_status():
    """Show local reservations and cache size, never credentials or invoice estimates."""
    import streamlit as st

    from app.services import twelvelabs_cache as cache

    if cache.directory() is None:
        return
    with st.sidebar.expander("TwelveLabs usage", expanded=False):
        try:
            info = cache.stats()
        except (OSError, ValueError, RuntimeError, sqlite3.Error):
            st.warning("TwelveLabs usage storage is unavailable; paid calls remain budget-controlled.")
            return
        video_limit = info["daily_video_seconds_limit"] or "unlimited"
        embedding_limit = info["daily_embedding_request_limit"] or "unlimited"
        st.caption(f"Video seconds reserved today: {info['reserved_video_seconds_today']:g} / {video_limit}")
        st.caption(f"Embedding requests reserved today: {info['reserved_embedding_requests_today']:g} / {embedding_limit}")
        st.caption(f"Reusable cached results: {info['entries']} / {cache.MAX_ENTRIES}")
        st.caption("UTC daily budgets count attempted work, including failures; they are not an invoice. Cache hits use no reservation.")
