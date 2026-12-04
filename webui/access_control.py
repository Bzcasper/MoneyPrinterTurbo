"""Optional environment-only WebUI sign-in, independent of provider settings."""

import hashlib
import hmac
import os
import time


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, salt, digest = encoded.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt), 600_000
        ).hex()
        return hmac.compare_digest(actual, digest)
    except (ValueError, TypeError):
        return False


def require_login():
    import streamlit as st

    username = os.getenv("MPT_WEBUI_USERNAME", "")
    encoded = os.getenv("MPT_WEBUI_PASSWORD_HASH", "")
    if not username and not encoded:
        return
    if not username or not encoded:
        st.error("WebUI sign-in configuration is incomplete.")
        st.stop()
    fingerprint = hashlib.sha256((username + encoded).encode()).hexdigest()
    if st.session_state.get("_mpt_authenticated") == fingerprint:
        if st.sidebar.button("Sign out", key="_mpt_signout"):
            st.session_state.pop("_mpt_authenticated", None)
            st.rerun()
        return
    st.title("MoneyPrinterTurbo — Sign in")
    with st.form("_mpt_login", clear_on_submit=True):
        supplied_user = st.text_input("Username", key="_mpt_login_username")
        supplied_password = st.text_input(
            "Password", type="password", key="_mpt_login_password"
        )
        submitted = st.form_submit_button("Sign in")
    if submitted:
        now = time.monotonic()
        if now < st.session_state.get("_mpt_retry_after", 0):
            st.error("Please wait before trying again.")
        elif hmac.compare_digest(
            supplied_user.encode(), username.encode()
        ) and verify_password(supplied_password, encoded):
            st.session_state["_mpt_authenticated"] = fingerprint
            st.session_state.pop("_mpt_failures", None)
            st.session_state.pop("_mpt_retry_after", None)
            st.rerun()
        else:
            failures = st.session_state.get("_mpt_failures", 0) + 1
            st.session_state["_mpt_failures"] = failures
            st.session_state["_mpt_retry_after"] = now + min(60, 2 ** min(failures, 6))
            st.error("Invalid username or password.")
    st.stop()
