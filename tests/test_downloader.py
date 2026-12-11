from pathlib import Path
from unittest.mock import MagicMock, patch

from yt_song_to_instrumental.downloader import (
    DownloadedTrack,
    _find_thumbnail,
    dedupe_entries_prefer_audio,
    download_tracks,
    enumerate_videos,
)
from yt_song_to_instrumental.history import HistoryDB


def _make_info(video_id: str = "abc123", title: str = "Test Song") -> dict:
    return {
        "id": video_id,
        "title": title,
        "webpage_url": f"https://youtube.com/watch?v={video_id}",
        "artist": "Test Artist",
        "album": "Test Album",
        "channel": "Test Channel",
        "channel_url": "https://youtube.com/c/testchannel",
        "thumbnails": [{"url": "https://img.youtube.com/maxres.jpg", "preference": 10}],
    }


class TestFindThumbnail:
    def test_finds_jpg(self, tmp_path):
        (tmp_path / "abc123.jpg").touch()
        result = _find_thumbnail(tmp_path, "abc123")
        assert result == tmp_path / "abc123.jpg"

    def test_finds_webp(self, tmp_path):
        (tmp_path / "abc123.webp").touch()
        result = _find_thumbnail(tmp_path, "abc123")
        assert result == tmp_path / "abc123.webp"

    def test_returns_empty_path_when_missing(self, tmp_path):
        result = _find_thumbnail(tmp_path, "abc123")
        assert result == Path("")


class TestEnumerateVideos:
    def _ydl_returning(self, *infos):
        instances = []
        for info in infos:
            inst = MagicMock()
            inst.__enter__ = MagicMock(return_value=inst)
            inst.__exit__ = MagicMock(return_value=False)
            inst.extract_info.return_value = info
            instances.append(inst)
        return instances

    def test_single_video_url_passes_through(self):
        info = {"id": "abc", "title": "T", "webpage_url": "https://yt.com/watch?v=abc"}
        instances = self._ydl_returning(info)
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=instances):
            result = enumerate_videos("https://yt.com/watch?v=abc")
        assert result == [info]

    def test_plain_playlist_returns_entries(self):
        entries = [{"id": "a", "title": "A"}, {"id": "b", "title": "B"}]
        playlist = {"_type": "playlist", "entries": entries}
        instances = self._ydl_returning(playlist)
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=instances):
            result = enumerate_videos("https://yt.com/playlist?list=X")
        assert result == entries

    def test_empty_channel_is_not_downloaded_as_a_video(self, tmp_path):
        channel = {"id": "example-channel", "_type": "playlist", "entries": [],
                   "title": "Example Channel", "webpage_url": "https://yt.com/@example/videos"}
        instances = self._ydl_returning(channel)
        db = HistoryDB(tmp_path / "history.db")
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=instances) as ydl:
            assert download_tracks(channel["webpage_url"], db, tmp_path) == []
        assert ydl.call_count == 1
        assert db.get_all_downloads() == []
        db.close()

    def test_playlist_without_entries_is_not_a_single_video(self):
        playlist = {"_type": "playlist", "id": "example-list", "title": "Example"}
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=self._ydl_returning(playlist)):
            assert enumerate_videos("https://yt.com/playlist?list=example") == []

    def test_empty_release_does_not_fall_back_to_album_download(self):
        releases = {"_type": "playlist", "entries": [
            {"_type": "playlist", "id": "example-album", "url": "https://yt.com/playlist?list=example"}]}
        empty_album = {"_type": "playlist", "entries": []}
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=self._ydl_returning(releases, empty_album)):
            assert enumerate_videos("https://yt.com/@example/releases", tab="releases") == []

    def test_tabbed_channel_picks_videos_tab_only(self):
        tabbed = {
            "_type": "playlist",
            "entries": [
                {"_type": "playlist", "title": "X - Videos", "webpage_url": "https://yt.com/@x/videos", "url": "https://yt.com/@x/videos"},
                {"_type": "playlist", "title": "X - Live",   "webpage_url": "https://yt.com/@x/streams", "url": "https://yt.com/@x/streams"},
                {"_type": "playlist", "title": "X - Shorts", "webpage_url": "https://yt.com/@x/shorts",  "url": "https://yt.com/@x/shorts"},
            ],
        }
        videos_only = {
            "_type": "playlist",
            "entries": [
                {"id": "v1", "title": "Video 1", "webpage_url": "https://yt.com/watch?v=v1"},
                {"id": "v2", "title": "Video 2", "webpage_url": "https://yt.com/watch?v=v2"},
            ],
        }
        instances = self._ydl_returning(tabbed, videos_only)
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=instances):
            result = enumerate_videos("https://yt.com/@x")
        assert [e["id"] for e in result] == ["v1", "v2"]

    def test_tabbed_channel_no_videos_tab_returns_empty(self):
        tabbed = {
            "_type": "playlist",
            "entries": [
                {"_type": "playlist", "title": "X - Shorts", "webpage_url": "https://yt.com/@x/shorts"},
            ],
        }
        instances = self._ydl_returning(tabbed)
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=instances):
            result = enumerate_videos("https://yt.com/@x")
        assert result == []

    def test_tabbed_channel_picks_releases_tab(self):
        tabbed = {
            "_type": "playlist",
            "entries": [
                {"_type": "playlist", "title": "X - Videos", "webpage_url": "https://yt.com/@x/videos", "url": "https://yt.com/@x/videos"},
                {"_type": "playlist", "title": "X - Releases", "webpage_url": "https://yt.com/@x/releases", "url": "https://yt.com/@x/releases"},
            ],
        }
        releases_playlist_list = {
            "_type": "playlist",
            "entries": [
                {
                    "_type": "playlist",
                    "title": "Album 1",
                    "url": "https://yt.com/playlist?list=ALB1",
                    "webpage_url": "https://yt.com/playlist?list=ALB1",
                }
            ],
        }
        album_contents = {
            "_type": "playlist",
            "entries": [
                {"id": "r1", "title": "Release Track 1", "webpage_url": "https://yt.com/watch?v=r1"},
            ],
        }
        instances = self._ydl_returning(tabbed, releases_playlist_list, album_contents)
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=instances):
            result = enumerate_videos("https://yt.com/@x", tab="releases")
        assert [e["id"] for e in result] == ["r1"]

    def test_after_date_filters_entries_with_upload_date(self):
        entries = [
            {"id": "old", "title": "Old", "upload_date": "20250101"},
            {"id": "new", "title": "New", "upload_date": "20260601"},
        ]
        playlist = {"_type": "playlist", "entries": entries}
        instances = self._ydl_returning(playlist)
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=instances):
            result = enumerate_videos("https://yt.com/playlist?list=X", after_date="20260101")
        assert [e["id"] for e in result] == ["new"]

    def test_entries_without_upload_date_pass_through_under_after_date(self):
        entries = [{"id": "x", "title": "X"}]  # no upload_date field
        playlist = {"_type": "playlist", "entries": entries}
        instances = self._ydl_returning(playlist)
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=instances):
            result = enumerate_videos("https://yt.com/playlist?list=X", after_date="20260101")
        assert [e["id"] for e in result] == ["x"]

    def test_extract_returns_none_yields_empty(self):
        instances = self._ydl_returning(None)
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=instances):
            result = enumerate_videos("https://yt.com/bad")
        assert result == []


class TestDedupeEntriesPreferAudio:
    def test_audio_wins_over_music_video(self):
        entries = [
            {"id": "v1", "title": "Static Crown (Official Music Video)"},
            {"id": "a1", "title": "Static Crown (Audio)"},
        ]
        result = dedupe_entries_prefer_audio(entries)
        assert len(result) == 1
        assert result[0]["id"] == "a1"

    def test_audio_wins_regardless_of_order(self):
        entries = [
            {"id": "a1", "title": "Static Crown (Audio)"},
            {"id": "v1", "title": "Static Crown (Official Music Video)"},
        ]
        result = dedupe_entries_prefer_audio(entries)
        assert len(result) == 1
        assert result[0]["id"] == "a1"

    def test_unique_titles_pass_through(self):
        entries = [
            {"id": "1", "title": "Velvetine"},
            {"id": "2", "title": "Downfall"},
        ]
        result = dedupe_entries_prefer_audio(entries)
        assert [e["id"] for e in result] == ["1", "2"]

    def test_preserves_first_seen_order(self):
        entries = [
            {"id": "1", "title": "A (Audio)"},
            {"id": "2", "title": "B (Audio)"},
            {"id": "3", "title": "A (Music Video)"},
        ]
        result = dedupe_entries_prefer_audio(entries)
        # A's slot was claimed first, B comes second; the duplicate "A (Music Video)"
        # loses on priority and the order stays [A, B].
        assert [e["id"] for e in result] == ["1", "2"]

    def test_no_marker_versions_kept_as_is(self):
        # Two entries with no audio/video marker — both priority 1, tie broken
        # by smaller video_id ("1" < "2").
        entries = [
            {"id": "1", "title": "Track"},
            {"id": "2", "title": "Track"},
        ]
        result = dedupe_entries_prefer_audio(entries)
        assert len(result) == 1
        assert result[0]["id"] == "1"

    def test_priority_tie_broken_by_video_id_regardless_of_order(self):
        # Two same-title, no-marker uploads — the pick must be deterministic
        # (smaller video_id) even when enumeration order flips between runs.
        forward = dedupe_entries_prefer_audio([
            {"id": "zzz", "title": "Same Song"},
            {"id": "aaa", "title": "Same Song"},
        ])
        reverse = dedupe_entries_prefer_audio([
            {"id": "aaa", "title": "Same Song"},
            {"id": "zzz", "title": "Same Song"},
        ])
        assert forward[0]["id"] == "aaa"
        assert reverse[0]["id"] == "aaa"

    def test_entries_without_title_keyed_by_id(self):
        entries = [
            {"id": "a", "title": ""},
            {"id": "b", "title": ""},
        ]
        result = dedupe_entries_prefer_audio(entries)
        # Both lack a usable title-based key; id-based bucketing keeps them separate.
        assert {e["id"] for e in result} == {"a", "b"}


class TestDownloadTracks:
    def test_skips_already_downloaded(self, tmp_path):
        db = HistoryDB(db_path=":memory:")
        db.record_download(
            video_id="abc123", url="u", title="t", artist="a", album="al",
            channel_name="c", channel_url="cu", audio_path="p", thumbnail_path="tp",
        )

        playlist_info = {"id": "abc123", "title": "T", "entries": [_make_info()]}

        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL") as mock_ydl_cls:
            instance = MagicMock()
            instance.__enter__ = MagicMock(return_value=instance)
            instance.__exit__ = MagicMock(return_value=False)
            instance.extract_info.return_value = playlist_info
            mock_ydl_cls.return_value = instance

            results = download_tracks("https://youtube.com/watch?v=abc123", db, tmp_path)

        assert len(results) == 0

    def test_downloads_new_track(self, tmp_path):
        db = HistoryDB(db_path=":memory:")
        info = _make_info()
        playlist_info = {"entries": [info]}

        (tmp_path / "abc123.wav").touch()
        (tmp_path / "abc123.jpg").touch()

        mock_extract_instance = MagicMock()
        mock_extract_instance.__enter__ = MagicMock(return_value=mock_extract_instance)
        mock_extract_instance.__exit__ = MagicMock(return_value=False)
        mock_extract_instance.extract_info.return_value = playlist_info

        mock_dl_instance = MagicMock()
        mock_dl_instance.__enter__ = MagicMock(return_value=mock_dl_instance)
        mock_dl_instance.__exit__ = MagicMock(return_value=False)
        mock_dl_instance.extract_info.return_value = info

        call_count = 0

        def side_effect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return mock_extract_instance
            return mock_dl_instance

        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", side_effect=side_effect):
            results = download_tracks("https://youtube.com/watch?v=abc123", db, tmp_path)

        assert len(results) == 1
        assert results[0].video_id == "abc123"
        assert results[0].title == "Test Song"
        assert db.is_downloaded("abc123")

    def test_returns_empty_on_extract_failure(self, tmp_path):
        db = HistoryDB(db_path=":memory:")

        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL") as mock_ydl_cls:
            instance = MagicMock()
            instance.__enter__ = MagicMock(return_value=instance)
            instance.__exit__ = MagicMock(return_value=False)
            instance.extract_info.return_value = None
            mock_ydl_cls.return_value = instance

            results = download_tracks("https://youtube.com/watch?v=bad", db, tmp_path)

        assert len(results) == 0


class TestDiscographySource:
    CHANNEL = "UC" + "x" * 22
    URL = f"https://www.youtube.com/channel/{CHANNEL}"

    def test_entries_carry_artist_album_and_watch_url(self):
        tracks = [{"id": "vid00000001", "title": "First", "album": "Example Release"},
                  {"id": "vid00000002", "title": "Second", "album": ""}]
        with patch("yt_song_to_instrumental.downloader.list_discography_tracks",
                   return_value=("Example Artist - Topic", tracks)) as lookup:
            result = enumerate_videos(self.URL, after_date="20240101", tab="discography", strict=True)
        lookup.assert_called_once_with(self.CHANNEL, "2024")
        assert [entry["id"] for entry in result] == ["vid00000001", "vid00000002"]
        assert result[0]["url"] == "https://www.youtube.com/watch?v=vid00000001"
        assert result[0]["_album_title"] == "Example Release"
        assert "_album_title" not in result[1]
        assert all(entry["_source_channel"] == "Example Artist" for entry in result)
        assert all(entry["_source_channel_id"] == self.CHANNEL for entry in result)

    def test_does_not_use_tab_extraction(self):
        with patch("yt_song_to_instrumental.downloader.list_discography_tracks", return_value=("Artist", [])), \
             patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL") as ydl:
            assert enumerate_videos(self.URL, tab="discography") == []
        ydl.assert_not_called()

    def test_strict_scan_reports_lookup_failure(self):
        with patch("yt_song_to_instrumental.downloader.list_discography_tracks", side_effect=RuntimeError("offline")):
            assert enumerate_videos(self.URL, tab="discography") == []
            try:
                enumerate_videos(self.URL, tab="discography", strict=True)
            except RuntimeError:
                failed = True
            else:
                failed = False
            assert failed

    def test_requires_channel_id_url(self):
        with patch("yt_song_to_instrumental.downloader.list_discography_tracks") as lookup:
            assert enumerate_videos("https://yt.com/@example", tab="discography") == []
            try:
                enumerate_videos("https://yt.com/@example", tab="discography", strict=True)
            except ValueError:
                failed = True
            else:
                failed = False
            assert failed
        lookup.assert_not_called()

    def test_track_already_uploaded_from_another_source_is_not_downloaded(self, tmp_path):
        db = HistoryDB(tmp_path / "history.db")
        db.record_download(video_id="oldsource01", url="https://yt.com/watch?v=oldsource01", title="First",
                           artist="Example Artist", album="", channel_name="Example Artist", channel_url="",
                           audio_path="a.wav", thumbnail_path="a.webp")
        db.record_upload("oldsource01", "model", "upload00001", "public")
        entries = [{"id": "vid00000001", "title": "first", "url": "https://www.youtube.com/watch?v=vid00000001",
                    "_source_channel": "Example Artist", "_source_channel_id": self.CHANNEL}]
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL") as ydl:
            assert download_tracks(self.URL, db, tmp_path, tab="discography", entries=entries) == []
        ydl.assert_not_called()
        db.close()

    def test_featured_credit_difference_is_the_same_recording_but_versions_are_not(self, tmp_path):
        db = HistoryDB(tmp_path / "history.db")
        db.record_download(video_id="oldsource01", url="https://yt.com/watch?v=oldsource01",
                           title="First (feat. Guest)", artist="Example Artist", album="",
                           channel_name="Example Artist", channel_url="", audio_path="a.wav", thumbnail_path="a.webp")
        db.record_upload("oldsource01", "model", "upload00001", "public")
        same = [{"id": "vid00000001", "title": "First", "url": "https://www.youtube.com/watch?v=vid00000001",
                 "_source_channel": "Example Artist"}]
        remix = [{"id": "vid00000002", "title": "First (Remix)", "url": "https://www.youtube.com/watch?v=vid00000002",
                  "_source_channel": "Example Artist"}]
        instance = MagicMock()
        instance.__enter__.return_value.extract_info.return_value = None
        with patch("yt_song_to_instrumental.downloader.yt_dlp.YoutubeDL", return_value=instance) as ydl:
            assert download_tracks(self.URL, db, tmp_path, entries=same) == []
            ydl.assert_not_called()
            download_tracks(self.URL, db, tmp_path, entries=remix)
            ydl.assert_called()
        db.close()


class TestGenericCatalogTitle:
    def _resolve(self, video_title, catalog_title, channel="Example Artist"):
        from yt_song_to_instrumental.downloader import _resolve_metadata
        from yt_song_to_instrumental.music_metadata import TrackMetadata
        info = {"id": "vid00000001", "title": video_title, "channel": channel}
        return _resolve_metadata(info, TrackMetadata(title=catalog_title, artists=["Example Artist"], album=""))

    def test_marker_only_catalog_title_falls_back_to_video_title(self):
        meta = self._resolve("EXAMPLE ARTIST - Night Drive (Official Visualizer)", "Official")
        assert meta["title"] == "Night Drive"

    def test_bracketed_marker_and_feature_credit(self):
        meta = self._resolve("Example Artist - Night Drive (feat. Guest) [Official Visualizer]", "Official")
        assert meta["title"] == "Night Drive (feat. Guest)"

    def test_song_really_named_like_a_marker_is_kept(self):
        assert self._resolve("Official", "Official", "Example Artist - Topic")["title"] == "Official"
        assert self._resolve("Example Artist - Audio (Official Video)", "Audio")["title"] == "Audio"

    def test_normal_catalog_title_is_still_authoritative(self):
        assert self._resolve("Example Artist - Night Drive (Official Video)", "Night Drive")["title"] == "Night Drive"
