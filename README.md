# yt-transcript

Zero-dependency YouTube caption and subtitle toolkit in pure Python (3.10+). Fetch timedtext captions directly from YouTube or process local `.srt`, `.vtt`, `.json3`, and XML caption files offline: deduplicate rolling auto-captions, strip bracketed sound tags and hesitation fillers, re-stitch broken sentences, group by chapters, search with timestamp jump URLs, and export to Markdown, plain text, SRT, WebVTT, or JSON.

## Architecture

```
YouTube URL / ID                         Local Caption File (.srt/.vtt/.json3/.xml)
       |                                                    |
       v                                                    v
  [ fetcher.py ]                                      [ parsers.py ]
  Watch page + InnerTube fallback                     Format sniffing + cue parsing
  (injectable HttpClient, stdlib urllib)                    |
       |                                                    |
       +------------------------+---------------------------+
                                |
                                v
                        Transcript Model
                                |
          +---------------------+---------------------+
          |                     |                     |
          v                     v                     v
    [ cleaner.py ]       [ chapters.py ]       [ search.py ]
    - Rolling cue dedup  - Description/marker  - Substring & regex
    - Bracket & filler     chapter parsing     - Context window
      cleanup            - Fixed-interval      - youtu.be/?t= jump URLs
    - Sentence restitch    bucketing
          |                     |
          +----------+----------+
                     |
                     v
              [ exporters.py ]
        Markdown | Text | SRT | VTT | JSON
```

## Installation

Requires Python 3.10 or newer. No third-party runtime dependencies are installed.

```bash
pip install git+https://github.com/amanhammadK/yt-transcript.git
```

For local development:

```bash
git clone https://github.com/amanhammadK/yt-transcript.git
cd yt-transcript
pip install -e ".[dev]"
```

## Quick Start

### Fetch a YouTube transcript as chapter-grouped Markdown

```bash
yt-transcript fetch https://youtu.be/dQw4w9WgXcQ --restitch --strip-fillers -f md -o transcript.md
```

Sample output:

```markdown
# Zero Dependency Python CLI

- **Author:** Aman Dev
- **Video:** https://youtu.be/dQw4w9WgXcQ
- **Language:** en
- **Duration:** 03:00
- **Segments:** 2

## Intro ([00:00](https://youtu.be/dQw4w9WgXcQ?t=0))

- [`00:00`](https://youtu.be/dQw4w9WgXcQ?t=0) Welcome everyone.

## Demo ([01:00](https://youtu.be/dQw4w9WgXcQ?t=60))

- [`01:02`](https://youtu.be/dQw4w9WgXcQ?t=62) Now let us run the parser demo.
```

### List available caption tracks

```bash
yt-transcript tracks dQw4w9WgXcQ
```

Sample output:

```text
Video: Zero Dependency Python CLI (dQw4w9WgXcQ)
LANG       KIND       TRANSLATABLE  NAME
en         auto       yes           English (auto-generated)
en         manual     yes           English
```

### Clean and re-stitch a local WebVTT / SRT / JSON3 file offline

```bash
yt-transcript clean talk.en.vtt --video-id dQw4w9WgXcQ --strip-fillers --restitch --interval 300 -f md
```

### Search transcripts with timestamp jump links

```bash
yt-transcript search talk.en.vtt "parser|tokenizer" --regex --video-id dQw4w9WgXcQ
```

Sample output:

```text
[01:02] (https://youtu.be/dQw4w9WgXcQ?t=62) Now let us run the parser demo.
```

### Convert between subtitle formats

```bash
yt-transcript convert captions.json3 --clean -f srt -o captions.srt
```

## CLI Reference

| Subcommand | Description | Key Flags |
| --- | --- | --- |
| `fetch <url_or_id>` | Fetch captions from YouTube, clean, and export | `-l/--lang`, `--auto-only`, `--no-auto`, `--translate`, `--no-dedup`, `--keep-brackets`, `--strip-fillers`, `--restitch`, `--chapters`, `--interval`, `-f/--format`, `-o/--output` |
| `tracks <url_or_id>` | List available caption tracks for a video | `--json` |
| `clean <file>` | Clean, deduplicate, restitch, and export a local caption file | `--input-format`, `--video-id`, `--title`, `--no-dedup`, `--keep-brackets`, `--strip-fillers`, `--restitch`, `--chapters`, `--interval`, `-f/--format`, `-o/--output` |
| `search <source> <query>` | Search a local file or YouTube video for keywords/regex | `-l/--lang`, `--video-id`, `-E/--regex`, `-s/--case-sensitive`, `-C/--context`, `--no-clean`, `--restitch`, `--json` |
| `convert <file>` | Convert a local caption file across formats | `--input-format`, `--video-id`, `--clean`, `--strip-fillers`, `--restitch`, `-f/--format`, `-o/--output` |

### Exit Codes

- `0`: Command completed successfully (for `search`, at least one match was found).
- `1`: Runtime/fetch error, missing captions, or `search` returned zero matches.
- `2`: Invalid CLI arguments, invalid regex, unsupported format, or missing input file.

## Python Library Usage

```python
from yt_transcript import (
    CleanOptions,
    clean_transcript,
    export_markdown,
    load_transcript_file,
    search_transcript,
)

transcript = load_transcript_file("talk.en.vtt", video_id="dQw4w9WgXcQ")
cleaned = clean_transcript(
    transcript,
    CleanOptions(deduplicate=True, remove_brackets=True, remove_fillers=True, restitch=True),
)

for hit in search_transcript(cleaned, "architecture"):
    print(hit.timestamp, hit.url, hit.text)

markdown = export_markdown(cleaned, interval_seconds=300)
```

For deterministic testing of `fetch_transcript` and `list_caption_tracks`, pass any object implementing the `HttpClient` protocol (`get(url, headers)` and `post_json(url, payload, headers)`) via the `http_client=` keyword argument.

## Development & Testing

```bash
ruff format --check src tests
ruff check src tests
pytest -q
python -m yt_transcript --help
```

## License

MIT License. See [LICENSE](LICENSE).
