"""Tests for deduplication, tag/filler cleanup, sentence re-stitching, chapters, and search."""

from __future__ import annotations

from pathlib import Path

import pytest

from yt_transcript.chapters import (
    build_interval_chapters,
    extract_chapters_from_description,
    group_by_chapters,
    parse_chapters_file,
)
from yt_transcript.cleaner import (
    CleanOptions,
    clean_transcript,
    deduplicate_segments,
    restitch_sentences,
    strip_bracket_tags,
    strip_fillers,
)
from yt_transcript.models import Chapter, Segment, Transcript
from yt_transcript.search import search_transcript


def test_deduplicate_rolling_two_line_vtt_cues() -> None:
    segments = [
        Segment(0.0, 2.0, "Hello everyone\nwelcome to the"),
        Segment(1.9, 2.0, "welcome to the\nPython packaging talk"),
        Segment(3.8, 2.0, "Python packaging talk\ntoday we build a CLI"),
    ]
    deduped = deduplicate_segments(segments)
    assert [s.text for s in deduped] == [
        "Hello everyone welcome to the",
        "Python packaging talk",
        "today we build a CLI",
    ]
    # Overlapping timestamps are clamped so cues remain monotonic
    assert deduped[0].end <= deduped[1].start
    assert deduped[1].end <= deduped[2].start


def test_deduplicate_progressive_and_word_overlap_cues() -> None:
    segments = [
        Segment(0.0, 0.08, "Welcome to"),
        Segment(0.08, 2.0, "Welcome to the architecture review"),
        Segment(2.0, 2.0, "architecture review for our parser"),
        Segment(2.05, 0.5, "for our parser"),
    ]
    deduped = deduplicate_segments(segments)
    assert [s.text for s in deduped] == [
        "Welcome to the architecture review",
        "for our parser",
    ]
    assert deduped[0].start == pytest.approx(0.0)


def test_strip_bracket_tags_and_fillers() -> None:
    raw = "[Music] >> So, um, today we are, uh, testing (applause) ♪ the parser hmm."
    no_brackets = strip_bracket_tags(raw)
    assert "[Music]" not in no_brackets
    assert "(applause)" not in no_brackets
    assert "♪" not in no_brackets
    assert ">>" not in no_brackets

    no_fillers = strip_fillers(no_brackets)
    assert no_fillers == "So, today we are, testing the parser."
    # Real words containing "um" or "uh" are untouched
    assert strip_fillers("Summary of museum column") == "Summary of museum column"


def test_restitch_sentences_respects_punctuation_gaps_and_chapters() -> None:
    segments = [
        Segment(0.0, 1.5, "Dr. Smith built"),
        Segment(1.6, 1.5, "a fast parser."),
        Segment(3.2, 1.5, "Next we test"),
        Segment(7.0, 1.5, "after a long pause"),
        Segment(10.0, 1.5, "Chapter two begins here."),
    ]
    chapters = [
        Chapter(title="Intro", start=0.0, end=10.0),
        Chapter(title="Chapter Two", start=10.0, end=20.0),
    ]
    stitched = restitch_sentences(segments, max_gap=1.5, chapters=chapters)
    assert [s.text for s in stitched] == [
        "Dr. Smith built a fast parser.",
        "Next we test",
        "after a long pause",
        "Chapter two begins here.",
    ]
    assert stitched[0].start == pytest.approx(0.0)
    assert stitched[0].end == pytest.approx(3.1)


def test_clean_transcript_end_to_end() -> None:
    transcript = Transcript(
        video_id="dQw4w9WgXcQ",
        segments=[
            Segment(0.0, 1.5, "[Music]"),
            Segment(1.5, 2.0, "Um, hello everyone"),
            Segment(3.4, 2.0, "hello everyone this is"),
            Segment(5.3, 1.5, "this is a clean sentence."),
        ],
    )
    cleaned = clean_transcript(
        transcript,
        CleanOptions(deduplicate=True, remove_brackets=True, remove_fillers=True, restitch=True),
    )
    assert len(cleaned.segments) == 1
    assert cleaned.segments[0].text == "hello everyone this is a clean sentence."


def test_extract_and_group_chapters(tmp_path: Path) -> None:
    description = """
    Check out the repo below!
    00:00 Intro
    01:30 - Architecture
    05:00 Benchmarks
    """
    chapters = extract_chapters_from_description(description, total_duration=400.0)
    assert [c.title for c in chapters] == ["Intro", "Architecture", "Benchmarks"]
    assert chapters[0].start == 0.0
    assert chapters[0].end == 90.0
    assert chapters[2].start == 300.0
    assert chapters[2].end == 400.0

    transcript = Transcript(
        video_id="abc123DEF45",
        chapters=chapters,
        segments=[
            Segment(5.0, 3.0, "Welcome."),
            Segment(95.0, 4.0, "Here is the design."),
            Segment(310.0, 5.0, "Throughput results."),
        ],
    )
    groups = group_by_chapters(transcript)
    assert len(groups) == 3
    assert [len(g.segments) for g in groups] == [1, 1, 1]
    assert groups[1].segments[0].text == "Here is the design."

    # Interval chapters fallback
    interval = build_interval_chapters([Segment(0.0, 150.0, "Long segment")], 60.0)
    assert len(interval) == 3

    # Chapters file (JSON)
    chap_file = tmp_path / "chapters.json"
    chap_file.write_text('[{"title": "Start", "start": "00:00"}, {"title": "End", "start": 60}]')
    loaded = parse_chapters_file(chap_file, total_duration=120.0)
    assert len(loaded) == 2
    assert loaded[1].end == 120.0


def test_search_transcript_substring_regex_and_jump_urls() -> None:
    transcript = Transcript(
        video_id="dQw4w9WgXcQ",
        segments=[
            Segment(10.0, 3.0, "Welcome to Python packaging."),
            Segment(42.7, 4.0, "Zero dependencies keep installs fast."),
            Segment(80.0, 3.0, "Export transcripts to Markdown or SRT."),
        ],
    )
    hits = search_transcript(transcript, "zero dependencies", context_segments=1)
    assert len(hits) == 1
    assert hits[0].timestamp == "00:42"
    assert hits[0].url == "https://youtu.be/dQw4w9WgXcQ?t=42"
    assert "Welcome to Python packaging." in hits[0].context

    regex_hits = search_transcript(transcript, r"Markdown|SRT", regex=True, case_sensitive=True)
    assert len(regex_hits) == 1
    assert regex_hits[0].matched == "Markdown"
    assert regex_hits[0].url == "https://youtu.be/dQw4w9WgXcQ?t=80"

    with pytest.raises(ValueError):
        search_transcript(transcript, "")
