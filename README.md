# lrcget_cli

Download lyrics from [LRCLIB](https://lrclib.net/) or [publish](#publishing)
your own synced lyrics. Downloads go into a UTF-8 `.lrc` file beside each
track. **If only plain lyrics are available, the CLI writes them into the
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
directories recursively and processes each path once. Use `./get` or
`./publish` for directories named after commands.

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

## Publishing

Pass one or more audio files or directories to `publish`. For `Song.flac`,
the CLI reads `Song.lrc` from the same directory. Each track needs a title,
artist, album and duration (1–3600 seconds). The UTF-8 lyrics file must
contain at least one timestamped line of text.

```sh
lrcget_cli publish --dry-run "Music/Artist - Title.flac"
lrcget_cli publish "Music/Artist - Title.flac"
```

`--dry-run` sends track metadata to LRCLIB and shows what would change
without uploading lyrics. The preview compares both the synced lyrics and
the plain text derived from them. The plain version keeps stanza breaks and
section labels and drops timestamps and LRC headers. Audio stays local.

Without `--dry-run`, the CLI asks for confirmation before each **public
submission**. Type `y` to publish or press Enter to skip. Unchanged tracks
are skipped automatically. After confirmation, the CLI completes LRCLIB’s
anti-spam proof of work, which can take a little time. No account or API key
is required.

Check the diff carefully, especially if the existing version has word-level
timing. Publishing an LRC replaces that timing with line timing. LRCLIB’s
[experimental publishing API](https://lrclib.net/docs#publish-a-new-lyrics)
keeps earlier revisions.

## Matching

The CLI sends the track’s title, artist, album and duration to LRCLIB.
It infers missing artist and title information from filenames like
`Artist - Title.flac`. If the artist is still unknown, `get` searches by
title and duration and skips ambiguous matches. `publish` requires an artist.

The CLI identifies itself to LRCLIB with its name, version and GitHub URL.
Set `LRCLIB_CONTACT` to use a different project URL or contact email.

## Development

Use `python -m pip install -e .` to make source edits take effect without
reinstalling. Run the offline tests with `python -m unittest` from the repository
directory (Python 3.11+ and FFmpeg required).
