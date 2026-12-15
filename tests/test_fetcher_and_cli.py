"""Tests for YouTube fetcher (mocked HTTP), exporters, and CLI subcommands."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from yt_transcript.cli import main
from yt_transcript.exporters import (
    export_json,
    export_markdown,
    export_srt,
    export_text,
    export_vtt,
)
from yt_transcript.fetcher import (
    HttpResponse,
    NoCaptionsError,
    VideoUnavailableError,
    extract_video_id,
    fetch_transcript,
    list_caption_tracks,
)
from yt_transcript.models import Chapter, Segment, Transcript
from yt_transcript.parsers import parse_srt, parse_vtt


class FakeHttpClient:
    """Deterministic mock HTTP client for watch-page, InnerTube, and timedtext tests."""

    def __init__(
        self,
        get_routes: dict[str, HttpResponse] | None = None,
        post_routes: dict[str, HttpResponse] | None = None,
    ) -> None:
        self.get_routes = get_routes or {}
        self.post_routes = post_routes or {}
        self.calls: list[tuple[str, str]] = []

    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        self.calls.append(("GET", url))
        for needle, resp in self.get_routes.items():
            if needle in url:
                return resp
        return HttpResponse(status=404, body="", url=url)

    def post_json(
        self,
        url: str,
        payload: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        self.calls.append(("POST", url))
        for needle, resp in self.post_routes.items():
            if needle in url:
                return resp
        return HttpResponse(status=404, body="", url=url)


def _sample_watch_html() -> str:
    player = {
        "playabilityStatus": {"status": "OK"},
        "videoDetails": {
            "videoId": "dQw4w9WgXcQ",
            "title": "Zero Dependency Python CLI",
            "author": "Aman Dev",
            "lengthSeconds": "180",
            "shortDescription": "00:00 Intro\n01:00 Demo\n",
        },
        "captions": {
            "playerCaptionsTracklistRenderer": {
                "captionTracks": [
                    {
                        "baseUrl": "https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en&kind=asr",
                        "name": {"simpleText": "English (auto-generated)"},
                        "vssId": "a.en",
                        "languageCode": "en",
                        "kind": "asr",
                        "isTranslatable": True,
                    },
                    {
                        "baseUrl": "https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en",
                        "name": {"simpleText": "English"},
                        "vssId": ".en",
                        "languageCode": "en",
                        "isTranslatable": True,
                    },
                ]
            }
        },
    }
    return (
        "<html><script>var ytInitialPlayerResponse = "
        + json.dumps(player)
        + ';</script><script>{"INNERTUBE_API_KEY":"FAKE_KEY_123"}</script></html>'
    )


def _sample_json3() -> str:
    return json.dumps(
        {
            "events": [
                {
                    "tStartMs": 0,
                    "dDurationMs": 2000,
                    "segs": [{"utf8": "[Music] Welcome everyone."}],
                },
                {
                    "tStartMs": 62000,
                    "dDurationMs": 3000,
                    "segs": [{"utf8": "Now let us run the parser demo."}],
                },
            ]
        }
    )


def test_extract_video_id_variants() -> None:
    assert extract_video_id("dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_video_id("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=42s") == "dQw4w9WgXcQ"
    assert extract_video_id("https://youtu.be/dQw4w9WgXcQ?t=10") == "dQw4w9WgXcQ"
    assert extract_video_id("https://www.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_video_id("https://www.youtube.com/embed/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert extract_video_id("https://m.youtube.com/live/dQw4w9WgXcQ") == "dQw4w9WgXcQ"

    with pytest.raises(ValueError):
        extract_video_id("https://example.com/not-youtube")


def test_fetch_transcript_prefers_manual_track_and_parses_chapters() -> None:
    client = FakeHttpClient(
        get_routes={
            "youtube.com/watch": HttpResponse(status=200, body=_sample_watch_html()),
            "api/timedtext": HttpResponse(status=200, body=_sample_json3()),
        }
    )
    transcript = fetch_transcript("https://youtu.be/dQw4w9WgXcQ", http_client=client)
    assert transcript.video_id == "dQw4w9WgXcQ"
    assert transcript.title == "Zero Dependency Python CLI"
    assert transcript.is_generated is False
    assert [c.title for c in transcript.chapters] == ["Intro", "Demo"]
    assert len(transcript.segments) == 2

    # Ensure manual track (no kind=asr) was chosen
    caption_calls = [url for _, url in client.calls if "api/timedtext" in url]
    assert len(caption_calls) == 1
    assert "kind=asr" not in caption_calls[0]
    assert "fmt=json3" in caption_calls[0]


def test_fetch_falls_back_to_innertube_when_watch_page_lacks_captions() -> None:
    watch_no_captions = (
        "<html><script>var ytInitialPlayerResponse = "
        '{"playabilityStatus":{"status":"OK"},'
        '"videoDetails":{"videoId":"dQw4w9WgXcQ","title":"IT Fallback"}};'
        '</script><script>{"INNERTUBE_API_KEY":"KEY999"}</script></html>'
    )
    innertube_body = json.dumps(
        {
            "playabilityStatus": {"status": "OK"},
            "videoDetails": {"videoId": "dQw4w9WgXcQ", "title": "IT Fallback", "author": "Channel"},
            "captions": {
                "playerCaptionsTracklistRenderer": {
                    "captionTracks": [
                        {
                            "baseUrl": "https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en",
                            "name": {"simpleText": "English"},
                            "languageCode": "en",
                        }
                    ]
                }
            },
        }
    )
    client = FakeHttpClient(
        get_routes={
            "youtube.com/watch": HttpResponse(status=200, body=watch_no_captions),
            "api/timedtext": HttpResponse(status=200, body=_sample_json3()),
        },
        post_routes={
            "youtubei/v1/player": HttpResponse(status=200, body=innertube_body),
        },
    )
    transcript = fetch_transcript("dQw4w9WgXcQ", http_client=client)
    assert transcript.title == "IT Fallback"
    assert any(method == "POST" and "youtubei/v1/player" in url for method, url in client.calls)


def test_fetch_error_cases() -> None:
    unavailable_html = (
        "<html><script>var ytInitialPlayerResponse = "
        '{"playabilityStatus":{"status":"ERROR","reason":"Video unavailable"}};</script></html>'
    )
    client = FakeHttpClient(
        get_routes={"youtube.com/watch": HttpResponse(status=200, body=unavailable_html)}
    )
    with pytest.raises(VideoUnavailableError):
        fetch_transcript("dQw4w9WgXcQ", http_client=client)

    client_tracks = FakeHttpClient(
        get_routes={"youtube.com/watch": HttpResponse(status=200, body=_sample_watch_html())}
    )
    _, tracks = list_caption_tracks("dQw4w9WgXcQ", http_client=client_tracks)
    assert len(tracks) == 2
    with pytest.raises(NoCaptionsError):
        fetch_transcript("dQw4w9WgXcQ", languages=["ja"], http_client=client_tracks)


def test_exporters_markdown_text_srt_vtt_json() -> None:
    transcript = Transcript(
        video_id="dQw4w9WgXcQ",
        title="Parser Demo",
        author="Aman Dev",
        language="en",
        is_generated=False,
        chapters=[
            Chapter(title="Intro", start=0.0, end=60.0),
            Chapter(title="Demo", start=60.0, end=120.0),
        ],
        segments=[
            Segment(2.5, 3.0, "Hello everyone."),
            Segment(65.0, 4.25, "Running the demo."),
        ],
    )

    md = export_markdown(transcript)
    assert "# Parser Demo" in md
    assert "## Intro ([00:00](https://youtu.be/dQw4w9WgXcQ?t=0))" in md
    assert "[`01:05`](https://youtu.be/dQw4w9WgXcQ?t=65) Running the demo." in md

    txt = export_text(transcript, include_timestamps=True)
    assert "== Demo (01:00) ==" in txt
    assert "[01:05] Running the demo." in txt

    srt = export_srt(transcript)
    assert "00:00:02,500 --> 00:00:05,500" in srt
    assert len(parse_srt(srt)) == 2

    vtt = export_vtt(transcript)
    assert vtt.startswith("WEBVTT\n\n")
    assert "00:01:05.000 --> 00:01:09.250" in vtt
    assert len(parse_vtt(vtt)) == 2

    raw_json = export_json(transcript)
    parsed = json.loads(raw_json)
    assert parsed["segment_count"] == 2
    assert len(parsed["chapters"]) == 2
    assert parsed["segments"][1]["url"] == "https://youtu.be/dQw4w9WgXcQ?t=65"


def test_cli_clean_convert_and_search_offline(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    vtt_file = tmp_path / "sample.vtt"
    vtt_file.write_text(
        "WEBVTT\n\n"
        "00:00:00.000 --> 00:00:02.000\n"
        "[Music] Um, hello world\n\n"
        "00:00:01.900 --> 00:00:04.000\n"
        "hello world this is\n\n"
        "00:00:03.900 --> 00:00:06.000\n"
        "this is a test.\n",
        encoding="utf-8",
    )

    out_md = tmp_path / "out.md"
    rc = main(
        [
            "clean",
            str(vtt_file),
            "--video-id",
            "dQw4w9WgXcQ",
            "--strip-fillers",
            "--restitch",
            "-f",
            "md",
            "-o",
            str(out_md),
        ]
    )
    assert rc == 0
    md_text = out_md.read_text(encoding="utf-8")
    assert "[Music]" not in md_text
    assert "hello world this is a test." in md_text
    assert "https://youtu.be/dQw4w9WgXcQ?t=0" in md_text

    # Search hit -> exit 0 with JSON output
    rc_hit = main(["search", str(vtt_file), "test", "--video-id", "dQw4w9WgXcQ", "--json"])
    assert rc_hit == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["match_count"] == 1
    assert payload["matches"][0]["url"] == "https://youtu.be/dQw4w9WgXcQ?t=3"

    # Search miss -> exit 1
    rc_miss = main(["search", str(vtt_file), "nonexistent-phrase"])
    assert rc_miss == 1
    capsys.readouterr()

    # Convert to SRT -> exit 0
    rc_conv = main(["convert", str(vtt_file), "-f", "srt", "--clean"])
    assert rc_conv == 0
    assert "-->" in capsys.readouterr().out


def test_cli_fetch_tracks_and_error_exit_codes(capsys: pytest.CaptureFixture[str]) -> None:
    client = FakeHttpClient(
        get_routes={
            "youtube.com/watch": HttpResponse(status=200, body=_sample_watch_html()),
            "api/timedtext": HttpResponse(status=200, body=_sample_json3()),
        }
    )

    assert main(["tracks", "dQw4w9WgXcQ", "--json"], http_client=client) == 0
    tracks_json = json.loads(capsys.readouterr().out)
    assert tracks_json["track_count"] == 2

    assert main(["fetch", "dQw4w9WgXcQ", "-f", "json"], http_client=client) == 0
    fetched = json.loads(capsys.readouterr().out)
    assert fetched["title"] == "Zero Dependency Python CLI"
    assert fetched["segments"][0]["text"] == "Welcome everyone."

    # Invalid file path -> exit 2
    assert main(["clean", "does_not_exist_12345.srt"]) == 2
    assert "Error:" in capsys.readouterr().err


def test_fetch_falls_back_to_xml_when_json3_fails() -> None:
    xml_body = '<transcript><text start="1.0" dur="2.5">Fallback XML line</text></transcript>'

    class XmlFallbackClient(FakeHttpClient):
        def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
            self.calls.append(("GET", url))
            if "youtube.com/watch" in url:
                return HttpResponse(status=200, body=_sample_watch_html(), url=url)
            if "fmt=json3" in url:
                return HttpResponse(status=404, body="", url=url)
            return HttpResponse(status=200, body=xml_body, url=url)

    client = XmlFallbackClient()
    transcript = fetch_transcript("dQw4w9WgXcQ", http_client=client)
    assert len(transcript.segments) == 1
    assert transcript.segments[0].text == "Fallback XML line"
