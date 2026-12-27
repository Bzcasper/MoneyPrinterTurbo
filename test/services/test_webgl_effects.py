from unittest.mock import patch

import pytest

from app.models.schema import VideoParams
from app.services import task, task_artifacts, video, webgl_effects
from app.utils import utils


def test_effect_styles_rotate_within_a_batch_but_are_reproducible():
    profiles = [webgl_effects.profile("same-task", i) for i in range(3)]
    assert len({style for style, _ in profiles}) == 3
    assert profiles[1] == webgl_effects.profile("same-task", 1)
    assert webgl_effects.profile("new-task", 1) != profiles[1]


@pytest.mark.parametrize("cards", [False, True])
def test_type_beat_bakes_three_before_subtitles_and_preserves_original_audio(
    tmp_path, monkeypatch, cards
):
    monkeypatch.setenv("MPT_TYPE_BEAT_WEBGL", "1")
    params = VideoParams(
        video_subject="Beat",
        content_vertical="type_beat",
        video_source="local",
        voice_name="no-voice",
        beat_length_mode=True,
        beat_sync_cuts=False,
        beat_visual_effects=True,
        beat_overlay_cards=cards,
        beat_bpm=143.6,
    )
    with (
        patch.object(utils, "task_dir", return_value=str(tmp_path)),
        patch.object(task.sm.state, "update_task"),
        patch.object(task._render_backend, "combine_videos"),
        patch.object(
            task._render_backend, "generate_video", return_value=True
        ) as generate,
        patch.object(video, "apply_type_beat_visuals") as legacy_effects,
        patch.object(webgl_effects, "render", return_value="radial-ripple") as render,
    ):
        task_artifacts.write_script_data("beat", {"script": "Test beat"})
        task.generate_final_videos(
            "beat", params, ["visual.mp4"], "original.wav", "lyrics.srt", 8
        )
    render.assert_called_once_with(
        str(tmp_path / "combined-1.mp4"),
        str(tmp_path / "webgl-1.mp4"),
        identity="beat",
        index=0,
        bpm=143.6,
    )
    assert generate.call_args.kwargs["video_path"] == str(tmp_path / "webgl-1.mp4")
    assert generate.call_args.kwargs["subtitle_path"] == "lyrics.srt"
    assert generate.call_args.kwargs["audio_path"] == "original.wav"
    if cards:
        assert not legacy_effects.call_args.args[1].beat_visual_effects
        assert legacy_effects.call_args.args[1].beat_overlay_cards
    else:
        legacy_effects.assert_not_called()


def test_source_cannot_be_overwritten(tmp_path):
    source = tmp_path / "original.mp4"
    source.write_bytes(b"preserved")
    with pytest.raises(ValueError, match="different files"):
        webgl_effects.render(str(source), str(source), identity="fixture")
    assert source.read_bytes() == b"preserved"
