"""Tests for caption parsers and timestamp utilities."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from yt_transcript.models import format_timestamp, jump_url, parse_timestamp
from yt_transcript.parsers import (
    detect_format,
    load_transcript_file,
    parse_captions,
    parse_json3,
    parse_srt,
    parse_timedtext_xml,
    parse_vtt,
)


def test_parse_and_format_timestamps() -> None:
    assert parse_timestamp("00:00") == 0.0
    assert parse_timestamp("01:23") == 83.0
    assert parse_timestamp("1:02:03.450") == pytest.approx(3723.45)
    assert parse_timestamp("00:00:12,500") == pytest.approx(12.5)

    assert format_timestamp(83.0) == "01:23"
    assert format_timestamp(3723.45, include_ms=True) == "01:02:03.450"
    assert format_timestamp(12.5, include_ms=True, ms_sep=",", always_hours=True) == "00:00:12,500"
    assert jump_url("dQw4w9WgXcQ", 65.9) == "https://youtu.be/dQw4w9WgXcQ?t=65"
    assert jump_url(None, 10.0) is None


def test_parse_timestamp_invalid_values() -> None:
    with pytest.raises(ValueError):
        parse_timestamp("not-a-time")
    with pytest.raises(ValueError):
        parse_timestamp("00:65")
    with pytest.raises(ValueError):
        parse_timestamp("01:60:00")


def test_parse_srt_with_bom_html_and_multiline() -> None:
    srt = (
        "\ufeff1\r\n"
        "00:00:01,000 --> 00:00:03,500\r\n"
        "<i>Hello &amp; welcome</i>\r\n"
        "to the talk.\r\n\r\n"
        "2\r\n"
        "00:00:04,000 --> 00:00:06,250\r\n"
        "Second cue here.\r\n"
    )
    assert detect_format(srt) == "srt"
    segs = parse_srt(srt)
    assert len(segs) == 2
    assert segs[0].start == pytest.approx(1.0)
    assert segs[0].duration == pytest.approx(2.5)
    assert segs[0].text == "Hello & welcome\nto the talk."
    assert segs[1].text == "Second cue here."


def test_parse_vtt_with_notes_styles_and_inline_timestamps() -> None:
    vtt = """WEBVTT
Kind: captions
Language: en

STYLE
::cue { color: white; }

NOTE This is a comment block

cue-1
00:00.500 --> 00:02.000 align:start position:0%
Hello<00:00:01.000><c> world</c>

00:00:02.000 --> 00:00:04.500
<v Speaker>Second line &quot;quoted&quot;
"""
    assert detect_format(vtt) == "vtt"
    segs = parse_vtt(vtt)
    assert len(segs) == 2
    assert segs[0].start == pytest.approx(0.5)
    assert segs[0].duration == pytest.approx(1.5)
    assert segs[0].text == "Hello world"
    assert segs[1].text == 'Second line "quoted"'


def test_parse_json3_and_inferred_duration() -> None:
    payload = {
        "events": [
            {"tStartMs": 0, "dDurationMs": 1500, "segs": [{"utf8": "First "}, {"utf8": "segment"}]},
            {"tStartMs": 1500, "segs": [{"utf8": "\n"}]},
            {"tStartMs": 2000, "segs": [{"utf8": "Second segment"}]},
            {"tStartMs": 5000, "dDurationMs": 1000, "segs": [{"utf8": "Third segment"}]},
        ]
    }
    raw = json.dumps(payload)
    assert detect_format(raw) == "json3"
    segs = parse_json3(raw)
    assert len(segs) == 3
    assert segs[0].text == "First segment"
    assert segs[0].duration == pytest.approx(1.5)
    assert segs[1].start == pytest.approx(2.0)
    assert segs[1].duration == pytest.approx(3.0)
    assert segs[2].start == pytest.approx(5.0)


def test_parse_timedtext_xml_legacy_and_srv3() -> None:
    legacy = """<?xml version="1.0" encoding="utf-8"?>
<transcript>
  <text start="0.5" dur="2.0">Hello &amp;#39;world&amp;#39; &amp;amp; hi</text>
  <text start="3.0" dur="1.5">Next line</text>
</transcript>
"""
    segs = parse_timedtext_xml(legacy)
    assert len(segs) == 2
    assert segs[0].start == pytest.approx(0.5)
    assert segs[0].text == "Hello 'world' & hi"

    srv3 = """<timedtext format="3"><body>
  <p t="1200" d="2300"><s>Part one </s><s>part two</s></p>
</body></timedtext>"""
    segs_srv3 = parse_timedtext_xml(srv3)
    assert len(segs_srv3) == 1
    assert segs_srv3[0].start == pytest.approx(1.2)
    assert segs_srv3[0].duration == pytest.approx(2.3)
    assert segs_srv3[0].text == "Part one part two"


def test_malformed_inputs_raise_value_error() -> None:
    with pytest.raises(ValueError):
        parse_json3("{invalid json")
    with pytest.raises(ValueError):
        parse_json3('{"not_events": []}')
    with pytest.raises(ValueError):
        parse_timedtext_xml("<transcript><unclosed></transcript>")
    with pytest.raises(ValueError):
        detect_format("just plain text without timestamps")
    with pytest.raises(ValueError):
        parse_captions("hello", fmt="unknown")


def test_load_transcript_file_roundtrip_json(tmp_path: Path) -> None:
    doc = {
        "video_id": "abc123DEF45",
        "title": "Sample Video",
        "segments": [{"start": 1.0, "duration": 2.0, "text": "Hello world."}],
    }
    p = tmp_path / "sample.json"
    p.write_text(json.dumps(doc), encoding="utf-8")

    loaded = load_transcript_file(p)
    assert loaded.video_id == "abc123DEF45"
    assert loaded.title == "Sample Video"
    assert len(loaded.segments) == 1
    assert loaded.segments[0].text == "Hello world."
