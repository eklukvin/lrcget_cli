#!/usr/bin/env python3
"""Save synced LRCLIB lyrics as .lrc files or embed plain lyrics as a fallback."""

import argparse
import difflib
import hashlib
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


def publish_token(challenge: dict) -> str:
    """Complete LRCLIB's single-use proof of work before the five-minute expiry."""
    if not isinstance(challenge, dict):
        raise ValueError("invalid LRCLIB challenge")
    prefix = challenge.get("prefix")
    target = challenge.get("target")
    if not isinstance(prefix, str) or not re.fullmatch(r"[!-~]+", prefix) or ":" in prefix:
        raise ValueError("invalid LRCLIB challenge prefix")
    if not isinstance(target, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", target):
        raise ValueError("invalid LRCLIB challenge target")
    threshold = bytes.fromhex(target)
    deadline = time.monotonic() + 290
    nonce = 0
    while time.monotonic() < deadline:
        if hashlib.sha256(f"{prefix}{nonce}".encode()).digest() <= threshold:
            return f"{prefix}:{nonce}"
        nonce += 1
    raise TimeoutError("LRCLIB publish challenge expired")


class LRCLib:
    def __init__(self):
        self.next_request = 0.0
        contact = os.getenv("LRCLIB_CONTACT") or "https://github.com/eklukvin/lrcget_cli"
        self.user_agent = f"lrcget_cli/0.1 ({contact})"

    def request(self, endpoint, *, data=None, token=None, **params):
        url = f"{API}/{endpoint}"
        if params:
            url += "?" + urlencode(params)
        request = Request(url, data=data, headers={"User-Agent": self.user_agent})
        if token:
            request.add_header("Content-Type", "application/json")
            request.add_header("X-Publish-Token", token)
        for attempt in range(3):
            if (wait := self.next_request - time.monotonic()) > 0:
                time.sleep(wait)
            delay = 0.5
            try:
                with urlopen(request, timeout=20) as response:
                    if endpoint == "publish":
                        if response.status != 201:
                            raise ValueError(f"unexpected publish status {response.status}")
                        return
                    if response.headers.get_content_type() != "application/json":
                        raise ValueError("expected JSON from LRCLIB")
                    result = json.load(response)
                    if endpoint == "get" and not isinstance(result, dict):
                        raise ValueError("invalid LRCLIB record")
                    return result
            except HTTPError as error:
                with error:
                    if error.code == 400 and endpoint == "publish":
                        detail = error.read(2048).decode("utf-8", errors="replace")
                        raise ValueError(f"LRCLIB rejected the submission: {detail or error.reason}") from error
                if error.code == 404 and endpoint == "get":
                    return None
                if error.code not in (429, 503):
                    raise
                # Respect Retry-After even when the next request is for another file.
                seconds = int(error.headers.get("Retry-After", 2 ** attempt))
                delay = max(1, seconds) * random.uniform(1, 1.3)
                # Never replay a submission with a single-use token.
                if token or attempt == 2:
                    raise
            finally:
                self.next_request = time.monotonic() + delay

    def get_record(self, track: Track) -> dict | None:
        signature = dict(track_name=track.title, artist_name=track.artist,
                         duration=track.duration)
        if track.album:
            signature["album_name"] = track.album
        return self.request("get", **signature)

    def publish(self, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        challenge = self.request("request-challenge", data=b"")
        self.request("publish", data=data, token=publish_token(challenge))

    def lookup(self, track: Track) -> Lyrics | None:
        fallback = None
        params = {"track_name": track.title}
        if track.artist:
            params["artist_name"] = track.artist
            if 1 <= track.duration <= 3600:
                fallback = parse_lyrics(self.get_record(track))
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


def plain_from_lrc(synced: str) -> str:
    """Keep stanza breaks and section labels, dropping LRC headers and timing."""
    lines = []
    has_timed_text = False
    for line in synced.splitlines():
        line = line.strip()
        if re.fullmatch(r"\[[a-zA-Z]+:.*\]", line):
            continue
        timed = False
        while match := TIMESTAMP.match(line):
            timed = True
            line = line[match.end():].lstrip()
        line = re.sub(r"<\d+:[0-5]\d(?:[.:]\d+)?>", "", line).strip()
        if timed and line:
            has_timed_text = True
        lines.append(line)
    if not has_timed_text:
        raise ValueError("the .lrc file contains no timestamped lyrics")
    return "\n".join(lines).strip()


def preview_publish(payload: dict, existing: dict | None) -> bool:
    if existing is None:
        print("No matching LRCLIB record found.")
        existing = {}
    else:
        print(f"LRCLIB match: {existing.get('artistName')} — {existing.get('trackName')} "
              f"({existing.get('albumName')}, {existing.get('duration')}s)")
    changed = False
    for field in ("syncedLyrics", "plainLyrics"):
        original = existing.get(field)
        if original is not None and not isinstance(original, str):
            raise ValueError(f"invalid {field} in LRCLIB response")
        before = (original or "").splitlines()
        after = payload[field].splitlines()
        if before == after:
            continue
        changed = True
        for line in difflib.unified_diff(before, after, f"LRCLIB/{field}",
                                         f"local/{field}", lineterm=""):
            print(line.replace("\x1b", r"\x1b"))
    if changed and existing.get("hasWordSync"):
        print("Warning: the current version has word timing. Publishing will replace it "
              "with line timing.")
    return changed


def publish_audio(audio: Path, client: LRCLib, args: argparse.Namespace) -> bool:
    sidecar = audio.with_suffix(".lrc")
    if not sidecar.is_file():
        raise ValueError(f"missing lyrics file {sidecar}")
    synced = sidecar.read_text(encoding="utf-8-sig")
    plain = plain_from_lrc(synced)
    track = read_track(audio)
    if not (track.title and track.artist and track.album):
        raise ValueError("publishing requires a title, artist and album")
    if not 1 <= track.duration <= 3600:
        raise ValueError("publishing requires a duration between 1 and 3600 seconds")
    payload = dict(trackName=track.title, artistName=track.artist, albumName=track.album,
                   duration=track.duration, syncedLyrics=synced, plainLyrics=plain)
    print(f"\n{sidecar}\n{track.artist} — {track.title} ({track.album}, {track.duration}s)")
    if not preview_publish(payload, client.get_record(track)):
        print("Already up to date.")
        return True
    if args.dry_run:
        print("Dry run. Nothing published.")
        return True
    answer = input("Publish these changes publicly to LRCLIB? [y/N] ")
    if answer.strip().lower() not in ("y", "yes"):
        print("Skipped.")
        return True
    print("Publishing to LRCLIB…", flush=True)
    client.publish(payload)
    print(f"Published {sidecar}")
    return True


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Dispatch before parsing so options can still appear between paths.
    # argparse's parse_intermixed_args does not support subparsers.
    if argv and argv[0] == "publish":
        return publish(argv[1:])
    if argv and argv[0] == "get":
        argv = argv[1:]
    return get(argv)


def get(argv) -> int:
    parser = argparse.ArgumentParser(
        usage="%(prog)s [get] [options] path [path ...]\n"
              "       %(prog)s publish [--dry-run] path [path ...]",
        description=f"{__doc__}\n\nThe get command is the default. You can omit it.\n"
                    "Use %(prog)s publish --help for public submissions.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Processing continues after individual failures.

Exit status
  0  All tracks succeeded or were skipped.
  1  A lookup or file operation failed, lyrics were unavailable,
     or the scan found no audio files.
  2  Invalid arguments or missing ffprobe.""",
    )
    parser.add_argument("-f", "--force", "--overwrite", action="store_true",
                        help="refresh .lrc files or embedded lyrics, keeping .lrc on plain matches")
    parser.add_argument("--stanzas", action="store_true",
                        help="copy blank lines from matching plain lyrics into downloaded "
                             ".lrc files without changing timestamps")
    parser.add_argument("--remove-unsynced", action="store_true",
                        help="remove embedded plain lyrics when a new or existing .lrc "
                             "has timestamps. This saves a click in players that ask "
                             "which lyrics to show.")
    return run(parser, argv, process_audio)


def publish(argv) -> int:
    parser = argparse.ArgumentParser(
        prog=f"{Path(sys.argv[0]).name} publish",
        description="""Publish synced and plain lyrics to LRCLIB. For Song.flac, the CLI reads
Song.lrc and derives the plain text from it. Audio stays local.""",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Each track needs a title, artist, album and duration (1–3600 seconds).
The UTF-8 .lrc file must contain timestamped text.

Review each diff. Type y to make the lyrics public or press Enter to skip.
The CLI skips unchanged tracks and handles proof of work automatically.

Exit status
  0  All tracks succeeded or were skipped.
  1  A track failed, no audio files were found, or input ended at a prompt.
  2  Invalid arguments or missing ffprobe.""",
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="send only track metadata to LRCLIB and preview changes")
    return run(parser, argv, publish_audio)


def run(parser, argv, process) -> int:
    parser.add_argument("paths", metavar="path", nargs="+", type=Path,
                        help="one or more audio files or directories (recursive)")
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
                if not process(audio, client, args):
                    status = max(status, 1)
            except EOFError:
                print("No confirmation received. Stopping.", file=sys.stderr)
                return 1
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
