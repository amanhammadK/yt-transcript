"""Parsers for SRT, WebVTT, YouTube JSON3, and XML timedtext caption formats."""

from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

from .models import Segment, Transcript, parse_timestamp

_SRT_TIMING_RE = re.compile(
    r"^\s*(?P<start>\d{1,2}:\d{2}:\d{2}[.,]\d{1,3})\s*-->\s*"
    r"(?P<end>\d{1,2}:\d{2}:\d{2}[.,]\d{1,3})"
)

_VTT_TIMING_RE = re.compile(
    r"^\s*(?P<start>(?:\d+:)?\d{2}:\d{2}[.,]\d{1,3})\s*-->\s*"
    r"(?P<end>(?:\d+:)?\d{2}:\d{2}[.,]\d{1,3})"
)

# Inline VTT timestamp tags (<00:00:01.200>) and styling/voice tags (<c.color>, <i>, <v Speaker>)
_INLINE_TAG_RE = re.compile(r"</?(?:[a-zA-Z][^>]*|\d{2}:\d{2}(?::\d{2})?[.,]\d{3})>")
_WHITESPACE_RE = re.compile(r"[ \t]+")


def _clean_cue_text(raw: str) -> str:
    """Normalize inline markup, entities, and whitespace inside a caption cue."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    text = _INLINE_TAG_RE.sub("", text)
    text = html.unescape(text)
    lines = [_WHITESPACE_RE.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def detect_format(content: str, filename: str | None = None) -> str:
    """Detect caption format: ``vtt``, ``srt``, ``json3``, ``json``, or ``xml``."""
    if filename:
        ext = Path(filename).suffix.lower()
        if ext == ".vtt":
            return "vtt"
        if ext == ".srt":
            return "srt"
        if ext == ".json3":
            return "json3"
        if ext in {".xml", ".srv3", ".ttml"}:
            return "xml"
        if ext == ".json":
            stripped = content.lstrip("\ufeff \t\r\n")
            try:
                payload = json.loads(stripped)
            except json.JSONDecodeError:
                return "json3"
            if isinstance(payload, dict) and "events" in payload:
                return "json3"
            if isinstance(payload, dict) and "segments" in payload:
                return "json"
            return "json3"

    stripped = content.lstrip("\ufeff \t\r\n")
    if stripped.upper().startswith("WEBVTT"):
        return "vtt"
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            payload = json.loads(stripped)
            if isinstance(payload, dict) and "segments" in payload and "events" not in payload:
                return "json"
        except json.JSONDecodeError:
            pass
        return "json3"
    if stripped.startswith("<"):
        return "xml"
    if "-->" in stripped:
        for line in stripped.splitlines():
            if "-->" in line:
                if "," in line and _SRT_TIMING_RE.match(line):
                    return "srt"
                return "vtt"
    raise ValueError("Unable to detect caption format from input content")


def parse_srt(content: str) -> list[Segment]:
    """Parse SubRip (``.srt``) caption content into timed segments."""
    text = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", text.strip())
    segments: list[Segment] = []

    for block in blocks:
        lines = [line for line in block.split("\n") if line.strip() != ""]
        if not lines:
            continue
        timing_idx = -1
        for idx, line in enumerate(lines):
            if "-->" in line:
                timing_idx = idx
                break
        if timing_idx == -1:
            continue

        match = _SRT_TIMING_RE.match(lines[timing_idx])
        if not match:
            continue

        start = parse_timestamp(match.group("start"))
        end = parse_timestamp(match.group("end"))
        body = _clean_cue_text("\n".join(lines[timing_idx + 1 :]))
        if not body:
            continue
        segments.append(Segment(start=start, duration=max(0.0, end - start), text=body))

    return segments


def parse_vtt(content: str) -> list[Segment]:
    """Parse WebVTT (``.vtt``) caption content into timed segments."""
    text = content.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n{2,}", text.strip())
    segments: list[Segment] = []

    for block in blocks:
        lines = [line for line in block.split("\n") if line.strip() != ""]
        if not lines:
            continue
        header = lines[0].strip().upper()
        if (
            header.startswith("WEBVTT")
            or header.startswith("NOTE")
            or header.startswith("STYLE")
            or header.startswith("REGION")
        ):
            continue

        timing_idx = -1
        for idx, line in enumerate(lines):
            if "-->" in line:
                timing_idx = idx
                break
        if timing_idx == -1:
            continue

        match = _VTT_TIMING_RE.match(lines[timing_idx])
        if not match:
            continue

        start = parse_timestamp(match.group("start"))
        end = parse_timestamp(match.group("end"))
        body = _clean_cue_text("\n".join(lines[timing_idx + 1 :]))
        if not body:
            continue
        segments.append(Segment(start=start, duration=max(0.0, end - start), text=body))

    return segments


def parse_json3(content: str) -> list[Segment]:
    """Parse YouTube ``json3`` timedtext payloads into timed segments."""
    try:
        data = json.loads(content.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON3 payload: {exc}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise ValueError("JSON3 payload must be an object containing an 'events' list")

    segments: list[Segment] = []
    events = data["events"]
    for idx, event in enumerate(events):
        if not isinstance(event, dict):
            continue
        segs = event.get("segs")
        if not isinstance(segs, list):
            continue
        t_start_ms = event.get("tStartMs")
        if t_start_ms is None:
            continue

        parts: list[str] = []
        for piece in segs:
            if isinstance(piece, dict) and isinstance(piece.get("utf8"), str):
                parts.append(piece["utf8"])
        raw_text = "".join(parts)
        cleaned = _clean_cue_text(raw_text)
        if not cleaned:
            continue

        start = max(0.0, float(t_start_ms) / 1000.0)
        d_ms = event.get("dDurationMs")
        if d_ms is not None:
            duration = max(0.0, float(d_ms) / 1000.0)
        else:
            # Infer duration until next event start if omitted
            duration = 0.0
            for nxt in events[idx + 1 :]:
                if isinstance(nxt, dict) and nxt.get("tStartMs") is not None:
                    duration = max(0.0, (float(nxt["tStartMs"]) - float(t_start_ms)) / 1000.0)
                    break

        segments.append(Segment(start=start, duration=duration, text=cleaned))

    return segments


def parse_timedtext_xml(content: str) -> list[Segment]:
    """Parse YouTube XML timedtext (both legacy ``<text>`` and ``srv3`` ``<p>`` formats)."""
    try:
        root = ET.fromstring(content.lstrip("\ufeff").strip())
    except ET.ParseError as exc:
        raise ValueError(f"Invalid timedtext XML payload: {exc}") from exc

    segments: list[Segment] = []

    # Legacy <transcript><text start="1.2" dur="2.3">hello</text></transcript>
    text_nodes = root.findall(".//text")
    if text_nodes:
        for node in text_nodes:
            start_attr = node.attrib.get("start")
            if start_attr is None:
                continue
            start = float(start_attr)
            dur = float(node.attrib.get("dur", "0") or 0.0)
            raw = "".join(node.itertext())
            cleaned = _clean_cue_text(raw)
            if cleaned:
                segments.append(Segment(start=start, duration=max(0.0, dur), text=cleaned))
        return segments

    # srv3 <timedtext><body><p t="1200" d="2300"><s>hello</s></p></body></timedtext>
    p_nodes = root.findall(".//p")
    for node in p_nodes:
        t_attr = node.attrib.get("t")
        if t_attr is None:
            continue
        start = float(t_attr) / 1000.0
        dur = float(node.attrib.get("d", "0") or 0.0) / 1000.0
        raw = "".join(node.itertext())
        cleaned = _clean_cue_text(raw)
        if cleaned:
            segments.append(Segment(start=start, duration=max(0.0, dur), text=cleaned))

    return segments


def parse_export_json(content: str) -> Transcript:
    """Parse a JSON transcript previously exported by yt-transcript."""
    try:
        data = json.loads(content.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON transcript: {exc}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("segments"), list):
        raise ValueError("Transcript JSON must be an object containing a 'segments' list")

    segments: list[Segment] = []
    for item in data["segments"]:
        if not isinstance(item, dict):
            continue
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        start = float(item.get("start", 0.0))
        if "duration" in item:
            duration = float(item["duration"])
        elif "end" in item:
            duration = max(0.0, float(item["end"]) - start)
        else:
            duration = 0.0
        segments.append(Segment(start=start, duration=duration, text=text))

    return Transcript(
        segments=segments,
        video_id=data.get("video_id"),
        title=str(data.get("title", "")),
        author=str(data.get("author", "")),
        language=str(data.get("language", "")),
        is_generated=data.get("is_generated"),
        source=str(data.get("source", "")),
    )


def parse_captions(
    content: str,
    *,
    fmt: str | None = None,
    filename: str | None = None,
) -> list[Segment]:
    """Parse captions in SRT, WebVTT, JSON3, XML timedtext, or exported JSON format."""
    detected = (fmt or detect_format(content, filename=filename)).lower()
    if detected == "srt":
        return parse_srt(content)
    if detected == "vtt":
        return parse_vtt(content)
    if detected == "json3":
        return parse_json3(content)
    if detected == "xml":
        return parse_timedtext_xml(content)
    if detected == "json":
        return parse_export_json(content).segments
    raise ValueError(f"Unsupported caption format: {detected!r}")


def load_transcript_file(
    path: str | Path,
    *,
    fmt: str | None = None,
    video_id: str | None = None,
    title: str | None = None,
) -> Transcript:
    """Load a local subtitle/caption file into a :class:`Transcript`."""
    file_path = Path(path)
    content = file_path.read_text(encoding="utf-8-sig")
    detected = (fmt or detect_format(content, filename=file_path.name)).lower()

    if detected == "json":
        transcript = parse_export_json(content)
        if video_id:
            transcript.video_id = video_id
        if title:
            transcript.title = title
        if not transcript.source:
            transcript.source = str(file_path)
        return transcript

    segments = parse_captions(content, fmt=detected, filename=file_path.name)
    return Transcript(
        segments=segments,
        video_id=video_id,
        title=title or file_path.stem,
        source=str(file_path),
    )
