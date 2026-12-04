import hashlib

from streamlit.testing.v1 import AppTest

from webui.access_control import verify_password


def _encoded(password="fixture-password"):
    salt = "0123456789abcdef" * 2
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(salt), 600_000
    ).hex()
    return f"pbkdf2_sha256${salt}${digest}"


def _app():
    from webui.access_control import require_login
    import streamlit as st

    require_login()
    st.write("PROTECTED_CONTENT")


def test_password_hash_validation():
    assert verify_password("fixture-password", _encoded())
    assert not verify_password("wrong", _encoded())
    assert not verify_password("anything", "malformed")
    assert not verify_password("anything", "other$a$b")


def test_login_logout_and_wrong_password(monkeypatch):
    monkeypatch.setenv("MPT_WEBUI_USERNAME", "fixture-user")
    monkeypatch.setenv("MPT_WEBUI_PASSWORD_HASH", _encoded())
    app = AppTest.from_function(_app).run()
    assert not app.exception
    assert not app.markdown
    app.text_input[0].input("fixture-user")
    app.text_input[1].input("wrong")
    app.button[0].click().run()
    assert app.error and not app.markdown
    app.session_state["_mpt_retry_after"] = 0
    app.text_input[0].input("fixture-user")
    app.text_input[1].input("fixture-password")
    app.button[0].click().run()
    assert not app.exception
    assert any(x.value == "PROTECTED_CONTENT" for x in app.markdown)
    app.sidebar.button[0].click().run()
    assert not app.markdown


def test_partial_configuration_blocks_access(monkeypatch):
    monkeypatch.setenv("MPT_WEBUI_USERNAME", "fixture-user")
    monkeypatch.delenv("MPT_WEBUI_PASSWORD_HASH", raising=False)
    app = AppTest.from_function(_app).run()
    assert app.error and not app.markdown
