# lrcget_cli

Download lyrics from [LRCLIB](https://lrclib.net/) for a single audio file or
a directory tree. The CLI saves synced lyrics beside each track as a UTF-8
`.lrc` file. **If only plain lyrics are available, it writes them into the
audio file’s tags.**

## Setup

Use Python 3.10 or later and make sure `ffprobe` (part of FFmpeg) is on your
`PATH`. Install MediaFile in the Python environment you’ll use to run the CLI.

```sh
python3 -m pip install mediafile==0.18.0
```

## Usage

From the repository directory, pass an audio file or a directory to scan recursively.

```sh
python3 lrcget_cli.py "Music/Artist - Title.flac"
python3 lrcget_cli.py Music/
python3 lrcget_cli.py -f Music/
```

By default, the CLI skips tracks that already have a matching `.lrc` file.
Use `-f` (`--force`, `--overwrite`) to look them up again.

| LRCLIB result | Default | With `-f` |
| --- | --- | --- |
| Synced lyrics | Create `Title.lrc` beside `Title.flac` | Create or replace the `.lrc` file |
| Plain lyrics only | Keep existing embedded lyrics or add them if missing | Update the embedded lyrics and keep any existing `.lrc` file |

Embedding preserves the encoded audio. The CLI verifies the tags on a
temporary copy before replacing the original, so allow enough free space for
one extra copy of the largest track.

## Matching

The CLI sends the track’s title, artist, album and duration to LRCLIB.
It infers missing artist and title information from filenames like
`Artist - Title.flac`. If the artist is still unknown, it searches by title
and duration and skips matches that point to multiple artists.

[LRCLIB asks clients](https://lrclib.net/docs.txt) to include a project URL or
email address in the User-Agent. Set `LRCLIB_CONTACT` to the contact you want
to share. By default the CLI sends only its name and version.

## Exit status

A directory scan continues after individual failures.

- `0` — All tracks succeeded or were skipped.
- `1` — A lookup or file operation failed, lyrics were unavailable, or the scan found no audio files.
- `2` — Invalid arguments or missing `ffprobe`.

## Tests

Run `python3 -m unittest` with Python 3.11+ and FFmpeg. The tests run offline.
