import argparse
import logging
import sys
from typing import NoReturn
from pathlib import Path

import yaml
from pydantic import ValidationError

from yt_song_to_instrumental.config import (
    AppConfig,
    LabelConfig,
    Source,
    YouTubeConfig,
    load_label_config,
)
from yt_song_to_instrumental.constants import (
    SOURCE_TABS,
    AVAILABLE_MODELS,
    DEFAULT_MODEL,
    SOURCE_SINGLE_QUEUE_COUNT,
    LABEL_CONFIG_EXAMPLE_FILENAME,
    LABEL_CONFIG_FILENAME,
    VALID_PRIVACY_STATUSES,
    PLAYLIST_RETRY_OPTION,
    PLAYLIST_RETRY_HELP,
    PLAYLIST_RETRY_REPORT,
    PLAYLIST_RECOVERY_BATCH_SIZE,
    RETRYABLE_PIPELINE_FAILURE_ERROR,
    RETRYABLE_PIPELINE_FAILURE_STATUSES,
)
from yt_song_to_instrumental.history import HistoryDB
from yt_song_to_instrumental.source_refresh import SourceCoordinator
from yt_song_to_instrumental.pipeline import PipelineReport, process_url
from yt_song_to_instrumental.preview import PreviewReport, preview_url
from yt_song_to_instrumental.playlists import queue_unassigned_shorts, retry_playlist_assignments
from yt_song_to_instrumental.uploader import authenticate
from yt_song_to_instrumental.priority import (
    enqueue_priority_request,
    process_priority_requests,
)

logger = logging.getLogger(__name__)


def _fail(message: str) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(1)


def _load_label_config_or_exit() -> LabelConfig:
    try:
        return load_label_config()
    except FileNotFoundError:
        _fail(
            f"config file '{LABEL_CONFIG_FILENAME}' not found — "
            f"create it from '{LABEL_CONFIG_EXAMPLE_FILENAME}'"
        )
    except (KeyError, ValueError, yaml.YAMLError) as e:
        _fail(f"config file '{LABEL_CONFIG_FILENAME}' is invalid: {e}")


def _youtube_config_or_exit() -> YouTubeConfig:
    try:
        return YouTubeConfig()
    except ValidationError as e:
        _fail(f"missing or invalid YouTube credentials (see .env.example): {e}")


def _list_models() -> None:
    from yt_song_to_instrumental.separator import get_separator

    print("Available separation models:\n")
    for model_id in AVAILABLE_MODELS:
        backend = get_separator(model_id)
        print(f"  {model_id:12s}  {backend.name()}")
        print(f"               GPU required: {'Yes' if backend.gpu_required() else 'No'}")
        print(f"               Min memory:   {backend.min_memory_gb()} GB")
        print()


def _format_upload_date(yyyymmdd: str | None) -> str:
    if not yyyymmdd or len(yyyymmdd) != 8 or not yyyymmdd.isdigit():
        return "????-??-??"
    return f"{yyyymmdd[0:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:8]}"


def _print_preview_report(report: PreviewReport) -> None:
    print(f"\n--- Preview: {report.source_url} ---")
    if report.after_date:
        print(f"after_date: {report.after_date}")
    if report.enumeration_failed:
        print("Could not enumerate the source URL (yt-dlp returned nothing).")
        return
    print(f"Total seen: {report.total_seen}")
    if report.duplicates_dropped:
        print(f"Duplicates dropped (audio preferred): {report.duplicates_dropped}")
    if report.filtered_by_date:
        print(f"Filtered by after_date {report.after_date}: {report.filtered_by_date}")
    print(f"Already in history: {report.skipped_existing}")
    print(f"New videos: {len(report.new_videos)}")

    def _format_track_line(t) -> str:
        date = _format_upload_date(t.upload_date)
        return f"[{date}] {t.projected_video_title}"

    # Sort newest-first per playlist so the user can scan recent uploads at the
    # top and decide whether to tighten label.yml's after_date.
    def _date_key(t) -> str:
        return t.upload_date or "00000000"

    artist_groups: dict[str, list] = {}
    album_groups: dict[str, list] = {}
    for t in report.new_videos:
        for pl in t.projected_artist_playlists:
            artist_groups.setdefault(pl, []).append(t)
        if t.projected_album_playlist:
            album_groups.setdefault(t.projected_album_playlist, []).append(t)

    if artist_groups:
        print(f"\nArtist playlists ({len(artist_groups)}):")
        for name in sorted(artist_groups, key=lambda n: (-len(artist_groups[n]), n)):
            tracks = sorted(artist_groups[name], key=_date_key, reverse=True)
            print(f"\n{name}  ({len(tracks)})")
            for t in tracks:
                print(f"  - {_format_track_line(t)}")
    else:
        print("\nNo artist playlists projected.")

    if album_groups:
        print(f"\nAlbum playlists ({len(album_groups)}):")
        for name in sorted(album_groups):
            tracks = sorted(album_groups[name], key=_date_key, reverse=True)
            print(f"\n{name}  ({len(tracks)})")
            for t in tracks:
                print(f"  - {_format_track_line(t)}")
    else:
        print("\nNo album playlists projected (no album metadata available).")

    unenriched = [t for t in report.new_videos if not t.enriched]
    if unenriched:
        print(f"\nWARNING: {len(unenriched)} videos had no YTMusic match — artist/album may be guessed from uploader/title.")


def _print_pipeline_report(report: PipelineReport) -> None:
    print(f"\n--- Pipeline Report ---")
    print(f"Downloaded:  {report.downloaded}")
    print(f"Separated:   {report.separated}")
    print(f"Uploaded:    {report.uploaded}")
    print(f"Skipped:     {report.skipped}")
    print(f"Failed:      {report.failed}")

    if report.tracks:
        print(f"\nTracks:")
        for t in report.tracks:
            status_str = t.status
            if t.reason:
                status_str += f" ({t.reason})"
            display = t.rendered_title or f"{t.artist} — {t.title}"
            line = f"  [{status_str}] {display}"
            if t.youtube_upload_id:
                line += f" → https://youtu.be/{t.youtube_upload_id}"
            print(line)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Download songs, extract instrumentals, and upload to YouTube",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("url", nargs="?", help="YouTube URL (video, playlist, or channel). If omitted, uses `sources:` from label.yml.")
    parser.add_argument("--model", choices=AVAILABLE_MODELS, default=None, help="Separation model to use. If omitted, uses default_model from label.yml (which itself defaults to '" + DEFAULT_MODEL + "').")
    parser.add_argument("--skip-upload", action="store_true", help="Separate only, do not upload")
    parser.add_argument("--skip-download", action="store_true", help="Process already-downloaded files only")
    parser.add_argument("--privacy", choices=VALID_PRIVACY_STATUSES, default=None, help="YouTube privacy status")
    parser.add_argument("--dry-run", action="store_true", help="Show projected downloads and playlists without doing anything")
    parser.add_argument("--list-models", action="store_true", help="List available separator models and exit")
    parser.add_argument("--artist", default="", help="Override artist name for all tracks")
    parser.add_argument("--album", default="", help="Override album name for all tracks")
    parser.add_argument("--after-date", default=None, help="Only process videos uploaded after this date (YYYYMMDD). Valid only with an explicit URL, not with sources mode.")
    parser.add_argument("--upload-timeout", type=float, default=None, help="Cap on cumulative retry wait (minutes) for a single upload that hits YouTube's rate limit. Default: no cap, retry indefinitely.")
    parser.add_argument("--sync-channel", action="store_true", help="Update YouTube channel metadata from label.yml")
    parser.add_argument("--no-cleanup", action="store_true", help="Skip post-upload cleanup of on-disk artifacts (raw WAV, stems, rendered MP4). Default: cleanup is on.")
    parser.add_argument("--cleanup-uploaded", action="store_true", help="Sweep on-disk artifacts for every track already in the uploads table, then exit. Use to reclaim disk after enabling cleanup on an existing install.")
    parser.add_argument("--trim-silence", action="store_true", default=None, help="Trim vocals-only silence from start/end of instrumentals")
    parser.add_argument("--no-trim-silence", action="store_true", help="Do not trim silence even if enabled in config")
    parser.add_argument("--tab", choices=list(SOURCE_TABS), default=None, help="Source tab to scan (videos, releases or discography). Default: videos")
    parser.add_argument("--preserve-original-video-title", "--is-uploader", dest="preserve_original_video_title", action="store_true", help="Preserve original video title without applying label template formatting")
    parser.add_argument("--shorts-only", action="store_true", help="Process and upload YouTube Shorts only (skip long-form video rendering/uploading)")
    parser.add_argument("--upload-short", action="store_true", help="Force Shorts upload for all processed tracks in this run")
    parser.add_argument("--upload-short-if-music-video", action="store_true", help="Upload Shorts only if detected as music video in this run")
    parser.add_argument("--no-upload-short", action="store_true", help="Do not upload Shorts in this run")
    parser.add_argument("--enqueue-priority", metavar="YOUTUBE_URL", help="Put one requested video at the front of the upload queue, then exit")
    parser.add_argument("--priority-short", action="store_true", help="Require a Short after the priority instrumental, even when regular Shorts are disabled")
    parser.add_argument(
        "--priority-short-start",
        type=float,
        default=None,
        metavar="SECONDS",
        help="Start the requested Short this many seconds into the song (defaults to precise half of the video)",
    )
    parser.add_argument("--list-priority", action="store_true", help="List priority instrumental requests, then exit")
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable verbose logging")

    parser.add_argument(PLAYLIST_RETRY_OPTION, action="store_true", help=PLAYLIST_RETRY_HELP)
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    if args.list_models:
        _list_models()
        return

    if args.enqueue_priority:
        if args.url:
            parser.error("Do not combine a positional URL with --enqueue-priority")
        app_config = AppConfig()
        try:
            request = enqueue_priority_request(
                args.enqueue_priority,
                app_config.db_path,
                upload_short=args.priority_short,
                short_start_seconds=args.priority_short_start,
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(
            f"Priority request #{request.id} is {request.status} and is first in queue: "
            f"{request.url}"
        )
        if request.upload_short:
            start_desc = (
                f"starting at {request.short_start_seconds:g}s"
                if request.short_start_seconds is not None
                else "starting at precise half of the video"
            )
            print(
                f"Requested outputs: instrumental, then Short {start_desc}"
            )
        return

    if args.priority_short or args.priority_short_start is not None:
        parser.error("--priority-short options require --enqueue-priority")

    if args.list_priority:
        if args.url:
            parser.error("Do not combine a positional URL with --list-priority")
        app_config = AppConfig()
        history = HistoryDB(app_config.db_path)
        try:
            requests = history.list_priority_requests()
        finally:
            history.close()
        if not requests:
            print("No priority requests.")
            return
        for request in requests:
            line = f"#{request.id} [{request.status}] {request.url}"
            if request.upload_short:
                start_desc = (
                    f"Short at {request.short_start_seconds:g}s"
                    if request.short_start_seconds is not None
                    else "Short at video midpoint"
                )
                line += f" [{start_desc}]"
            if request.error:
                line += f" ({request.error})"
            print(line)
        return

    if args.retry_playlists:
        if args.url or args.skip_upload or args.dry_run:
            parser.error(PLAYLIST_RETRY_HELP)
        app_config = AppConfig()
        label_config = _load_label_config_or_exit()
        yt_config = _youtube_config_or_exit()
        service = authenticate(yt_config.client_secrets_file, yt_config.token_file)
        history = HistoryDB(app_config.db_path)
        try:
            queue_unassigned_shorts(history)
            retry_playlist_assignments(service, history, label_config, limit=PLAYLIST_RECOVERY_BATCH_SIZE)
        finally:
            history.close()
        print(PLAYLIST_RETRY_REPORT)
        return

    if args.cleanup_uploaded:
        from yt_song_to_instrumental.cleanup import (
            cleanup_all_uploaded,
            cleanup_orphan_artifacts,
        )
        app_config = AppConfig()
        history = HistoryDB(app_config.db_path)
        try:
            tmp_path = Path(app_config.tmp_dir)
            out_path = Path(app_config.output_dir)
            uploaded = cleanup_all_uploaded(history, tmp_path, out_path)
            orphans = cleanup_orphan_artifacts(history, tmp_path, out_path)
            total_files = len(uploaded.removed_files) + len(orphans.removed_files)
            total_mb = (uploaded.bytes_freed + orphans.bytes_freed) / (1024 * 1024)
            print(
                f"Cleanup complete: {total_files} files removed ({total_mb:.1f} MB freed) "
                f"— {len(uploaded.removed_files)} from uploaded tracks, "
                f"{len(orphans.removed_files)} orphans (no matching DB row)."
            )
        finally:
            history.close()
        return

    if args.sync_channel:
        label_config = _load_label_config_or_exit()
        yt_config = _youtube_config_or_exit()
        from yt_song_to_instrumental.channel import sync_channel_metadata
        service = authenticate(yt_config.client_secrets_file, yt_config.token_file)
        sync_channel_metadata(service, label_config)
        print("Channel metadata synced.")
        return

    app_config = AppConfig()
    label_config = _load_label_config_or_exit()
    effective_model = args.model or label_config.default_model

    if args.upload_short and args.upload_short_if_music_video:
        parser.error("Cannot specify both --upload-short and --upload-short-if-music-video")

    if args.upload_short:
        label_config.upload_short = True
        label_config.upload_short_if_music_video = False
    elif args.upload_short_if_music_video:
        label_config.upload_short = False
        label_config.upload_short_if_music_video = True
    elif args.no_upload_short:
        label_config.upload_short = False
        label_config.upload_short_if_music_video = False
    elif args.shorts_only and not label_config.upload_short and not label_config.upload_short_if_music_video:
        label_config.upload_short_if_music_video = True

    # Determine trim_silence setting: CLI flags override config file
    if args.trim_silence:
        trim_silence = True
    elif args.no_trim_silence:
        trim_silence = False
    else:
        trim_silence = label_config.trim_silence

    if args.url:
        sources_to_run: list[Source] = [
            Source(
                url=args.url,
                after_date=args.after_date,
                preserve_original_video_title=args.preserve_original_video_title,
                tab=args.tab or label_config.tab,
            )
        ]
    elif label_config.sources:
        if args.after_date:
            parser.error(
                "--after-date is only valid with an explicit URL; sources in label.yml carry per-entry after_date"
            )
        if args.tab:
            sources_to_run = [
                Source(
                    url=s.url,
                    after_date=s.after_date,
                    preserve_original_video_title=s.preserve_original_video_title,
                    tab=args.tab,
                )
                for s in label_config.sources
            ]
        else:
            sources_to_run = list(label_config.sources)
    else:
        parser.error("url is required (no sources defined in label.yml)")

    if (args.artist or args.album) and len(sources_to_run) > 1:
        logger.warning(
            "--artist/--album override is being applied to %d sources — usually you want this only for a single URL",
            len(sources_to_run),
        )

    history = HistoryDB(app_config.db_path)
    retryable_failure = False

    try:
        if args.dry_run:
            for src in sources_to_run:
                report = preview_url(
                    url=src.url,
                    label_config=label_config,
                    history=history,
                    after_date=src.after_date,
                    model_name=effective_model,
                    preserve_original_video_title=args.preserve_original_video_title or src.preserve_original_video_title,
                    tab=src.tab,
                    create_album_playlists=src.create_album_playlists,
                )
                _print_preview_report(report)
            return

        history.requeue_failed_priority_requests()
        recovered_priority_requests = history.requeue_processing_priority_requests()
        if recovered_priority_requests:
            logger.warning(
                "Recovered %d interrupted priority request(s)",
                recovered_priority_requests,
            )

        service = None
        if not args.skip_upload:
            yt_config = _youtube_config_or_exit()
            service = authenticate(yt_config.client_secrets_file, yt_config.token_file)

        coordinator = None
        if not args.url and not args.skip_upload and not args.skip_download:
            coordinator = SourceCoordinator(sources_to_run, history, Path(app_config.tmp_dir),
                                            effective_model, label_config, args.shorts_only)
            coordinator.refresh()
            # Every source is now discovered before draining the shared queue.
            sources_to_run = sources_to_run[:SOURCE_SINGLE_QUEUE_COUNT]

        upload_timeout_seconds = args.upload_timeout * 60 if args.upload_timeout else None
        shared_separator = None
        drain_priority_requests = None
        if not args.skip_upload and not args.shorts_only:
            from yt_song_to_instrumental.separator import get_separator

            shared_separator = get_separator(effective_model)

            def _drain_priority_requests() -> None:
                nonlocal retryable_failure
                priority_results = process_priority_requests(
                    config=app_config,
                    label_config=label_config,
                    service=service,
                    history=history,
                    separator=shared_separator,
                    model_name=effective_model,
                    privacy=args.privacy,
                    upload_max_wait_seconds=upload_timeout_seconds,
                    cleanup_after_upload=not args.no_cleanup,
                    trim_silence=trim_silence,
                    coordinator=coordinator,
                )
                for _, priority_report in priority_results:
                    _print_pipeline_report(priority_report)
                    if any(
                        track.status in RETRYABLE_PIPELINE_FAILURE_STATUSES
                        for track in priority_report.tracks
                    ):
                        retryable_failure = True

            drain_priority_requests = _drain_priority_requests
            drain_priority_requests()

        for src in sources_to_run:
            report = process_url(
                url=src.url,
                config=app_config,
                label_config=label_config,
                service=service,
                model_name=effective_model,
                privacy=args.privacy,
                skip_upload=args.skip_upload,
                skip_download=args.skip_download,
                artist_override=args.artist,
                album_override=args.album,
                after_date=src.after_date,
                history=history,
                upload_max_wait_seconds=upload_timeout_seconds,
                cleanup_after_upload=not args.no_cleanup,
                trim_silence=trim_silence,
                preserve_original_video_title=args.preserve_original_video_title or (src.preserve_original_video_title if coordinator is None else False),
                tab=src.tab,
                shorts_only=args.shorts_only,
                create_album_playlists=src.create_album_playlists,
                video_channel_url=src.video_channel_url,
                separator=shared_separator,
                before_track=drain_priority_requests,
                coordinator=coordinator,
            )
            _print_pipeline_report(report)
            if any(track.status in RETRYABLE_PIPELINE_FAILURE_STATUSES for track in report.tracks):
                retryable_failure = True
            if drain_priority_requests is not None:
                drain_priority_requests()
        if coordinator is not None and coordinator.failed_sources:
            retryable_failure = True
    finally:
        history.close()
    if retryable_failure:
        _fail(RETRYABLE_PIPELINE_FAILURE_ERROR)


if __name__ == "__main__":
    main()
