"""Exporters for Markdown, plain text, SRT, WebVTT, and JSON formats."""

from __future__ import annotations

import json

from .chapters import group_by_chapters
from .models import Chapter, Transcript, format_timestamp, jump_url


def export_markdown(
    transcript: Transcript,
    *,
    include_timestamps: bool = True,
    include_metadata: bool = True,
    chapters: list[Chapter] | None = None,
    interval_seconds: float | None = None,
) -> str:
    """Export a transcript as clean Markdown with optional chapter headings and jump links."""
    lines: list[str] = []

    if include_metadata:
        heading = transcript.title or transcript.video_id or "Transcript"
        lines.append(f"# {heading}")
        lines.append("")
        meta_rows: list[str] = []
        if transcript.author:
            meta_rows.append(f"- **Author:** {transcript.author}")
        if transcript.video_id:
            meta_rows.append(f"- **Video:** https://youtu.be/{transcript.video_id}")
        elif transcript.source:
            meta_rows.append(f"- **Source:** {transcript.source}")
        if transcript.language:
            kind = " (auto-generated)" if transcript.is_generated else ""
            meta_rows.append(f"- **Language:** {transcript.language}{kind}")
        if transcript.segments:
            meta_rows.append(f"- **Duration:** {format_timestamp(transcript.duration)}")
            meta_rows.append(f"- **Segments:** {len(transcript.segments)}")
        if meta_rows:
            lines.extend(meta_rows)
            lines.append("")

    has_explicit_grouping = bool(chapters or transcript.chapters or interval_seconds)
    groups = group_by_chapters(
        transcript,
        chapters=chapters,
        interval_seconds=interval_seconds,
    )

    for group in groups:
        if has_explicit_grouping:
            ch = group.chapter
            ts_label = format_timestamp(ch.start)
            ch_url = jump_url(transcript.video_id, ch.start)
            if ch_url:
                lines.append(f"## {ch.title} ([{ts_label}]({ch_url}))")
            else:
                lines.append(f"## {ch.title} ({ts_label})")
            lines.append("")

        for seg in group.segments:
            text = seg.text.strip()
            if not text:
                continue
            if include_timestamps:
                ts = format_timestamp(seg.start)
                url = jump_url(transcript.video_id, seg.start)
                prefix = f"[`{ts}`]({url})" if url else f"`{ts}`"
                lines.append(f"- {prefix} {text}")
            else:
                lines.append(text)
                lines.append("")

        if include_timestamps and group.segments:
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def export_text(
    transcript: Transcript,
    *,
    include_timestamps: bool = False,
    chapters: list[Chapter] | None = None,
    interval_seconds: float | None = None,
) -> str:
    """Export a transcript as clean plain text."""
    has_grouping = bool(chapters or transcript.chapters or interval_seconds)
    groups = group_by_chapters(
        transcript,
        chapters=chapters,
        interval_seconds=interval_seconds,
    )

    lines: list[str] = []
    for group in groups:
        if has_grouping:
            lines.append(f"== {group.chapter.title} ({format_timestamp(group.chapter.start)}) ==")
        for seg in group.segments:
            text = seg.text.strip()
            if not text:
                continue
            if include_timestamps:
                lines.append(f"[{format_timestamp(seg.start)}] {text}")
            else:
                lines.append(text)
        if has_grouping and group.segments:
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def export_srt(transcript: Transcript) -> str:
    """Export a transcript in valid SubRip (``.srt``) format."""
    blocks: list[str] = []
    for idx, seg in enumerate(transcript.segments, start=1):
        start_ts = format_timestamp(seg.start, include_ms=True, ms_sep=",", always_hours=True)
        end_ts = format_timestamp(seg.end, include_ms=True, ms_sep=",", always_hours=True)
        blocks.append(f"{idx}\n{start_ts} --> {end_ts}\n{seg.text.strip()}")
    if not blocks:
        return ""
    return "\n\n".join(blocks) + "\n"


def export_vtt(transcript: Transcript) -> str:
    """Export a transcript in valid WebVTT (``.vtt``) format."""
    blocks: list[str] = ["WEBVTT"]
    for seg in transcript.segments:
        start_ts = format_timestamp(seg.start, include_ms=True, ms_sep=".", always_hours=True)
        end_ts = format_timestamp(seg.end, include_ms=True, ms_sep=".", always_hours=True)
        blocks.append(f"{start_ts} --> {end_ts}\n{seg.text.strip()}")
    return "\n\n".join(blocks) + "\n"


def export_json(
    transcript: Transcript,
    *,
    chapters: list[Chapter] | None = None,
    interval_seconds: float | None = None,
    indent: int = 2,
) -> str:
    """Export a transcript as structured JSON including chapter groups and jump URLs."""
    effective_chapters = list(chapters if chapters is not None else transcript.chapters)
    groups = group_by_chapters(
        transcript,
        chapters=effective_chapters if effective_chapters else None,
        interval_seconds=interval_seconds,
    )

    payload: dict[str, object] = {
        "video_id": transcript.video_id,
        "title": transcript.title,
        "author": transcript.author,
        "language": transcript.language,
        "is_generated": transcript.is_generated,
        "source": transcript.source,
        "duration": round(transcript.duration, 3),
        "segment_count": len(transcript.segments),
        "chapters": [
            {
                **group.chapter.to_dict(transcript.video_id),
                "segment_count": len(group.segments),
            }
            for group in groups
        ]
        if (effective_chapters or interval_seconds)
        else [],
        "segments": [seg.to_dict(transcript.video_id) for seg in transcript.segments],
    }
    return json.dumps(payload, indent=indent, ensure_ascii=False) + "\n"


def export_transcript(
    transcript: Transcript,
    fmt: str,
    *,
    include_timestamps: bool = True,
    include_metadata: bool = True,
    chapters: list[Chapter] | None = None,
    interval_seconds: float | None = None,
) -> str:
    """Dispatch transcript export to ``md``, ``txt``, ``srt``, ``vtt``, or ``json``."""
    normalized = fmt.lower().strip()
    if normalized in {"md", "markdown"}:
        return export_markdown(
            transcript,
            include_timestamps=include_timestamps,
            include_metadata=include_metadata,
            chapters=chapters,
            interval_seconds=interval_seconds,
        )
    if normalized in {"txt", "text"}:
        return export_text(
            transcript,
            include_timestamps=include_timestamps,
            chapters=chapters,
            interval_seconds=interval_seconds,
        )
    if normalized == "srt":
        return export_srt(transcript)
    if normalized in {"vtt", "webvtt"}:
        return export_vtt(transcript)
    if normalized == "json":
        return export_json(
            transcript,
            chapters=chapters,
            interval_seconds=interval_seconds,
        )
    raise ValueError(f"Unsupported export format: {fmt!r}")
