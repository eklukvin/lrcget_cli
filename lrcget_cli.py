#!/usr/bin/env python3
"""Save synced LRCLIB lyrics as .lrc files or embed plain lyrics as a fallback."""

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from mediafile import MediaFile, UnreadableFileError

API = "https://lrclib.net/api"
AUDIO_EXTENSIONS = set("""
    .aac .ac3 .aif .aiff .alac .amr .ape .au .dff .dsf .dts .flac .m4a .m4b
    .mka .mp2 .mp3 .mpc .oga .ogg .opus .spx .tak .tta .wav .webm .wma .wv
""".split())
TIMESTAMP = re.compile(r"^\s*\[\d+:[0-5]\d(?:[.:]\d+)?\]", re.MULTILINE)


@dataclass(frozen=True)
class Track:
    title: str
    artist: str
    album: str
    duration: int

    def matches(self, record: dict) -> bool:
        title = record.get("trackName")
        artist = record.get("artistName")
        duration = record.get("duration")
        return (
            isinstance(title, str) and title.casefold() == self.title.casefold()
            and isinstance(artist, str) and bool(artist)
            and (not self.artist or artist.casefold() == self.artist.casefold())
            and isinstance(duration, (int, float))
            and abs(duration - self.duration) <= 2
        )


def read_track(path: Path) -> Track:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=duration:stream_tags:format=duration:format_tags",
         "-of", "json", str(path.absolute())],
        capture_output=True, encoding="utf-8", timeout=30,
    )
    if probe.returncode:
        raise ValueError(probe.stderr.strip() or "ffprobe failed")
    info = json.loads(probe.stdout)
    if not info.get("streams"):
        raise ValueError("no audio stream")

    # Ogg stores tags on the audio stream, MP3 and FLAC on the container.
    stream, container = info["streams"][0], info.get("format", {})
    tags = {
        key.lower(): value.strip()
        for source in (container, stream)
        for key, value in source.get("tags", {}).items()
        if value.strip()
    }
    duration = stream.get("duration") or container.get("duration")
    if not duration:
        raise ValueError("unknown track duration")

    name = re.sub(r"^\d{1,3}\s*[-.]\s+", "", path.stem)
    if " - " in name:
        artist, title = name.split(" - ", 1)
    else:
        artist, title = "", re.sub(r"^\d{1,3}\s+", "", name)
    return Track(
        tags.get("title") or title.strip(),
        tags.get("artist") or artist.strip() or tags.get("album_artist", ""),
        tags.get("album", ""),
        round(float(duration)),
    )


@dataclass(frozen=True)
class Lyrics:
    text: str
    synced: bool
    plain: str | None = None


def restore_stanzas(synced: str, plain: str) -> str:
    """Copy paragraph breaks only if the two versions agree line for line."""
    lines = synced.splitlines(keepends=True)
    timed = []
    for i, line in enumerate(lines):
        text = TIMESTAMP.sub("", line.lstrip("\ufeff")).strip()
        if text and not re.fullmatch(r"\[[a-zA-Z]+:.*\]", text):
            timed.append((i, text))
    untimed = [(i, s.strip()) for i, s in enumerate(plain.splitlines()) if s.strip()]
    if [text for _, text in timed] != [text for _, text in untimed]:
        return synced

    for n in range(1, len(timed)):
        i = timed[n][0]
        # A blank or timestamp-only line in the LRC already separates these lines.
        if untimed[n][0] > untimed[n - 1][0] + 1 and i == timed[n - 1][0] + 1:
            lines[i] = ("\r\n" if lines[i - 1].endswith("\r\n") else "\n") + lines[i]
    return "".join(lines)


def parse_lyrics(record) -> Lyrics | None:
    if record is None:
        return None
    if not isinstance(record, dict):
        raise ValueError("invalid LRCLIB record")
    if record.get("instrumental"):
        return None
    plain = record.get("plainLyrics")
    if not isinstance(plain, str) or not plain.strip():
        plain = None
    synced = record.get("syncedLyrics")
    if isinstance(synced, str) and TIMESTAMP.search(synced):
        return Lyrics(synced, True, plain)
    if plain:
        return Lyrics(plain, False)
    return None


class LRCLib:
    def __init__(self):
        self.next_request = 0.0
        self.user_agent = "lrcget_cli/0.1"
        if contact := os.getenv("LRCLIB_CONTACT"):
            self.user_agent += f" ({contact})"

    def request(self, endpoint, **params):
        request = Request(f"{API}/{endpoint}?{urlencode(params)}",
                          headers={"User-Agent": self.user_agent})
        for attempt in range(3):
            if (wait := self.next_request - time.monotonic()) > 0:
                time.sleep(wait)
            delay = 0.5
            try:
                with urlopen(request, timeout=20) as response:
                    if response.headers.get_content_type() != "application/json":
                        raise ValueError("expected JSON from LRCLIB")
                    return json.load(response)
            except HTTPError as error:
                error.close()
                if error.code == 404:
                    return None
                if error.code not in (429, 503):
                    raise
                # Respect Retry-After even when the next request is for another file.
                seconds = int(error.headers.get("Retry-After", 2 ** attempt))
                delay = max(1, seconds) * random.uniform(1, 1.3)
                if attempt == 2:
                    raise
            finally:
                self.next_request = time.monotonic() + delay

    def lookup(self, track: Track) -> Lyrics | None:
        fallback = None
        params = {"track_name": track.title}
        if track.artist:
            params["artist_name"] = track.artist
            if 1 <= track.duration <= 3600:
                signature = dict(params, duration=track.duration)
                if track.album:
                    signature["album_name"] = track.album
                fallback = parse_lyrics(self.request("get", **signature))
                if fallback and fallback.synced:
                    return fallback

        # Other releases of the same recording can have better lyrics.
        records = self.request("search", **params) or []
        if not isinstance(records, list):
            raise ValueError("expected a list from LRCLIB search")
        matches = [r for r in records if isinstance(r, dict) and track.matches(r)]
        if len({r["artistName"].casefold() for r in matches}) > 1:
            raise ValueError("ambiguous title, add an artist tag")
        matches.sort(key=lambda r: abs(r["duration"] - track.duration))
        for record in matches:
            lyrics = parse_lyrics(record)
            if lyrics and lyrics.synced:
                return lyrics
            if fallback is None:
                fallback = lyrics
        return fallback


def audio_files(path: Path):
    if path.is_file():
        yield path
    else:
        for file in sorted(path.rglob("*")):
            if file.suffix.lower() in AUDIO_EXTENSIONS and file.is_file():
                yield file


def save_lyrics(output: Path, lyrics: str, force: bool) -> None:
    if force and output.exists():
        # Stage on the same filesystem so a failed write leaves the old lyrics intact.
        with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
            staged = Path(tmp) / output.name
            staged.write_text(lyrics, encoding="utf-8")
            shutil.copymode(output, staged)
            staged.replace(output)
    else:
        with output.open("x", encoding="utf-8") as file:
            file.write(lyrics)


def plain_lyric_keys(media: MediaFile) -> list[str]:
    # MediaFile.lyrics only exposes the default USLT frame. Include other
    # languages and descriptions, but leave SYLT and timestamped text intact.
    keys = []
    for key, value in media.mgfile.tags.items():
        name = key.lower().removeprefix("txxx:")
        if not (name.startswith("uslt:") or name in {
            "uslt", "lyrics", "unsyncedlyrics", "©lyr", "wm/lyrics",
        }):
            continue
        texts = getattr(value, "text", value)
        if not isinstance(texts, list):
            texts = [texts]
        if not any(TIMESTAMP.search(str(text).lstrip("\ufeff")) for text in texts):
            keys.append(key)
    return keys


def update_embedded_lyrics(audio: Path, lyrics: str | None, force: bool = False) -> bool:
    """Set plain lyrics, or remove them when lyrics is None."""
    target = audio.resolve(strict=True)
    original = MediaFile(target, raise_on_unsupported_wav=True)
    if lyrics is None:
        if not plain_lyric_keys(original):
            return False
    elif original.lyrics and not force:
        return False
    keep_v23 = getattr(original.mgfile.tags, "version", None) == (2, 3, 0)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        staged = Path(tmp) / target.name
        shutil.copy2(target, staged)
        tags = MediaFile(staged, id3v23=keep_v23)
        if lyrics is None:
            for key in plain_lyric_keys(tags):
                del tags.mgfile.tags[key]
        else:
            tags.lyrics = lyrics
        tags.save()
        verified = MediaFile(staged)
        if lyrics is None and plain_lyric_keys(verified):
            raise ValueError("could not remove embedded plain lyrics")
        if lyrics is not None and verified.lyrics != lyrics:
            raise ValueError("could not verify embedded lyrics")
        staged.replace(target)
    return True


def process_audio(audio: Path, client: LRCLib, args: argparse.Namespace) -> bool:
    output = audio.with_suffix(".lrc")
    lookup = args.force or not output.exists()
    lyrics = client.lookup(read_track(audio)) if lookup else None
    if not lookup:
        print(f"Skipped existing {output}")
    elif not lyrics:
        print(f"No lyrics for {audio}", file=sys.stderr)
    elif lyrics.synced:
        text = lyrics.text
        if args.stanzas and lyrics.plain:
            text = restore_stanzas(text, lyrics.plain)
        save_lyrics(output, text, args.force)
        print(f"Saved {output}")

    if args.remove_unsynced and output.is_file() and TIMESTAMP.search(
        output.read_text(encoding="utf-8-sig", errors="replace")
    ):
        if update_embedded_lyrics(audio, None):
            print(f"Removed embedded plain lyrics from {audio}")
    elif lyrics and not lyrics.synced:
        if update_embedded_lyrics(audio, lyrics.text, args.force):
            print(f"Embedded plain lyrics in {audio}")
        else:
            print(f"Kept existing embedded lyrics in {audio}")
    return not lookup or lyrics is not None


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Dispatch before parsing so options can still appear between paths.
    # argparse's parse_intermixed_args does not support subparsers.
    if argv and argv[0] == "get":
        argv = argv[1:]
    return get(argv)


def get(argv) -> int:
    parser = argparse.ArgumentParser(
        usage="%(prog)s [get] [options] path [path ...]",
        description=f"{__doc__}\n\nThe get command is the default. You can omit it.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Processing continues after individual failures.

Exit status
  0  All tracks succeeded or were skipped.
  1  A lookup or file operation failed, lyrics were unavailable,
     or the scan found no audio files.
  2  Invalid arguments or missing ffprobe.""",
    )
    parser.add_argument("paths", metavar="path", nargs="+", type=Path,
                        help="one or more audio files or directories (recursive)")
    parser.add_argument("-f", "--force", "--overwrite", action="store_true",
                        help="refresh .lrc files or embedded lyrics, keeping .lrc on plain matches")
    parser.add_argument("--stanzas", action="store_true",
                        help="copy blank lines from matching plain lyrics into downloaded "
                             ".lrc files without changing timestamps")
    parser.add_argument("--remove-unsynced", action="store_true",
                        help="remove embedded plain lyrics when a new or existing .lrc "
                             "has timestamps. This saves a click in players that ask "
                             "which lyrics to show.")
    args = parser.parse_intermixed_args(argv)
    if not shutil.which("ffprobe"):
        parser.error("ffprobe is required (install FFmpeg)")

    client = LRCLib()
    status = 0
    seen = set()
    for path in args.paths:
        if not (path.is_file() or path.is_dir()):
            print(f"Not a file or directory: {path}", file=sys.stderr)
            status = 2
            continue
        found = False
        for audio in audio_files(path):
            found = True
            key = audio.absolute()
            if key in seen:
                continue
            seen.add(key)
            try:
                if not process_audio(audio, client, args):
                    status = max(status, 1)
            except (OSError, ValueError, UnreadableFileError, HTTPException,
                    subprocess.TimeoutExpired) as error:
                print(f"{audio}: {error}", file=sys.stderr)
                status = max(status, 1)
        if not found:
            print(f"No audio files in {path}", file=sys.stderr)
            status = max(status, 1)
    return status


if __name__ == "__main__":
    sys.exit(main())
