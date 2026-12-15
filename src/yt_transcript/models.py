"""Core data models and timestamp utilities for yt_transcript."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

_TS_RE = re.compile(
    r"^\s*(?:(?P<h>\d+):)?(?P<m>\d{1,2}):(?P<s>\d{1,2})(?:[.,](?P<ms>\d{1,6}))?\s*$"
)


def parse_timestamp(value: str) -> float:
    """Parse an SRT, WebVTT, or human timestamp into seconds.

    Supported formats:
    - ``MM:SS`` (e.g. ``01:23``)
    - ``HH:MM:SS`` (e.g. ``1:02:03``)
    - ``MM:SS.mmm`` / ``HH:MM:SS.mmm`` / ``HH:MM:SS,mmm``
    """
    match = _TS_RE.match(value)
    if not match:
        raise ValueError(f"Invalid timestamp: {value!r}")

    hours = int(match.group("h")) if match.group("h") is not None else 0
    minutes = int(match.group("m"))
    seconds = int(match.group("s"))
    frac_raw = match.group("ms")
    frac = int(frac_raw.ljust(6, "0")[:6]) / 1_000_000.0 if frac_raw else 0.0

    if minutes >= 60 and match.group("h") is not None:
        raise ValueError(f"Invalid minutes in timestamp: {value!r}")
    if seconds >= 60:
        raise ValueError(f"Invalid seconds in timestamp: {value!r}")

    return hours * 3600.0 + minutes * 60.0 + seconds + frac


def format_timestamp(
    seconds: float,
    *,
    include_ms: bool = False,
    ms_sep: str = ".",
    always_hours: bool = False,
) -> str:
    """Format a non-negative timestamp in seconds as ``MM:SS`` or ``HH:MM:SS``."""
    clamped = max(0.0, float(seconds))
    total_ms = int(round(clamped * 1000))
    ms = total_ms % 1000
    total_sec = total_ms // 1000
    sec = total_sec % 60
    total_min = total_sec // 60
    minutes = total_min % 60
    hours = total_min // 60

    if always_hours or hours > 0:
        base = f"{hours:02d}:{minutes:02d}:{sec:02d}"
    else:
        base = f"{minutes:02d}:{sec:02d}"

    if include_ms:
        return f"{base}{ms_sep}{ms:03d}"
    return base


def jump_url(video_id: str | None, start_seconds: float) -> str | None:
    """Return a canonical YouTube jump URL (``https://youtu.be/<id>?t=<sec>``)."""
    if not video_id:
        return None
    sec = max(0, int(math.floor(start_seconds)))
    return f"https://youtu.be/{video_id}?t={sec}"


@dataclass(slots=True)
class Segment:
    """A single timed caption segment."""

    start: float
    duration: float
    text: str

    def __post_init__(self) -> None:
        self.start = max(0.0, float(self.start))
        self.duration = max(0.0, float(self.duration))

    @property
    def end(self) -> float:
        return self.start + self.duration

    def to_dict(self, video_id: str | None = None) -> dict[str, object]:
        data: dict[str, object] = {
            "start": round(self.start, 3),
            "duration": round(self.duration, 3),
            "end": round(self.end, 3),
            "text": self.text,
        }
        url = jump_url(video_id, self.start)
        if url is not None:
            data["url"] = url
        return data


@dataclass(slots=True)
class Chapter:
    """A video chapter boundary."""

    title: str
    start: float
    end: float | None = None

    def __post_init__(self) -> None:
        self.start = max(0.0, float(self.start))
        if self.end is not None:
            self.end = max(self.start, float(self.end))

    def to_dict(self, video_id: str | None = None) -> dict[str, object]:
        data: dict[str, object] = {
            "title": self.title,
            "start": round(self.start, 3),
            "end": round(self.end, 3) if self.end is not None else None,
        }
        url = jump_url(video_id, self.start)
        if url is not None:
            data["url"] = url
        return data


@dataclass(slots=True)
class ChapterGroup:
    """A chapter paired with the transcript segments falling inside it."""

    chapter: Chapter
    segments: list[Segment] = field(default_factory=list)


@dataclass(slots=True)
class CaptionTrack:
    """Metadata for an available YouTube caption track."""

    language_code: str
    name: str
    base_url: str
    is_generated: bool = False
    is_translatable: bool = False
    vss_id: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "language_code": self.language_code,
            "name": self.name,
            "is_generated": self.is_generated,
            "is_translatable": self.is_translatable,
            "vss_id": self.vss_id,
            "base_url": self.base_url,
        }


@dataclass(slots=True)
class VideoMetadata:
    """Metadata extracted from a YouTube watch page or InnerTube response."""

    video_id: str
    title: str = ""
    author: str = ""
    length_seconds: float | None = None
    description: str = ""
    chapters: list[Chapter] = field(default_factory=list)
    caption_tracks: list[CaptionTrack] = field(default_factory=list)


@dataclass(slots=True)
class Transcript:
    """A complete transcript with optional video metadata and chapter markers."""

    segments: list[Segment] = field(default_factory=list)
    video_id: str | None = None
    title: str = ""
    author: str = ""
    language: str = ""
    is_generated: bool | None = None
    source: str = ""
    chapters: list[Chapter] = field(default_factory=list)

    @property
    def duration(self) -> float:
        if not self.segments:
            return 0.0
        return max(seg.end for seg in self.segments)

    def plain_text(self) -> str:
        return " ".join(seg.text.strip() for seg in self.segments if seg.text.strip())


@dataclass(slots=True)
class SearchMatch:
    """A keyword or regex match inside a transcript."""

    segment_index: int
    start: float
    end: float
    timestamp: str
    text: str
    matched: str
    context: str
    url: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "segment_index": self.segment_index,
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "timestamp": self.timestamp,
            "text": self.text,
            "matched": self.matched,
            "context": self.context,
            "url": self.url,
        }
