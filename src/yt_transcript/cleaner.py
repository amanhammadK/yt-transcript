"""Transcript cleaning: overlap deduplication, tag/filler removal, and sentence re-stitching."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .models import Chapter, Segment, Transcript

# Non-speech bracketed / parenthetical / music annotations
_BRACKET_TAG_RE = re.compile(r"\[[^\]\n]{1,60}\]")
_PAREN_SOUND_RE = re.compile(
    r"\(\s*(?:music|applause|laughter|laughing|cheering|cheering and applause|"
    r"inaudible|crosstalk|silence|sighs?|groans?|coughs?|clears throat|"
    r"background noise|sound effects?|bleep|snickers?|chuckles?)\s*\)",
    re.IGNORECASE,
)
_MUSIC_NOTE_RE = re.compile(r"[♪♫]+")
_SPEAKER_CHEVRON_RE = re.compile(r"(?:^|\s)>>+\s*")

# Standalone hesitation fillers (conservative to avoid mangling real words)
_FILLER_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s,;(]))"
    r"(?:uh+m*|um+h*|uh-huh|erm+|hmm+|hm+)"
    r"(?:(?:\s*,\s*)|(?=$)|(?=[\s.;:!?)]))",
    re.IGNORECASE,
)

_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?])")
_DUP_PUNCT_RE = re.compile(r"([,;:])\s*\1+")
_LEADING_PUNCT_RE = re.compile(r"^[\s,;:]+")
_TOKEN_NORM_RE = re.compile(r"[^\w']+", re.UNICODE)

_ABBREVIATIONS = frozenset(
    {
        "mr.",
        "mrs.",
        "ms.",
        "dr.",
        "prof.",
        "sr.",
        "jr.",
        "st.",
        "vs.",
        "etc.",
        "e.g.",
        "i.e.",
        "fig.",
        "no.",
        "u.s.",
        "u.k.",
    }
)


@dataclass(slots=True)
class CleanOptions:
    """Configuration flags for the transcript cleaning pipeline."""

    deduplicate: bool = True
    clamp_overlaps: bool = True
    remove_brackets: bool = True
    remove_fillers: bool = False
    remove_speaker_chevrons: bool = True
    restitch: bool = False
    max_gap: float = 1.5
    max_duration: float = 30.0
    max_chars: int = 400


def _norm_token(token: str) -> str:
    return _TOKEN_NORM_RE.sub("", token).lower()


def _norm_text(text: str) -> str:
    tokens = [_norm_token(tok) for tok in text.split()]
    return " ".join(tok for tok in tokens if tok)


def _normalize_spacing(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _MULTI_SPACE_RE.sub(" ", text)
    text = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", text)
    text = _DUP_PUNCT_RE.sub(r"\1", text)
    text = _LEADING_PUNCT_RE.sub("", text)
    return text.strip()


def strip_bracket_tags(text: str, *, remove_speaker_chevrons: bool = True) -> str:
    """Remove bracketed annotations like ``[Music]``, ``[Applause]``, and music notes."""
    cleaned = _BRACKET_TAG_RE.sub(" ", text)
    cleaned = _PAREN_SOUND_RE.sub(" ", cleaned)
    cleaned = _MUSIC_NOTE_RE.sub(" ", cleaned)
    if remove_speaker_chevrons:
        cleaned = _SPEAKER_CHEVRON_RE.sub(" ", cleaned)
    lines = [_normalize_spacing(line) for line in cleaned.split("\n")]
    return "\n".join(line for line in lines if line)


def strip_fillers(text: str) -> str:
    """Remove standalone hesitation fillers (``um``, ``uh``, ``erm``, ``hmm``)."""
    cleaned = _FILLER_RE.sub(" ", text)
    lines = [_normalize_spacing(line) for line in cleaned.split("\n")]
    return "\n".join(line for line in lines if line)


def _find_suffix_prefix_overlap(
    prev_tokens: list[str],
    curr_tokens: list[str],
    *,
    allow_single_token: bool,
) -> int:
    """Return length ``k`` of the longest suffix of ``prev_tokens`` matching prefix of ``curr``."""
    prev_norm = [_norm_token(t) for t in prev_tokens]
    curr_norm = [_norm_token(t) for t in curr_tokens]
    max_k = min(len(prev_norm), len(curr_norm))
    min_k = 1 if allow_single_token else 2

    for k in range(max_k, min_k - 1, -1):
        suffix = prev_norm[-k:]
        prefix = curr_norm[:k]
        if any(not tok for tok in suffix):
            continue
        if suffix == prefix:
            if k == 1 and len(suffix[0]) < 3 and len(prev_norm) > 1:
                continue
            return k
    return 0


def deduplicate_segments(
    segments: list[Segment],
    *,
    clamp_overlaps: bool = True,
    overlap_tolerance: float = 0.25,
) -> list[Segment]:
    """Deduplicate rolling/overlapping YouTube auto-generated caption segments.

    Handles three common YouTube auto-caption artifacts:
    1. Rolling two-line WebVTT cues where line 1 of cue N+1 repeats line 2 of cue N.
    2. Progressive cues where cue N+1 starts with the entire text of cue N.
    3. Word-level suffix-to-prefix overlap across adjacent cues.
    """
    result: list[Segment] = []
    prev_lines_norm: list[str] = []

    for seg in segments:
        raw_lines = [line.strip() for line in seg.text.splitlines() if line.strip()]
        if not raw_lines:
            continue

        # 1. Line-level rolling overlap removal
        kept_lines = list(raw_lines)
        if prev_lines_norm and kept_lines:
            while kept_lines and _norm_text(kept_lines[0]) in prev_lines_norm:
                kept_lines.pop(0)

        prev_lines_norm = [_norm_text(line) for line in raw_lines if _norm_text(line)]

        if not kept_lines:
            # All lines already emitted; extend previous segment end slightly if overlapping
            if result and seg.start <= result[-1].end + overlap_tolerance:
                new_end = max(result[-1].end, seg.end)
                result[-1].duration = max(0.0, new_end - result[-1].start)
            continue

        flat_text = _normalize_spacing(" ".join(kept_lines))
        if not flat_text:
            continue

        if not result:
            result.append(Segment(start=seg.start, duration=seg.duration, text=flat_text))
            continue

        prev = result[-1]
        prev_norm_full = _norm_text(prev.text)
        curr_norm_full = _norm_text(flat_text)

        # 2. Exact duplicate or suffix repeat of previous segment
        if curr_norm_full == prev_norm_full or (
            curr_norm_full
            and prev_norm_full.endswith(curr_norm_full)
            and seg.start <= prev.end + overlap_tolerance
        ):
            new_end = max(prev.end, seg.end)
            prev.duration = max(0.0, new_end - prev.start)
            continue

        prev_tokens = prev.text.split()
        curr_tokens = flat_text.split()
        is_overlapping = seg.start <= prev.end + overlap_tolerance

        # 3. Progressive expansion where previous text is a strict prefix of current text
        if prev_norm_full and curr_norm_full.startswith(prev_norm_full + " ") and is_overlapping:
            overlap_len = len(prev_tokens)
            remaining = curr_tokens[overlap_len:]
            if prev.duration < 0.15:
                # Tiny flash cue: absorb into current cue keeping earlier start
                prev.text = flat_text
                prev.duration = max(0.0, max(prev.end, seg.end) - prev.start)
                continue
            if remaining:
                flat_text = _normalize_spacing(" ".join(remaining))
                curr_tokens = flat_text.split()

        # 4. Suffix-prefix token overlap between previous and current segment
        k = _find_suffix_prefix_overlap(
            prev_tokens,
            curr_tokens,
            allow_single_token=is_overlapping,
        )
        if k > 0:
            remaining = curr_tokens[k:]
            if not remaining:
                new_end = max(prev.end, seg.end)
                prev.duration = max(0.0, new_end - prev.start)
                continue
            flat_text = _normalize_spacing(" ".join(remaining))

        result.append(Segment(start=seg.start, duration=seg.duration, text=flat_text))

    if clamp_overlaps and len(result) > 1:
        for idx in range(len(result) - 1):
            curr = result[idx]
            nxt = result[idx + 1]
            if curr.end > nxt.start:
                curr.duration = max(0.0, nxt.start - curr.start)

    return result


def _ends_sentence(text: str) -> bool:
    stripped = text.rstrip(" \"'”’)]")
    if not stripped:
        return False
    if stripped[-1] not in ".!?":
        return False
    last_word = stripped.split()[-1].lower().lstrip("\"'“‘([")
    return last_word not in _ABBREVIATIONS


def _crosses_chapter(prev_start: float, next_start: float, chapter_starts: list[float]) -> bool:
    return any(prev_start < boundary <= next_start for boundary in chapter_starts)


def restitch_sentences(
    segments: list[Segment],
    *,
    max_gap: float = 1.5,
    max_duration: float = 30.0,
    max_chars: int = 400,
    chapters: list[Chapter] | None = None,
) -> list[Segment]:
    """Merge fragmented caption segments into complete sentence-aligned units."""
    if not segments:
        return []

    chapter_starts = sorted({ch.start for ch in (chapters or [])})
    stitched: list[Segment] = []

    buf_start = segments[0].start
    buf_end = segments[0].end
    buf_parts = [segments[0].text.strip()]

    def flush() -> None:
        text = _normalize_spacing(" ".join(p for p in buf_parts if p))
        if text:
            stitched.append(
                Segment(
                    start=buf_start,
                    duration=max(0.0, buf_end - buf_start),
                    text=text,
                )
            )

    for seg in segments[1:]:
        piece = seg.text.strip()
        if not piece:
            continue

        current_text = " ".join(buf_parts)
        gap = seg.start - buf_end
        projected_duration = max(buf_end, seg.end) - buf_start
        projected_chars = len(current_text) + 1 + len(piece)

        should_split = (
            _ends_sentence(current_text)
            or gap > max_gap
            or projected_duration > max_duration
            or projected_chars > max_chars
            or _crosses_chapter(buf_start, seg.start, chapter_starts)
        )

        if should_split:
            flush()
            buf_start = seg.start
            buf_end = seg.end
            buf_parts = [piece]
        else:
            buf_parts.append(piece)
            buf_end = max(buf_end, seg.end)

    flush()
    return stitched


def clean_transcript(
    transcript: Transcript,
    options: CleanOptions | None = None,
) -> Transcript:
    """Apply the configured cleaning pipeline and return a new :class:`Transcript`."""
    opts = options or CleanOptions()
    segments = [
        Segment(start=s.start, duration=s.duration, text=s.text) for s in transcript.segments
    ]

    if opts.deduplicate:
        segments = deduplicate_segments(segments, clamp_overlaps=opts.clamp_overlaps)

    cleaned_segments: list[Segment] = []
    for seg in segments:
        text = seg.text
        if opts.remove_brackets:
            text = strip_bracket_tags(text, remove_speaker_chevrons=opts.remove_speaker_chevrons)
        if opts.remove_fillers:
            text = strip_fillers(text)
        text = _normalize_spacing(" ".join(text.splitlines()))
        if text:
            cleaned_segments.append(Segment(start=seg.start, duration=seg.duration, text=text))

    if opts.restitch:
        cleaned_segments = restitch_sentences(
            cleaned_segments,
            max_gap=opts.max_gap,
            max_duration=opts.max_duration,
            max_chars=opts.max_chars,
            chapters=transcript.chapters,
        )

    return replace(transcript, segments=cleaned_segments)
