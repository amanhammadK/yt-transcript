"""Chapter extraction, loading, interval bucketing, and segment grouping."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .models import Chapter, ChapterGroup, Segment, Transcript, format_timestamp, parse_timestamp

# Matches lines like:
#   00:00 Intro
#   01:23 - Setup & Install
#   1:02:03: Deep Dive
#   (02:15) Benchmarks
#   Intro - 00:00
_LEADING_CHAPTER_RE = re.compile(
    r"^\s*[\(\[]?(?P<ts>(?:\d{1,2}:)?\d{1,2}:\d{2})[\)\]]?\s*[-:|–—]?\s*(?P<title>.+?)\s*$"
)
_TRAILING_CHAPTER_RE = re.compile(
    r"^\s*(?P<title>.+?)\s*[-:|–—]\s*[\(\[]?(?P<ts>(?:\d{1,2}:)?\d{1,2}:\d{2})[\)\]]?\s*$"
)


def extract_chapters_from_description(
    description: str,
    *,
    total_duration: float | None = None,
) -> list[Chapter]:
    """Parse chapter timestamps from a YouTube video description or timestamp list."""
    found: list[tuple[float, str]] = []
    seen_starts: set[float] = set()

    for raw_line in description.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        match = _LEADING_CHAPTER_RE.match(line) or _TRAILING_CHAPTER_RE.match(line)
        if not match:
            continue

        ts_str = match.group("ts")
        title = match.group("title").strip(" -:|")
        if not title:
            continue

        try:
            start = parse_timestamp(ts_str)
        except ValueError:
            continue

        if start in seen_starts:
            continue
        seen_starts.add(start)
        found.append((start, title))

    if not found:
        return []

    found.sort(key=lambda item: item[0])
    chapters: list[Chapter] = []
    for idx, (start, title) in enumerate(found):
        if idx + 1 < len(found):
            end: float | None = found[idx + 1][0]
        else:
            end = (
                total_duration if (total_duration is not None and total_duration >= start) else None
            )
        chapters.append(Chapter(title=title, start=start, end=end))

    return chapters


def parse_chapters_file(
    path: str | Path,
    *,
    total_duration: float | None = None,
) -> list[Chapter]:
    """Load chapter boundaries from a JSON or plain-text timestamp file."""
    file_path = Path(path)
    content = file_path.read_text(encoding="utf-8-sig").strip()
    if not content:
        return []

    if file_path.suffix.lower() == ".json" or content.startswith("[") or content.startswith("{"):
        data = json.loads(content)
        items = data.get("chapters", []) if isinstance(data, dict) else data
        if not isinstance(items, list):
            raise ValueError("Chapters JSON must be a list or an object with a 'chapters' list")

        parsed: list[Chapter] = []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            title = str(entry.get("title", "")).strip()
            raw_start = entry.get("start")
            if not title or raw_start is None:
                continue
            start = parse_timestamp(raw_start) if isinstance(raw_start, str) else float(raw_start)
            raw_end = entry.get("end")
            end = (
                parse_timestamp(raw_end)
                if isinstance(raw_end, str)
                else (float(raw_end) if raw_end is not None else None)
            )
            parsed.append(Chapter(title=title, start=start, end=end))

        parsed.sort(key=lambda ch: ch.start)
        for idx, ch in enumerate(parsed):
            if ch.end is None and idx + 1 < len(parsed):
                ch.end = parsed[idx + 1].start
            elif ch.end is None and total_duration is not None and total_duration >= ch.start:
                ch.end = total_duration
        return parsed

    return extract_chapters_from_description(content, total_duration=total_duration)


def build_interval_chapters(
    segments: list[Segment],
    interval_seconds: float,
    *,
    prefix: str = "Part",
) -> list[Chapter]:
    """Create evenly spaced timestamp chapters covering ``segments``."""
    if interval_seconds <= 0:
        raise ValueError("interval_seconds must be positive")
    if not segments:
        return []

    total_end = max(seg.end for seg in segments)
    chapters: list[Chapter] = []
    start = 0.0
    index = 1
    while start < total_end or (index == 1 and total_end == 0.0):
        end = min(total_end, start + interval_seconds) if total_end > 0 else interval_seconds
        label = f"{prefix} {index} ({format_timestamp(start)} - {format_timestamp(end)})"
        chapters.append(Chapter(title=label, start=start, end=end))
        start += interval_seconds
        index += 1
        if total_end == 0.0:
            break

    return chapters


def group_by_chapters(
    transcript: Transcript,
    *,
    chapters: list[Chapter] | None = None,
    interval_seconds: float | None = None,
) -> list[ChapterGroup]:
    """Group transcript segments into ordered :class:`ChapterGroup` buckets."""
    effective_chapters = list(chapters if chapters is not None else transcript.chapters)
    if not effective_chapters and interval_seconds is not None:
        effective_chapters = build_interval_chapters(transcript.segments, interval_seconds)

    if not effective_chapters:
        if not transcript.segments:
            return []
        return [
            ChapterGroup(
                chapter=Chapter(
                    title=transcript.title or "Transcript",
                    start=transcript.segments[0].start,
                    end=transcript.duration,
                ),
                segments=list(transcript.segments),
            )
        ]

    ordered = sorted(effective_chapters, key=lambda ch: ch.start)
    # Fill missing end times using next chapter start or transcript duration
    resolved: list[Chapter] = []
    total_dur = transcript.duration
    for idx, ch in enumerate(ordered):
        if ch.end is not None:
            end: float | None = ch.end
        elif idx + 1 < len(ordered):
            end = ordered[idx + 1].start
        elif total_dur >= ch.start:
            end = total_dur
        else:
            end = None
        resolved.append(Chapter(title=ch.title, start=ch.start, end=end))

    groups: list[ChapterGroup] = [ChapterGroup(chapter=ch) for ch in resolved]
    intro_segments: list[Segment] = []

    for seg in transcript.segments:
        if seg.start < resolved[0].start:
            intro_segments.append(seg)
            continue
        placed = False
        for idx, ch in enumerate(resolved):
            next_start = resolved[idx + 1].start if idx + 1 < len(resolved) else float("inf")
            if ch.start <= seg.start < next_start:
                groups[idx].segments.append(seg)
                placed = True
                break
        if not placed:
            groups[-1].segments.append(seg)

    if intro_segments:
        intro_group = ChapterGroup(
            chapter=Chapter(title="Intro", start=intro_segments[0].start, end=resolved[0].start),
            segments=intro_segments,
        )
        groups.insert(0, intro_group)

    return groups
