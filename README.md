# lrcget_cli

Download lyrics from [LRCLIB](https://lrclib.net/) for audio files or entire
directory trees. The CLI saves synced lyrics beside each track as a UTF-8
`.lrc` file. **If only plain lyrics are available, it writes them into the
audio file’s tags.**

## Setup

Install Python 3.10+ and FFmpeg, with `ffprobe` on your `PATH`. From the
repository directory, create a virtual environment and install the CLI.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
```

You can now run `lrcget_cli` from any directory. In a new shell, reactivate
the environment with `source .venv/bin/activate` from the repository directory.

## Usage

`get` is the default command. These two calls do the same thing.

```sh
lrcget_cli "Music/Artist - Title.flac"
lrcget_cli get "Music/Artist - Title.flac"
```

Pass one or more files or directories in any combination. The CLI scans
directories recursively and processes each path once. Use `./get` for a
directory named `get`.

```sh
lrcget_cli "Song One.mp3" "Song Two.flac" "Song Three.m4a"
lrcget_cli Music/
lrcget_cli -f Music/
```

By default, the CLI skips tracks that already have a matching `.lrc` file.
Use `-f` (`--force`, `--overwrite`) to look them up again.

| LRCLIB result | Default | With `-f` |
| --- | --- | --- |
| Synced lyrics | Create `Title.lrc` beside `Title.flac` | Create or replace the `.lrc` file |
| Plain lyrics only | Keep existing embedded lyrics or add them if missing | Update the embedded lyrics and keep any existing `.lrc` file |

### Stanza breaks

If synced lyrics look like a wall of text, use `--stanzas` to add blank lines
between sections such as verses and choruses. Players like Musicolet display
these breaks.

```sh
lrcget_cli --stanzas Music/
```

The CLI copies paragraph breaks from LRCLIB’s plain lyrics when the words
match line by line. It preserves the original timestamps and any existing
gaps. If the plain lyrics are missing or differ, the synced text stays as
downloaded. Add `-f` to download fresh copies of existing `.lrc` files.

### Embedded lyrics

Some players ask which lyrics to show when a track has both embedded plain
lyrics and a synced `.lrc` file. Use `--remove-unsynced` to skip that choice
and save a click.

```sh
lrcget_cli --remove-unsynced Music/
```

This removes embedded plain lyrics when a new or existing `.lrc` file contains
timestamps. Existing files qualify without `-f` or a network lookup. Even with
`-f`, the CLI keeps the synced file and avoids embedding a plain fallback.

Tag changes preserve the encoded audio. The CLI verifies the tags on a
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

## Development

Use `python -m pip install -e .` to make source edits take effect without
reinstalling. Run the offline tests with `python -m unittest` from the repository
directory (Python 3.11+ and FFmpeg required).
