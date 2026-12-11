from unittest.mock import MagicMock, patch

import pytest

from yt_song_to_instrumental.music_metadata import list_discography_tracks


def _client():
    client = MagicMock()
    client.get_artist.return_value = {
        "name": "Example Artist",
        "albums": {"results": [{"browseId": "album-new", "title": "New Album", "year": "2025"}]},
        "singles": {"browseId": "all-singles", "params": "token", "results": []},
    }
    client.get_artist_albums.return_value = [
        {"browseId": "single-old", "title": "Old Single", "year": "2020"},
        {"browseId": "single-broken", "title": "Broken", "year": "2025"},
        {"browseId": "single-new", "title": "New Single", "year": "2025"},
    ]
    releases = {
        "album-new": {"tracks": [{"videoId": "vid00000001", "title": "One"},
                                 {"videoId": "vid00000002", "title": "Two"}]},
        "single-new": {"tracks": [{"videoId": "vid00000002", "title": "Two"},
                                  {"videoId": None, "title": "Unavailable"},
                                  {"videoId": "vid00000003", "title": "Three"}]},
    }

    def get_album(browse_id):
        if browse_id not in releases:
            raise KeyError(browse_id)
        return releases[browse_id]

    client.get_album.side_effect = get_album
    return client


def test_lists_albums_and_singles_without_repeats_or_old_releases():
    client = _client()
    with patch("yt_song_to_instrumental.music_metadata._get_client", return_value=client):
        name, tracks = list_discography_tracks("channel", "2024")
    assert name == "Example Artist"
    assert tracks == [
        {"id": "vid00000001", "title": "One", "album": "New Album"},
        {"id": "vid00000002", "title": "Two", "album": "New Album"},
        {"id": "vid00000003", "title": "Three", "album": "New Single"},
    ]
    client.get_artist_albums.assert_called_once_with("all-singles", "token", limit=None)
    assert "single-old" not in [call.args[0] for call in client.get_album.call_args_list]


def test_artist_lookup_failure_is_not_an_empty_catalog():
    client = MagicMock()
    client.get_artist.side_effect = RuntimeError("offline")
    with patch("yt_song_to_instrumental.music_metadata._get_client", return_value=client):
        with pytest.raises(RuntimeError):
            list_discography_tracks("channel")
