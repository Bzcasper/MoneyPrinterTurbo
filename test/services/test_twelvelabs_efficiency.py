"""Deterministic cost-control tests: all provider calls are synthetic."""

import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from app.services import twelvelabs as service
from app.services import twelvelabs_cache as cache
from app.services import twelvelabs_qa as qa


@pytest.fixture
def cached(tmp_path, monkeypatch):
    monkeypatch.setenv("MPT_TWELVELABS_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("MPT_TWELVELABS_API_KEY", "synthetic-key")
    monkeypatch.setenv("MPT_TWELVELABS_QA_MODE", "report")
    monkeypatch.setenv("MPT_TWELVELABS_QA_UPLOAD", "1")
    monkeypatch.setenv("MPT_TWELVELABS_QA_DAILY_VIDEO_SECONDS", "900")
    monkeypatch.setattr(qa, "_video_duration", lambda _path: 6.0)
    monkeypatch.setattr(
        qa,
        "_report_file",
        lambda task_id, index: tmp_path / task_id / f"qa-{index}.json",
    )
    monkeypatch.setattr(qa.task_artifacts, "patch_script_data", lambda *a, **kw: None)
    service._embed_text_cached.cache_clear()
    yield tmp_path
    service._embed_text_cached.cache_clear()


def _embedding_client(monkeypatch, create):
    @contextmanager
    def managed():
        yield SimpleNamespace(embed=SimpleNamespace(create=create))

    monkeypatch.setattr(service, "_managed_client", managed)


def _response(vector):
    return SimpleNamespace(
        text_embedding=SimpleNamespace(segments=[SimpleNamespace(float_=vector)])
    )


def test_embeddings_survive_memory_cache_reset_and_coalesce_threads(
    cached, monkeypatch
):
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        time.sleep(0.03)
        return _response([1.0, 0.0])

    _embedding_client(monkeypatch, create)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(lambda _: service.embed_text("synthetic subject"), range(8))
        )
    assert results == [[1.0, 0.0]] * 8
    assert len(calls) == 1
    assert calls[0]["request_options"] == {"max_retries": 0}
    service._embed_text_cached.cache_clear()
    assert service.embed_text("synthetic subject") == [1.0, 0.0]
    assert len(calls) == 1
    assert cache.stats()["entries"] == 1


def test_invalid_embedding_is_not_cached(cached, monkeypatch):
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return _response([0.0, 0.0] if len(calls) == 1 else [1.0, 0.0])

    _embedding_client(monkeypatch, create)
    assert service.embed_text("subject") is None
    assert cache.stats()["entries"] == 0
    assert service.embed_text("subject") == [1.0, 0.0]
    assert len(calls) == 2


def test_embedding_daily_limit_allows_cached_results(cached, monkeypatch):
    monkeypatch.setenv("MPT_TWELVELABS_EMBED_DAILY_REQUESTS", "1")
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        return _response([1.0, 0.0])

    _embedding_client(monkeypatch, create)
    assert service.embed_text("one")
    service._embed_text_cached.cache_clear()
    assert service.embed_text("one")
    assert service.embed_text("two") is None
    assert len(calls) == 1
    assert cache.stats()["reserved_embedding_requests_today"] == 1


def test_budget_without_storage_fails_closed(monkeypatch):
    monkeypatch.delenv("MPT_TWELVELABS_CACHE_DIR", raising=False)
    monkeypatch.setenv("MPT_TWELVELABS_QA_DAILY_VIDEO_SECONDS", "6")
    with pytest.raises(RuntimeError):
        cache.reserve_video(6)


def test_cache_is_bounded_and_expires(cached, monkeypatch):
    monkeypatch.setattr(cache, "MAX_ENTRIES", 3)
    monkeypatch.setattr(cache.time, "time", lambda: 100)
    for i in range(5):
        cache.put("embedding", str(i), [i])
    assert cache.stats()["entries"] == 3
    monkeypatch.setattr(cache.time, "time", lambda: 101 + cache.TTL_SECONDS)
    assert cache.get("embedding", "4") is None
    cache.put("embedding", "fresh", [1])
    assert cache.stats()["entries"] == 1


def test_daily_budget_is_atomic(cached, monkeypatch):
    monkeypatch.setenv("MPT_TWELVELABS_QA_DAILY_VIDEO_SECONDS", "12")
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: cache.reserve_video(3), range(20)))
    assert sum(results) == 4
    assert cache.stats()["reserved_video_seconds_today"] == 12


def _video(root, name="clip.mp4"):
    path = root / name
    path.write_bytes(b"v" * 50_000)
    return path


def _review(task_id, video, script="Synthetic subject"):
    return qa.review_final_videos(
        task_id,
        SimpleNamespace(video_subject="Synthetic subject"),
        script,
        [str(video)],
    )[0]


def _analyzer(monkeypatch):
    calls = []

    def analyze(path, prompt, **kwargs):
        calls.append(kwargs)
        if kwargs["existing_asset_id"] is None:
            kwargs["on_asset_created"]("a" * 24)
        time.sleep(0.02)
        return {
            "asset_id": "a" * 24,
            "pegasus_model": "pegasus1.5",
            "response": '{"verdict":"pass","publishing_ready":true,"findings":[]}',
        }

    monkeypatch.setattr(qa, "analyze_local_video", analyze)
    return calls


def test_identical_video_and_prompt_are_shared_across_tasks(cached, monkeypatch):
    video = _video(cached)
    other = cached / "copied.mp4"
    shutil.copy2(video, other)
    calls = _analyzer(monkeypatch)
    first = _review("first", video)
    second = _review("second", other)
    assert first["status"] == second["status"] == "passed"
    assert second["cache_hit"] is True
    assert second["video_path"] == str(other.resolve())
    assert len(calls) == 1
    assert cache.stats()["reserved_video_seconds_today"] == 6


@pytest.mark.parametrize("change", ["prompt", "model", "tokens", "account"])
def test_cache_identity_tracks_review_inputs_and_retains_asset(
    cached, monkeypatch, change
):
    video = _video(cached)
    calls = _analyzer(monkeypatch)
    assert _review("same", video)["status"] == "passed"
    script = "Synthetic subject"
    if change == "prompt":
        script = "A different reference script"
    elif change == "model":
        monkeypatch.setenv("MPT_TWELVELABS_PEGASUS_MODEL", "fixture-model-v2")
    elif change == "tokens":
        monkeypatch.setenv("MPT_TWELVELABS_QA_MAX_TOKENS", "1024")
    else:
        monkeypatch.setenv("MPT_TWELVELABS_API_KEY", "different-synthetic-account")
    assert _review("same", video, script)["status"] == "passed"
    assert len(calls) == 2
    assert calls[1]["existing_asset_id"] == (None if change == "account" else "a" * 24)


def test_concurrent_reviewers_do_not_duplicate_remote_work(cached, monkeypatch):
    video = _video(cached)
    calls = _analyzer(monkeypatch)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda i: _review(f"task-{i}", video), range(4)))
    assert all(r["status"] == "passed" for r in results)
    assert len(calls) == 1
    assert sum(r["cache_hit"] for r in results) == 3


def test_daily_limit_and_gate_preserve_cached_reviews(cached, monkeypatch):
    monkeypatch.setenv("MPT_TWELVELABS_QA_DAILY_VIDEO_SECONDS", "6")
    video = _video(cached)
    calls = _analyzer(monkeypatch)
    assert _review("first", video)["status"] == "passed"
    assert _review("cached", video)["cache_hit"] is True
    other = _video(cached, "new.mp4")
    other.write_bytes(b"x" * 50_000)
    skipped = _review("capped", other)
    assert skipped["skip_reason"] == "qa_daily_budget_reached"
    assert skipped["publishing_blocker"] is False
    monkeypatch.setenv("MPT_TWELVELABS_QA_MODE", "gate")
    assert _review("capped-gate", other)["publishing_blocker"] is True
    assert len(calls) == 1


def test_duration_limit_prevents_upload(cached, monkeypatch):
    monkeypatch.setenv("MPT_TWELVELABS_QA_MAX_VIDEO_SECONDS", "5")
    calls = _analyzer(monkeypatch)
    report = _review("long", _video(cached))
    assert report["skip_reason"] == "qa_duration_limit"
    assert calls == []


def test_malformed_paid_response_is_reused_instead_of_rebilled(cached, monkeypatch):
    calls = []

    def analyze(*args, **kwargs):
        calls.append(1)
        return {"asset_id": "a" * 24, "response": "not structured JSON"}

    monkeypatch.setattr(qa, "analyze_local_video", analyze)
    video = _video(cached)
    assert _review("first", video)["status"] == "malformed"
    assert _review("second", video)["cache_hit"] is True
    assert len(calls) == 1


def test_rerank_term_cap_makes_no_remote_call(cached, monkeypatch):
    monkeypatch.setenv("MPT_TWELVELABS_RERANK_TERMS", "1")
    monkeypatch.setenv("MPT_TWELVELABS_RERANK_MAX_TERMS", "2")

    def unexpected(*args, **kwargs):
        raise AssertionError("term budget was bypassed")

    monkeypatch.setattr(service, "embed_text", unexpected)
    terms = ["one", "two", "three"]
    assert service.rerank_terms_by_subject("subject", terms) is terms


def test_persistent_embedding_is_reused_by_a_fresh_process(cached, monkeypatch):
    import os
    import subprocess
    import sys

    _embedding_client(monkeypatch, lambda **kwargs: _response([1.0, 0.0]))
    assert service.embed_text("restart proof") == [1.0, 0.0]
    code = '''from app.services import twelvelabs as service
    '''.strip() + '''
def unexpected():
    raise AssertionError("restart attempted another provider call")
service._managed_client = unexpected
assert service.embed_text("restart proof") == [1.0, 0.0]
print("REUSED_WITHOUT_API")
'''
    result = subprocess.run([sys.executable, "-c", code], env=os.environ.copy(), capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert "REUSED_WITHOUT_API" in result.stdout
    database = cache.directory() / "results.sqlite3"
    assert b"restart proof" not in database.read_bytes()
    assert b"synthetic-key" not in database.read_bytes()
    if os.name != "nt":
        assert database.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("status", [500, 307])
def test_native_sdk_does_not_retry_or_follow_paid_post(status, cached, monkeypatch):
    import httpx
    from twelvelabs import TwelveLabs

    requests = []
    def handle(request):
        requests.append(request)
        return httpx.Response(status, headers={"Location": "https://other.example.test/"}, json={"message": "synthetic failure"})
    @contextmanager
    def managed():
        with httpx.Client(transport=httpx.MockTransport(handle), follow_redirects=False) as transport:
            yield TwelveLabs(api_key="synthetic-key", httpx_client=transport)
    monkeypatch.setattr(service, "_managed_client", managed)
    assert service.embed_text("never duplicate") is None
    assert len(requests) == 1


def test_failed_analysis_can_resume_asset_in_a_different_task(cached, monkeypatch):
    calls = []
    def analyze(*args, **kwargs):
        calls.append(kwargs["existing_asset_id"])
        if kwargs["existing_asset_id"] is None:
            kwargs["on_asset_created"]("a" * 24)
            raise TimeoutError("synthetic failure after upload")
        return {"asset_id": "a" * 24, "response": '{"verdict":"pass","publishing_ready":true,"findings":[]}'}
    monkeypatch.setattr(qa, "analyze_local_video", analyze)
    video = _video(cached)
    assert _review("first", video)["status"] == "failed"
    assert _review("second", video)["status"] == "passed"
    assert calls == [None, "a" * 24]


def test_managed_transport_bounds_timeout_and_disallows_redirects(cached):
    with service._managed_client() as client:
        transport = client._client_wrapper.httpx_client.httpx_client
        assert transport.follow_redirects is False
        assert transport.timeout.read == 120
