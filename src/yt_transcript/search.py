"""Keyword and regex search across transcript segments with timestamp jump URLs."""

from __future__ import annotations

import re

from .models import SearchMatch, Transcript, format_timestamp, jump_url


def search_transcript(
    transcript: Transcript,
    query: str,
    *,
    regex: bool = False,
    case_sensitive: bool = False,
    context_segments: int = 1,
) -> list[SearchMatch]:
    """Search ``transcript`` for ``query`` and return matches with jump URLs."""
    if not query:
        raise ValueError("Search query must not be empty")
    if context_segments < 0:
        raise ValueError("context_segments must be >= 0")

    flags = 0 if case_sensitive else re.IGNORECASE
    pattern = re.compile(query if regex else re.escape(query), flags)

    matches: list[SearchMatch] = []
    segments = transcript.segments
    total = len(segments)

    for idx, seg in enumerate(segments):
        hit = pattern.search(seg.text)
        if not hit:
            continue

        lo = max(0, idx - context_segments)
        hi = min(total, idx + context_segments + 1)
        context_text = " ".join(s.text.strip() for s in segments[lo:hi] if s.text.strip())

        matches.append(
            SearchMatch(
                segment_index=idx,
                start=seg.start,
                end=seg.end,
                timestamp=format_timestamp(seg.start),
                text=seg.text,
                matched=hit.group(0),
                context=context_text,
                url=jump_url(transcript.video_id, seg.start),
            )
        )

    return matches
