"""Command-line interface for yt-transcript."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import __version__
from .chapters import parse_chapters_file
from .cleaner import CleanOptions, clean_transcript
from .exporters import export_transcript
from .fetcher import (
    HttpClient,
    TranscriptError,
    extract_video_id,
    fetch_transcript,
    list_caption_tracks,
)
from .models import Chapter, Transcript
from .parsers import load_transcript_file
from .search import search_transcript


def _add_cleaning_args(parser: argparse.ArgumentParser, *, default_clean: bool = True) -> None:
    group = parser.add_argument_group("cleaning options")
    if default_clean:
        group.add_argument(
            "--no-dedup",
            action="store_true",
            help="Disable overlapping auto-caption deduplication",
        )
        group.add_argument(
            "--keep-brackets",
            action="store_true",
            help="Keep bracketed sound tags such as [Music] and [Applause]",
        )
    else:
        group.add_argument(
            "--clean",
            action="store_true",
            help="Run deduplication and bracket-tag cleanup before exporting",
        )
    group.add_argument(
        "--strip-fillers",
        action="store_true",
        help="Remove standalone hesitation fillers (um, uh, erm, hmm)",
    )
    group.add_argument(
        "--restitch",
        action="store_true",
        help="Re-stitch fragmented cues into full sentences",
    )
    group.add_argument(
        "--max-gap",
        type=float,
        default=1.5,
        help="Maximum pause in seconds when re-stitching sentences (default: 1.5)",
    )
    group.add_argument(
        "--max-duration",
        type=float,
        default=30.0,
        help="Maximum stitched segment duration in seconds (default: 30.0)",
    )
    group.add_argument(
        "--max-chars",
        type=int,
        default=400,
        help="Maximum character length per stitched segment (default: 400)",
    )


def _add_chapter_and_export_args(
    parser: argparse.ArgumentParser,
    *,
    default_format: str = "md",
) -> None:
    chap_group = parser.add_argument_group("chapter options")
    chap_group.add_argument(
        "--chapters",
        type=str,
        default=None,
        help="Path to a chapter list file (plain text timestamps or JSON)",
    )
    chap_group.add_argument(
        "--interval",
        type=float,
        default=None,
        help="Auto-group into fixed-length sections of N seconds when no chapters exist",
    )

    exp_group = parser.add_argument_group("output options")
    exp_group.add_argument(
        "-f",
        "--format",
        choices=["md", "txt", "srt", "vtt", "json"],
        default=default_format,
        help=f"Export format (default: {default_format})",
    )
    exp_group.add_argument(
        "--no-timestamps",
        action="store_true",
        help="Omit inline timestamps in Markdown/text exports",
    )
    exp_group.add_argument(
        "--timestamps",
        action="store_true",
        help="Include inline timestamps in text exports",
    )
    exp_group.add_argument(
        "--no-metadata",
        action="store_true",
        help="Omit top-level title/metadata header in Markdown export",
    )
    exp_group.add_argument(
        "-o",
        "--output",
        type=str,
        default=None,
        help="Write output to a file instead of stdout",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="yt-transcript",
        description=(
            "Zero-dependency YouTube caption & subtitle toolkit: fetch, clean, "
            "chapter-segment, search, and export transcripts."
        ),
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    # fetch
    p_fetch = sub.add_parser(
        "fetch",
        help="Fetch captions from a YouTube URL or video ID and export",
    )
    p_fetch.add_argument("target", help="YouTube URL or 11-character video ID")
    p_fetch.add_argument(
        "-l",
        "--lang",
        default="en",
        help="Comma-separated preferred language codes in priority order (default: en)",
    )
    p_fetch.add_argument(
        "--auto-only",
        action="store_true",
        help="Prefer auto-generated captions over manual tracks",
    )
    p_fetch.add_argument(
        "--no-auto",
        action="store_true",
        help="Fail if only auto-generated captions are available",
    )
    p_fetch.add_argument(
        "--translate",
        default=None,
        help="Request YouTube server-side translation to this language code",
    )
    _add_cleaning_args(p_fetch, default_clean=True)
    _add_chapter_and_export_args(p_fetch, default_format="md")

    # tracks
    p_tracks = sub.add_parser(
        "tracks",
        help="List available caption tracks for a YouTube video",
    )
    p_tracks.add_argument("target", help="YouTube URL or 11-character video ID")
    p_tracks.add_argument("--json", action="store_true", help="Output track list as JSON")

    # clean
    p_clean = sub.add_parser(
        "clean",
        help="Clean, deduplicate, chapter-segment, and export a local caption file",
    )
    p_clean.add_argument("file", help="Path to local .srt, .vtt, .json3, .xml, or .json file")
    p_clean.add_argument(
        "--input-format",
        choices=["srt", "vtt", "json3", "xml", "json"],
        default=None,
        help="Override automatic input format detection",
    )
    p_clean.add_argument(
        "--video-id",
        default=None,
        help="Attach a YouTube video ID or URL so exports include jump links",
    )
    p_clean.add_argument("--title", default=None, help="Override transcript title")
    _add_cleaning_args(p_clean, default_clean=True)
    _add_chapter_and_export_args(p_clean, default_format="md")

    # search
    p_search = sub.add_parser(
        "search",
        help="Search a local caption file or YouTube video for keywords or regex",
    )
    p_search.add_argument("source", help="Local caption file path, YouTube URL, or video ID")
    p_search.add_argument("query", help="Keyword phrase or regular expression to search for")
    p_search.add_argument(
        "-l",
        "--lang",
        default="en",
        help="Comma-separated preferred languages when source is a YouTube video (default: en)",
    )
    p_search.add_argument(
        "--video-id",
        default=None,
        help="Attach a YouTube video ID or URL for jump links when searching a local file",
    )
    p_search.add_argument("-E", "--regex", action="store_true", help="Interpret query as regex")
    p_search.add_argument(
        "-s",
        "--case-sensitive",
        action="store_true",
        help="Perform case-sensitive search",
    )
    p_search.add_argument(
        "-C",
        "--context",
        type=int,
        default=1,
        help="Number of neighboring segments to include in context (default: 1)",
    )
    p_search.add_argument(
        "--no-clean",
        action="store_true",
        help="Skip deduplication and bracket cleanup before searching",
    )
    p_search.add_argument(
        "--restitch",
        action="store_true",
        help="Re-stitch sentences before searching",
    )
    p_search.add_argument("--json", action="store_true", help="Output matches as JSON")

    # convert
    p_convert = sub.add_parser(
        "convert",
        help="Convert a local caption file directly between SRT, VTT, JSON3, Markdown, Text, JSON",
    )
    p_convert.add_argument("file", help="Path to local caption file")
    p_convert.add_argument(
        "--input-format",
        choices=["srt", "vtt", "json3", "xml", "json"],
        default=None,
        help="Override automatic input format detection",
    )
    p_convert.add_argument(
        "--video-id",
        default=None,
        help="Attach a YouTube video ID or URL for jump links",
    )
    p_convert.add_argument("--title", default=None, help="Override transcript title")
    _add_cleaning_args(p_convert, default_clean=False)
    _add_chapter_and_export_args(p_convert, default_format="srt")

    return parser


def _resolve_video_id(raw: str | None) -> str | None:
    if not raw:
        return None
    return extract_video_id(raw)


def _write_output(text: str, output_path: str | None) -> None:
    if output_path:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def _load_chapters_arg(
    chapters_path: str | None,
    transcript: Transcript,
) -> list[Chapter] | None:
    if not chapters_path:
        return None
    return parse_chapters_file(chapters_path, total_duration=transcript.duration)


def _run_export(args: argparse.Namespace, transcript: Transcript) -> int:
    chapters = _load_chapters_arg(args.chapters, transcript)
    if chapters is not None:
        transcript.chapters = chapters

    if args.format == "txt":
        include_ts = bool(args.timestamps) and not bool(args.no_timestamps)
    else:
        include_ts = not bool(args.no_timestamps)

    rendered = export_transcript(
        transcript,
        args.format,
        include_timestamps=include_ts,
        include_metadata=not bool(args.no_metadata),
        chapters=chapters,
        interval_seconds=args.interval,
    )
    _write_output(rendered, args.output)
    return 0


def _cmd_fetch(args: argparse.Namespace, http_client: HttpClient | None) -> int:
    langs = [item.strip() for item in args.lang.split(",") if item.strip()]
    transcript = fetch_transcript(
        args.target,
        languages=langs or ["en"],
        prefer_manual=not args.auto_only,
        allow_generated=not args.no_auto,
        translate_to=args.translate,
        http_client=http_client,
    )
    chapters = _load_chapters_arg(args.chapters, transcript)
    if chapters is not None:
        transcript.chapters = chapters

    opts = CleanOptions(
        deduplicate=not args.no_dedup,
        remove_brackets=not args.keep_brackets,
        remove_fillers=args.strip_fillers,
        restitch=args.restitch,
        max_gap=args.max_gap,
        max_duration=args.max_duration,
        max_chars=args.max_chars,
    )
    cleaned = clean_transcript(transcript, opts)
    return _run_export(args, cleaned)


def _cmd_tracks(args: argparse.Namespace, http_client: HttpClient | None) -> int:
    meta, tracks = list_caption_tracks(args.target, http_client=http_client)
    if args.json:
        payload = {
            "video_id": meta.video_id,
            "title": meta.title,
            "author": meta.author,
            "track_count": len(tracks),
            "tracks": [t.to_dict() for t in tracks],
        }
        sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        return 0

    header = f"{meta.title} ({meta.video_id})" if meta.title else meta.video_id
    sys.stdout.write(f"Video: {header}\n")
    if not tracks:
        sys.stdout.write("No caption tracks available.\n")
        return 0

    sys.stdout.write(f"{'LANG':<10} {'KIND':<10} {'TRANSLATABLE':<13} NAME\n")
    for t in tracks:
        kind = "auto" if t.is_generated else "manual"
        trans = "yes" if t.is_translatable else "no"
        sys.stdout.write(f"{t.language_code:<10} {kind:<10} {trans:<13} {t.name}\n")
    return 0


def _cmd_clean(args: argparse.Namespace) -> int:
    vid = _resolve_video_id(args.video_id)
    transcript = load_transcript_file(
        args.file,
        fmt=args.input_format,
        video_id=vid,
        title=args.title,
    )
    chapters = _load_chapters_arg(args.chapters, transcript)
    if chapters is not None:
        transcript.chapters = chapters

    opts = CleanOptions(
        deduplicate=not args.no_dedup,
        remove_brackets=not args.keep_brackets,
        remove_fillers=args.strip_fillers,
        restitch=args.restitch,
        max_gap=args.max_gap,
        max_duration=args.max_duration,
        max_chars=args.max_chars,
    )
    cleaned = clean_transcript(transcript, opts)
    return _run_export(args, cleaned)


def _cmd_convert(args: argparse.Namespace) -> int:
    vid = _resolve_video_id(args.video_id)
    transcript = load_transcript_file(
        args.file,
        fmt=args.input_format,
        video_id=vid,
        title=args.title,
    )
    chapters = _load_chapters_arg(args.chapters, transcript)
    if chapters is not None:
        transcript.chapters = chapters

    if args.clean or args.strip_fillers or args.restitch:
        opts = CleanOptions(
            deduplicate=args.clean,
            remove_brackets=args.clean,
            remove_fillers=args.strip_fillers,
            restitch=args.restitch,
            max_gap=args.max_gap,
            max_duration=args.max_duration,
            max_chars=args.max_chars,
        )
        transcript = clean_transcript(transcript, opts)

    return _run_export(args, transcript)


def _cmd_search(args: argparse.Namespace, http_client: HttpClient | None) -> int:
    source_path = Path(args.source)
    if source_path.is_file():
        vid = _resolve_video_id(args.video_id)
        transcript = load_transcript_file(source_path, video_id=vid)
    else:
        langs = [item.strip() for item in args.lang.split(",") if item.strip()]
        transcript = fetch_transcript(
            args.source,
            languages=langs or ["en"],
            http_client=http_client,
        )

    if not args.no_clean or args.restitch:
        opts = CleanOptions(
            deduplicate=not args.no_clean,
            remove_brackets=not args.no_clean,
            restitch=args.restitch,
        )
        transcript = clean_transcript(transcript, opts)

    matches = search_transcript(
        transcript,
        args.query,
        regex=args.regex,
        case_sensitive=args.case_sensitive,
        context_segments=args.context,
    )

    if args.json:
        payload = {
            "source": transcript.source,
            "video_id": transcript.video_id,
            "query": args.query,
            "match_count": len(matches),
            "matches": [m.to_dict() for m in matches],
        }
        sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        return 0 if matches else 1

    if not matches:
        sys.stdout.write(f"No matches found for {args.query!r}.\n")
        return 1

    for match in matches:
        location = f"[{match.timestamp}]"
        if match.url:
            location = f"[{match.timestamp}] ({match.url})"
        sys.stdout.write(f"{location} {match.text}\n")
    return 0


def main(
    argv: list[str] | None = None,
    *,
    http_client: HttpClient | None = None,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "fetch":
            return _cmd_fetch(args, http_client=http_client)
        if args.command == "tracks":
            return _cmd_tracks(args, http_client=http_client)
        if args.command == "clean":
            return _cmd_clean(args)
        if args.command == "convert":
            return _cmd_convert(args)
        if args.command == "search":
            return _cmd_search(args, http_client=http_client)
        parser.error(f"Unknown command: {args.command}")
        return 2
    except (FileNotFoundError, IsADirectoryError) as exc:
        sys.stderr.write(f"Error: file not found: {exc}\n")
        return 2
    except (ValueError, re.error) as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 2
    except TranscriptError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
