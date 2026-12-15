"""YouTube watch-page & InnerTube caption fetcher with a mockable HTTP layer."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

from .chapters import extract_chapters_from_description
from .models import CaptionTrack, Chapter, Transcript, VideoMetadata
from .parsers import parse_captions

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_INNERTUBE_KEY_RE = re.compile(r'"INNERTUBE_API_KEY"\s*:\s*"([^"]+)"')
_DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class TranscriptError(Exception):
    """Base error for yt_transcript operations."""


class HttpFetchError(TranscriptError):
    """Raised when an HTTP request fails."""


class VideoUnavailableError(TranscriptError):
    """Raised when YouTube reports a video as unavailable or unplayable."""


class NoCaptionsError(TranscriptError):
    """Raised when no matching caption track is available."""


@dataclass(slots=True)
class HttpResponse:
    """Minimal HTTP response returned by an :class:`HttpClient`."""

    status: int
    body: str
    url: str = ""
    headers: dict[str, str] | None = None


class HttpClient(Protocol):
    """Protocol for injectable/mockable HTTP transport."""

    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse: ...

    def post_json(
        self,
        url: str,
        payload: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> HttpResponse: ...


class UrllibHttpClient:
    """Zero-dependency HTTP client backed by :mod:`urllib.request`."""

    def __init__(self, timeout: float = 20.0, user_agent: str = _DEFAULT_USER_AGENT) -> None:
        self.timeout = timeout
        self.user_agent = user_agent

    def _default_headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        merged = {
            "User-Agent": self.user_agent,
            "Accept-Language": "en-US,en;q=0.9",
        }
        if extra:
            merged.update(extra)
        return merged

    def get(self, url: str, headers: dict[str, str] | None = None) -> HttpResponse:
        req = Request(url, headers=self._default_headers(headers), method="GET")
        try:
            with urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return HttpResponse(
                    status=resp.status,
                    body=raw,
                    url=resp.geturl(),
                    headers=dict(resp.headers.items()),
                )
        except HTTPError as exc:
            raise HttpFetchError(f"HTTP {exc.code} fetching {url}: {exc.reason}") from exc
        except URLError as exc:
            raise HttpFetchError(f"Network error fetching {url}: {exc.reason}") from exc

    def post_json(
        self,
        url: str,
        payload: dict[str, object],
        headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        encoded = json.dumps(payload).encode("utf-8")
        hdrs = self._default_headers({"Content-Type": "application/json", **(headers or {})})
        req = Request(url, data=encoded, headers=hdrs, method="POST")
        try:
            with urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return HttpResponse(
                    status=resp.status,
                    body=raw,
                    url=resp.geturl(),
                    headers=dict(resp.headers.items()),
                )
        except HTTPError as exc:
            raise HttpFetchError(f"HTTP {exc.code} posting to {url}: {exc.reason}") from exc
        except URLError as exc:
            raise HttpFetchError(f"Network error posting to {url}: {exc.reason}") from exc


def extract_video_id(url_or_id: str) -> str:
    """Extract an 11-character YouTube video ID from a URL or bare ID string."""
    candidate = url_or_id.strip()
    if _VIDEO_ID_RE.match(candidate):
        return candidate

    parsed = urlparse(candidate)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]

    if host == "youtu.be":
        vid = parsed.path.strip("/").split("/")[0]
        if _VIDEO_ID_RE.match(vid):
            return vid

    if host in {"youtube.com", "youtube-nocookie.com", "music.youtube.com"}:
        qs = parse_qs(parsed.query)
        if "v" in qs and qs["v"] and _VIDEO_ID_RE.match(qs["v"][0]):
            return qs["v"][0]
        parts = [p for p in parsed.path.split("/") if p]
        if (
            len(parts) >= 2
            and parts[0] in {"shorts", "embed", "live", "v"}
            and _VIDEO_ID_RE.match(parts[1])
        ):
            return parts[1]

    raise ValueError(f"Could not extract a valid YouTube video ID from: {url_or_id!r}")


def _extract_assigned_json(html_text: str, marker: str) -> dict[str, object] | None:
    """Extract a balanced JSON object assigned after ``marker`` in watch-page HTML."""
    pattern = re.compile(rf"{re.escape(marker)}\s*=\s*\{{")
    match = pattern.search(html_text)
    if not match:
        return None
    start = match.end() - 1
    decoder = json.JSONDecoder()
    try:
        obj, _ = decoder.raw_decode(html_text, start)
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


def _text_from_runs(obj: object) -> str:
    """Extract display text from YouTube ``simpleText`` or ``runs`` nodes."""
    if isinstance(obj, str):
        return obj
    if not isinstance(obj, dict):
        return ""
    if isinstance(obj.get("simpleText"), str):
        return obj["simpleText"]
    runs = obj.get("runs")
    if isinstance(runs, list):
        return "".join(r.get("text", "") for r in runs if isinstance(r, dict))
    return ""


def _parse_tracks_from_player(player_response: dict[str, object]) -> list[CaptionTrack]:
    """Parse ``CaptionTrack`` list from a ``ytInitialPlayerResponse`` dict."""
    captions = player_response.get("captions")
    if not isinstance(captions, dict):
        return []
    renderer = captions.get("playerCaptionsTracklistRenderer")
    if not isinstance(renderer, dict):
        return []
    raw_tracks = renderer.get("captionTracks")
    if not isinstance(raw_tracks, list):
        return []

    tracks: list[CaptionTrack] = []
    for item in raw_tracks:
        if not isinstance(item, dict):
            continue
        base_url = item.get("baseUrl")
        lang = item.get("languageCode")
        if not isinstance(base_url, str) or not isinstance(lang, str):
            continue
        name = _text_from_runs(item.get("name")) or lang
        is_generated = item.get("kind") == "asr"
        is_translatable = bool(item.get("isTranslatable", False))
        vss_id = str(item.get("vssId", ""))
        tracks.append(
            CaptionTrack(
                language_code=lang,
                name=name,
                base_url=base_url,
                is_generated=is_generated,
                is_translatable=is_translatable,
                vss_id=vss_id,
            )
        )
    return tracks


def _extract_chapters_from_initial_data(initial_data: dict[str, object]) -> list[Chapter]:
    """Walk ``ytInitialData`` for ``chapterRenderer`` or ``macroMarkersListItemRenderer``."""
    chapters: list[Chapter] = []
    seen_starts: set[float] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if "chapterRenderer" in node and isinstance(node["chapterRenderer"], dict):
                cr = node["chapterRenderer"]
                title = _text_from_runs(cr.get("title")).strip()
                ms = cr.get("timeRangeStartMillis")
                if title and ms is not None:
                    start = float(ms) / 1000.0
                    if start not in seen_starts:
                        seen_starts.add(start)
                        chapters.append(Chapter(title=title, start=start))
            for val in node.values():
                walk(val)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(initial_data)
    chapters.sort(key=lambda ch: ch.start)
    return chapters


def _with_query_param(url: str, key: str, value: str) -> str:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query, keep_blank_values=True)
    qs[key] = [value]
    new_query = urlencode(qs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


def fetch_video_metadata(
    url_or_id: str,
    *,
    http_client: HttpClient | None = None,
) -> VideoMetadata:
    """Fetch video details, chapter markers, and caption tracks from YouTube."""
    video_id = extract_video_id(url_or_id)
    client = http_client or UrllibHttpClient()
    watch_url = f"https://www.youtube.com/watch?v={video_id}&hl=en"
    resp = client.get(watch_url)
    if resp.status >= 400:
        raise HttpFetchError(f"Failed to load watch page (status {resp.status})")

    html_text = resp.body
    player_response = _extract_assigned_json(html_text, "ytInitialPlayerResponse")

    # Fallback to InnerTube /youtubei/v1/player if player response is missing or has no captions
    tracks = _parse_tracks_from_player(player_response) if player_response else []
    api_key_match = _INNERTUBE_KEY_RE.search(html_text)
    if (player_response is None or not tracks) and api_key_match:
        api_key = api_key_match.group(1)
        innertube_url = f"https://www.youtube.com/youtubei/v1/player?key={api_key}"
        payload: dict[str, object] = {
            "videoId": video_id,
            "context": {
                "client": {
                    "clientName": "ANDROID",
                    "clientVersion": "20.10.38",
                    "hl": "en",
                }
            },
        }
        try:
            it_resp = client.post_json(innertube_url, payload)
            if it_resp.status < 400:
                it_data = json.loads(it_resp.body)
                if isinstance(it_data, dict):
                    it_tracks = _parse_tracks_from_player(it_data)
                    if it_tracks or player_response is None:
                        player_response = it_data
                        tracks = it_tracks
        except (HttpFetchError, json.JSONDecodeError):
            pass

    if player_response is None:
        raise VideoUnavailableError(f"Could not extract player metadata for video {video_id!r}")

    playability = player_response.get("playabilityStatus")
    if isinstance(playability, dict):
        status = playability.get("status")
        if status in {"ERROR", "UNPLAYABLE", "LOGIN_REQUIRED"}:
            reason = str(playability.get("reason", status))
            raise VideoUnavailableError(f"Video {video_id} unavailable: {reason}")

    details = player_response.get("videoDetails")
    title = ""
    author = ""
    description = ""
    length_seconds: float | None = None
    if isinstance(details, dict):
        title = str(details.get("title", ""))
        author = str(details.get("author", ""))
        description = str(details.get("shortDescription", ""))
        raw_len = details.get("lengthSeconds")
        if raw_len is not None and str(raw_len).isdigit():
            length_seconds = float(raw_len)

    chapters: list[Chapter] = []
    initial_data = _extract_assigned_json(html_text, "ytInitialData")
    if initial_data:
        chapters = _extract_chapters_from_initial_data(initial_data)
    if not chapters and description:
        chapters = extract_chapters_from_description(description, total_duration=length_seconds)

    return VideoMetadata(
        video_id=video_id,
        title=title,
        author=author,
        length_seconds=length_seconds,
        description=description,
        chapters=chapters,
        caption_tracks=tracks,
    )


def select_caption_track(
    tracks: list[CaptionTrack],
    *,
    languages: tuple[str, ...] | list[str] = ("en",),
    prefer_manual: bool = True,
    allow_generated: bool = True,
) -> CaptionTrack:
    """Select the best matching caption track given language preferences."""
    if not tracks:
        raise NoCaptionsError("No caption tracks are available for this video")

    eligible = tracks if allow_generated else [t for t in tracks if not t.is_generated]
    if not eligible:
        raise NoCaptionsError("No manual (non-auto-generated) caption tracks available")

    def sort_key(track: CaptionTrack) -> int:
        if prefer_manual:
            return 0 if not track.is_generated else 1
        return 0 if track.is_generated else 1

    ordered = sorted(eligible, key=sort_key)

    for raw_lang in languages:
        want = raw_lang.lower().strip()
        # Exact match first
        for track in ordered:
            if track.language_code.lower() == want:
                return track
        # Base language prefix match (e.g. "en" matches "en-US", "en-GB")
        for track in ordered:
            base = track.language_code.lower().split("-")[0]
            if base == want.split("-")[0]:
                return track

    available = ", ".join(f"{t.language_code}{' (auto)' if t.is_generated else ''}" for t in tracks)
    raise NoCaptionsError(
        f"No caption track found for languages {list(languages)!r}. Available: {available}"
    )


def list_caption_tracks(
    url_or_id: str,
    *,
    http_client: HttpClient | None = None,
) -> tuple[VideoMetadata, list[CaptionTrack]]:
    """Return video metadata and all available caption tracks."""
    meta = fetch_video_metadata(url_or_id, http_client=http_client)
    return meta, meta.caption_tracks


def fetch_transcript(
    url_or_id: str,
    *,
    languages: tuple[str, ...] | list[str] = ("en",),
    prefer_manual: bool = True,
    allow_generated: bool = True,
    translate_to: str | None = None,
    http_client: HttpClient | None = None,
) -> Transcript:
    """Fetch and parse a YouTube transcript into a :class:`Transcript` object."""
    client = http_client or UrllibHttpClient()
    meta = fetch_video_metadata(url_or_id, http_client=client)
    track = select_caption_track(
        meta.caption_tracks,
        languages=languages,
        prefer_manual=prefer_manual,
        allow_generated=allow_generated,
    )

    caption_url = _with_query_param(track.base_url, "fmt", "json3")
    if translate_to:
        caption_url = _with_query_param(caption_url, "tlang", translate_to)

    resp = client.get(caption_url)
    if resp.status >= 400 or not resp.body.strip():
        # Retry without fmt=json3 (default XML timedtext)
        fallback_url = track.base_url
        if translate_to:
            fallback_url = _with_query_param(fallback_url, "tlang", translate_to)
        resp = client.get(fallback_url)
        if resp.status >= 400 or not resp.body.strip():
            raise HttpFetchError(
                f"Failed to download caption track {track.language_code!r} (status {resp.status})"
            )

    segments = parse_captions(resp.body)
    return Transcript(
        segments=segments,
        video_id=meta.video_id,
        title=meta.title,
        author=meta.author,
        language=translate_to or track.language_code,
        is_generated=track.is_generated,
        source=f"https://www.youtube.com/watch?v={meta.video_id}",
        chapters=list(meta.chapters),
    )
