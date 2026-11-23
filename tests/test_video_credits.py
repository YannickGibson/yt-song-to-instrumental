from unittest.mock import patch

import pytest

from yt_song_to_instrumental.video_detector import has_music_video_credits
from yt_song_to_instrumental.video_finder import VideoChannelUnavailable, is_trusted_music_video


@pytest.mark.parametrize("description, expected", [
    ("beat produced by Producer\ndirected by Director\nedited by Editor", True),
    ("VIDEO DIRECTED BY: Director\nVideo Edited By: Editor", True),
    ("directed by Director", False),
    ("edited by Editor", False),
    ("directed by\nedited by Editor", False),
    ("directed by: \nedited by Editor", False),
    ("produced by Producer", False),
    ("not directed by Director\nnot edited by Editor", False),
    ("Visualizer\ndirected by Director\nedited by Editor", False),
    ("Gameplay\ndirected by Director\nedited by Editor", False),
    (None, False),
])
@patch("yt_song_to_instrumental.video_detector.yt_dlp.YoutubeDL")
def test_credit_evidence_requires_two_explicit_video_roles(extractor, description, expected):
    extractor.return_value.__enter__.return_value.extract_info.return_value = {
        "id": "source", "title": "Track", "description": description,
    }
    assert has_music_video_credits("source") is expected


@pytest.mark.parametrize("video_id, title", [("other", "Track"), ("source", "Track (Visualizer)")])
@patch("yt_song_to_instrumental.video_detector.yt_dlp.YoutubeDL")
def test_wrong_identity_or_rejected_title_cannot_use_credits(extractor, video_id, title):
    extractor.return_value.__enter__.return_value.extract_info.return_value = {
        "id": video_id, "title": title,
        "description": "directed by Director\nedited by Editor",
    }
    assert not has_music_video_credits("source")


@patch("yt_song_to_instrumental.video_finder.has_music_video_credits", return_value=True)
@patch("yt_song_to_instrumental.video_finder.get_channel_videos")
def test_unlabeled_source_with_credits_requires_approved_membership(index, credits):
    index.return_value = [{"id": "source"}]
    assert not is_trusted_music_video("other", "Track", "channel")
    credits.assert_not_called()
    assert is_trusted_music_video("source", "Track", "channel")
    credits.assert_called_once_with("source")


@patch("yt_song_to_instrumental.video_finder.has_music_video_credits", side_effect=RuntimeError)
@patch("yt_song_to_instrumental.video_finder.get_channel_videos")
def test_description_lookup_failure_stays_retryable(index, credits):
    index.return_value = [{"id": "source"}]
    with pytest.raises(VideoChannelUnavailable):
        is_trusted_music_video("source", "Track", "channel")
