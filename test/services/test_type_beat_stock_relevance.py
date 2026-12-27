from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.models.schema import MaterialInfo, VideoAspect, VideoParams
from app.services import material, task


@pytest.mark.parametrize(
    "tags",
    [
        "scientist, lab, metal, heating",
        "swans, geese, lake",
        "lotus, pond, flowers",
        "coast, town, dusk",
        "cherry blossom, fantasy, moon",
        "nebula, space, blue",
        "fish, blue, underwater",
        "surfer, wave, sea",
        "dark, mood, cinematic",
        "",
        None,
    ],
)
def test_abstract_query_rejects_unrelated_or_unverified_tags(tags):
    assert not material._pixabay_query_matches("dark glass chamber", {"tags": tags})


@pytest.mark.parametrize(
    ("query", "tags"),
    [
        ("dark glass chamber", "BLACK GLASS, mirrored chamber, abstract"),
        ("dark floating obsidian", "obsidian, floating, black"),
        ("dark silver particles", "silver particle, abstract"),
        ("dark reflected circle", "reflected circles, neon"),
        ("dark", "dark, abstract"),
        ("dark crimson ring", "crimson rings, abstract"),
    ],
)
def test_abstract_query_accepts_all_specific_words_with_case_and_plural_normalization(
    query, tags
):
    assert material._pixabay_query_matches(query, {"tags": tags})


def test_tag_check_ignores_our_own_query_label_and_partial_word_matches():
    assert not material._pixabay_query_matches(
        "glass chamber",
        {
            "search_term": "glass chamber",
            "tags": "sunglasses, chambermaid",
        },
    )
    assert not material._pixabay_query_matches("", {"tags": "glass"})


def _hit(asset, tags):
    return {
        "id": asset,
        "tags": tags,
        "duration": 8,
        "videos": {
            "large": {
                "width": 1920,
                "height": 1080,
                "url": f"https://example.com/{asset}.mp4",
            },
        },
    }


def test_pixabay_strict_search_filters_upstream_irrelevant_hits_and_keeps_default_compatible():
    response = SimpleNamespace(
        status_code=200,
        headers={},
        text="",
        json=lambda: {
            "hits": [
                _hit("lab", "scientist, metal, lab"),
                _hit("chamber", "glass, chamber, abstract"),
            ]
        },
    )
    with (
        patch.object(material, "get_api_key", return_value="synthetic-key"),
        patch.object(material.requests, "get", return_value=response),
    ):
        strict = material.search_videos_pixabay(
            "dark glass chamber", 5, VideoAspect.landscape, require_query_match=True
        )
        normal = material.search_videos_pixabay(
            "dark glass chamber", 5, VideoAspect.landscape
        )
    assert [v.source_info["asset_id"] for v in strict] == ["chamber"]
    assert len(normal) == 2


def test_type_beat_bypasses_legacy_unverified_search_cache_and_never_downloads_unmatched_clips():
    with (
        patch.object(material, "_search_videos_with_cache") as cache,
        patch.object(material, "search_videos_pixabay", return_value=[]) as search,
        patch.object(material, "_download_materials_in_parallel") as download,
    ):
        result = material.download_videos(
            "synthetic-task",
            ["dark glass chamber"],
            source="pixabay",
            audio_duration=10,
            match_script_order=True,
            require_query_match=True,
        )
    assert result == []
    cache.assert_not_called()
    assert search.call_args.kwargs["require_query_match"] is True
    download.assert_not_called()


def test_missing_required_scene_stops_before_any_download_instead_of_repeating_other_scenes():
    item = MaterialInfo(
        provider="pixabay", url="https://example.com/glass.mp4", duration=8
    )
    with (
        patch.object(
            material,
            "_search_terms_in_parallel",
            return_value=[("glass", [item]), ("obsidian", [])],
        ),
        patch.object(material, "_download_materials_in_parallel") as download,
    ):
        result = material._download_videos_by_script_order(
            "synthetic-task",
            ["glass", "obsidian"],
            None,
            VideoAspect.landscape,
            10,
            5,
            "",
            require_all_terms=True,
        )
    assert result == []
    download.assert_not_called()


@pytest.mark.parametrize(
    ("source", "vertical", "expected"),
    [
        ("pixabay", "type_beat", True),
        ("pixabay", "none", False),
        ("pexels", "type_beat", False),
    ],
)
def test_only_type_beat_pixabay_requests_strict_candidate_matching(
    source, vertical, expected
):
    params = VideoParams(
        video_subject="synthetic", video_source=source, content_vertical=vertical
    )
    with patch.object(
        task.material, "download_videos", return_value=["synthetic.mp4"]
    ) as download:
        assert task.get_video_materials(
            "synthetic-task", params, ["glass chamber"], 10
        ) == ["synthetic.mp4"]
    assert download.call_args.kwargs.get("require_query_match", False) is expected
