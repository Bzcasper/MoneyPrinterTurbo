"""Opt-in revision QA controls for the authenticated generator session."""

import streamlit as st

from app.services.revision_review import review_revision
from webui.quality_review import render_quality_reviews


def render_revision_controls():
    with st.sidebar.expander("Review video revision", expanded=False):
        st.caption(
            "Upload a prepared MP4 to TwelveLabs against the original task script. Provider charges may apply. This does not publish videos or change the QA publishing policy."
        )
        with st.form("revision_review"):
            source_task = st.text_input(
                "Source task ID", value=str(st.query_params.get("generation_task", ""))
            )
            video_file = st.text_input("Prepared MP4 path")
            approved = st.checkbox(
                "I approve uploading this video to TwelveLabs for automated review"
            )
            submitted = st.form_submit_button("Upload and review revision")
        if submitted:
            try:
                with st.spinner(
                    "Uploading and reviewing the revision with TwelveLabs…"
                ):
                    review_id, reports = review_revision(
                        source_task, video_file, allow_remote_upload=approved
                    )
                st.session_state["_mpt_revision_review"] = (review_id, reports)
            except (ValueError, OSError, PermissionError) as exc:
                st.error(str(exc))
        if result := st.session_state.get("_mpt_revision_review"):
            st.caption(f"Review task: {result[0]}")
            render_quality_reviews(result[1])
