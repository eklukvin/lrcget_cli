import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from mediafile import MediaFile

import lrcget_cli

LRC = "[00:00.00] Тест\n[00:02.30] End\n"
PLAIN = "Тест\nEnd\n"


def response(data):
    body = io.BytesIO(json.dumps(data).encode())
    body.headers = Message()
    body.headers["Content-Type"] = "application/json; charset=utf-8"
    return body


class CliTest(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.http = self.enterContext(patch("lrcget_cli.urlopen"))
        self.sleep = self.enterContext(patch("lrcget_cli.time.sleep"))
        self.stdout = self.enterContext(redirect_stdout(io.StringIO()))
        self.stderr = self.enterContext(redirect_stderr(io.StringIO()))

    def audio(self, name, **tags):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        args = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc", "-t", "4"]
        for key, value in tags.items():
            args.extend(["-metadata", f"{key}={value}"])
        subprocess.run([*args, path], check=True)
        return path

    def request(self, index):
        url = urlsplit(self.http.call_args_list[index].args[0].full_url)
        return url.path, parse_qs(url.query)

    def test_explicit_and_default_get_are_equivalent(self):
        songs = [self.audio(f"Band - {name}.flac") for name in ("One", "Two")]
        self.http.side_effect = [response({"syncedLyrics": LRC}) for _ in range(4)]
        for prefix in ([], ["get"]):
            args = [*prefix, str(songs[0]), "-f", str(songs[1])]
            self.assertEqual(lrcget_cli.main(args), 0)
            for song in songs:
                self.assertEqual(song.with_suffix(".lrc").read_text(), LRC)
        self.assertEqual(self.request(0), self.request(2))
        self.assertEqual(self.request(1), self.request(3))

    def test_get_requires_a_path(self):
        for args in ([], ["get"]):
            with self.assertRaises(SystemExit) as error:
                lrcget_cli.main(args)
            self.assertEqual(error.exception.code, 2)
        self.http.assert_not_called()

    def test_file_uses_tags_and_preserves_existing_lrc(self):
        path = self.audio("01 - Wrong - Name.flac", title="Тест", artist="A & B", album="Demo")
        self.http.return_value = response({"syncedLyrics": LRC})
        self.assertEqual(lrcget_cli.main([str(path)]), 0)
        self.assertEqual(self.request(0), ("/api/get", {
            "artist_name": ["A & B"], "track_name": ["Тест"],
            "album_name": ["Demo"], "duration": ["4"],
        }))
        self.assertEqual(lrcget_cli.main([str(path)]), 0)
        self.http.assert_called_once()
        self.assertEqual(path.with_suffix(".lrc").read_text(encoding="utf-8"), LRC)

    def test_multiple_songs_in_argument_order(self):
        songs = [self.audio(f"Band - {name}.flac") for name in ("Three", "One", "Two")]
        self.http.side_effect = [response({"syncedLyrics": LRC}) for _ in songs]
        self.assertEqual(lrcget_cli.main(list(map(str, songs))), 0)
        titles = [self.request(i)[1]["track_name"][0] for i in range(3)]
        self.assertEqual(titles, ["Three", "One", "Two"])
        for song in songs:
            self.assertEqual(song.with_suffix(".lrc").read_text(), LRC)

    def test_force_with_overlapping_file_and_directory(self):
        first = self.audio("album/Band - One.flac")
        second = self.audio("album/Band - Two.mp3")
        for song in (first, second):
            song.with_suffix(".lrc").write_text("old")
        self.http.side_effect = [response({"syncedLyrics": LRC}) for _ in range(2)]
        self.assertEqual(lrcget_cli.main([str(first), "-f", str(self.root)]), 0)
        self.assertEqual(self.http.call_count, 2)
        for song in (first, second):
            self.assertEqual(song.with_suffix(".lrc").read_text(), LRC)

    def test_multiple_paths_continue_after_failure(self):
        first = self.audio("Band - One.flac")
        second = self.audio("Band - Two.flac")
        self.http.side_effect = [TimeoutError("offline"), response({"syncedLyrics": LRC})]
        self.assertEqual(lrcget_cli.main([str(first), str(second)]), 1)
        self.assertFalse(first.with_suffix(".lrc").exists())
        self.assertEqual(second.with_suffix(".lrc").read_text(), LRC)

    def test_overwrite_file_and_directory(self):
        path = self.audio("album/Band - Song.flac")
        output = path.with_suffix(".lrc")
        for flag, target in [("-f", path), ("--force", path), ("--overwrite", self.root)]:
            with self.subTest(flag=flag):
                output.write_text("original")
                self.http.return_value = response({"syncedLyrics": LRC})
                self.assertEqual(lrcget_cli.main([flag, str(target)]), 0)
                self.assertEqual(output.read_text(), LRC)

    def test_force_embeds_plain_and_keeps_lrc(self):
        path = self.audio("Band - Song.flac", lyrics="previous")
        output = path.with_suffix(".lrc")
        output.write_text("original")
        self.http.side_effect = [response({"plainLyrics": PLAIN}), response([])]
        self.assertEqual(lrcget_cli.main(["-f", str(path)]), 0)
        self.assertEqual(MediaFile(path).lyrics, PLAIN)
        self.assertEqual(output.read_text(), "original")

    def test_remove_unsynced_after_download(self):
        song = self.audio("Band - Song.flac", lyrics=PLAIN, album="Demo")
        self.http.return_value = response({"syncedLyrics": LRC})
        self.assertEqual(lrcget_cli.main(["--remove-unsynced", str(song)]), 0)
        self.assertEqual(song.with_suffix(".lrc").read_text(), LRC)
        self.assertIsNone(MediaFile(song).lyrics)
        self.assertEqual(MediaFile(song).album, "Demo")

    def test_existing_lrc_cleanup_is_opt_in_and_offline(self):
        for ext in ("mp3", "m4a", "flac", "ogg", "opus"):
            with self.subTest(ext=ext):
                song = self.audio(f"{ext}/Band - Song.{ext}", title="Song")
                tags = MediaFile(song)
                tags.lyrics = PLAIN
                tags.save()
                sidecar = song.with_suffix(".lrc")
                sidecar.write_text(LRC, encoding="utf-8-sig")
                original = song.read_bytes()
                self.assertEqual(lrcget_cli.main([str(song)]), 0)
                self.assertEqual(song.read_bytes(), original)
                self.assertEqual(lrcget_cli.main(["--remove-unsynced", str(song.parent)]), 0)
                self.assertIsNone(MediaFile(song).lyrics)
                self.assertEqual(MediaFile(song).title, "Song")
                self.assertEqual(sidecar.read_text(encoding="utf-8-sig"), LRC)
        self.http.assert_not_called()

    def test_cleanup_protects_plain_lyrics_without_a_timestamp(self):
        song = self.audio("Band - Song.flac", lyrics=PLAIN)
        original = song.read_bytes()
        for text in ("", "  ", "[ar:Band]\nplain text"):
            song.with_suffix(".lrc").write_text(text)
            self.assertEqual(lrcget_cli.main(["--remove-unsynced", str(song)]), 0)
            self.assertEqual(song.read_bytes(), original)
        self.http.assert_not_called()

    def test_cleanup_preserves_embedded_timed_lyrics(self):
        song = self.audio("Band - Song.flac", lyrics=LRC, syncedlyrics=LRC, unsyncedlyrics=PLAIN)
        song.with_suffix(".lrc").write_text(LRC)
        self.assertEqual(lrcget_cli.main(["--remove-unsynced", str(song)]), 0)
        tags = MediaFile(song).mgfile.tags
        self.assertNotIn("unsyncedlyrics", tags)
        self.assertEqual(tags["lyrics"], [LRC])
        self.assertEqual(tags["syncedlyrics"], [LRC])

    def test_force_cleanup_only_suppresses_plain_fallback_with_synced_lrc(self):
        first = self.audio("Band - One.flac", lyrics="previous")
        second = self.audio("Band - Two.flac")
        first.with_suffix(".lrc").write_text(LRC)
        self.http.side_effect = [response(data) for data in ({"plainLyrics": PLAIN}, []) * 2]
        self.assertEqual(lrcget_cli.main(["-f", "--remove-unsynced", str(self.root)]), 0)
        self.assertIsNone(MediaFile(first).lyrics)
        self.assertEqual(first.with_suffix(".lrc").read_text(), LRC)
        self.assertEqual(MediaFile(second).lyrics, PLAIN)
        self.assertFalse(second.with_suffix(".lrc").exists())

    def test_failed_lrc_write_leaves_embedded_lyrics_intact(self):
        song = self.audio("Band - Song.flac", lyrics=PLAIN)
        original = song.read_bytes()
        self.http.return_value = response({"syncedLyrics": LRC})
        with patch("lrcget_cli.save_lyrics", side_effect=OSError("disk full")):
            self.assertEqual(lrcget_cli.main(["--remove-unsynced", str(song)]), 1)
        self.assertEqual(song.read_bytes(), original)

    def test_force_preserves_lyrics_on_missing_lyrics_or_network_error(self):
        path = self.audio("Band - Song.flac")
        output = path.with_suffix(".lrc")
        output.write_text("original")
        self.http.side_effect = [response({"plainLyrics": "  "}), response([]),
                                 TimeoutError("offline")]
        for _ in range(2):
            self.assertEqual(lrcget_cli.main(["-f", str(path)]), 1)
            self.assertEqual(output.read_text(), "original")

    def test_synced_search_result_beats_plain_from_get_and_search(self):
        path = self.audio("Band - Song.m4a")
        original = path.read_bytes()
        match = dict(trackName="Song", artistName="Band", duration=4)
        self.http.side_effect = [
            response({"plainLyrics": PLAIN}),
            response([dict(match, plainLyrics="other"), dict(match, duration=5, syncedLyrics=LRC)]),
        ]
        self.assertEqual(lrcget_cli.main([str(path)]), 0)
        self.assertEqual(path.with_suffix(".lrc").read_text(), LRC)
        self.assertEqual(path.read_bytes(), original)

    def test_stanzas_are_opt_in_and_use_the_same_record(self):
        song = self.audio("Band - Song.flac")
        output = song.with_suffix(".lrc")
        record = {"syncedLyrics": LRC, "plainLyrics": "Тест\n\nEnd"}
        self.http.side_effect = [response(record), response(record)]
        self.assertEqual(lrcget_cli.main([str(song)]), 0)
        self.assertEqual(output.read_text(), LRC)
        self.assertEqual(lrcget_cli.main(["--stanzas", str(song)]), 0)
        self.assertEqual(output.read_text(), LRC)
        self.assertEqual(lrcget_cli.main(["--stanzas", "-f", str(song)]), 0)
        self.assertEqual(output.read_text(), "[00:00.00] Тест\n\n[00:02.30] End\n")
        self.assertEqual(self.http.call_count, 2)

    def test_stanzas_use_plain_text_from_selected_search_result(self):
        song = self.audio("Band - Song.flac")
        match = dict(trackName="Song", artistName="Band", duration=4,
                     syncedLyrics=LRC, plainLyrics="Тест\n\nEnd")
        self.http.side_effect = [response({"plainLyrics": PLAIN}), response([match])]
        self.assertEqual(lrcget_cli.main(["--stanzas", str(song)]), 0)
        self.assertEqual(song.with_suffix(".lrc").read_text(), LRC.replace("Тест\n", "Тест\n\n"))

    def test_stanzas_preserve_existing_gaps_and_formatting(self):
        synced = ("[ar:Band]\r\n[00:00.00] A\r\n[00:01.00]B\r\n"
                  "[00:02.00] \r\n[00:03.00] A\r\n\r\n[00:04.00] B")
        plain = "\n A\n  \n\nB\n\nA\n\nB\n\n"
        result = lrcget_cli.restore_stanzas(synced, plain)
        self.assertEqual(result, synced.replace(" A\r\n[00:01", " A\r\n\r\n[00:01"))
        self.assertEqual(lrcget_cli.restore_stanzas(result, plain), result)

    def test_stanzas_do_not_guess(self):
        for plain in ("", PLAIN, "Тест\n\nDifferent", "Тест\n\nEnd\nExtra", "End\n\nТест"):
            self.assertEqual(lrcget_cli.restore_stanzas(LRC, plain), LRC)

    def test_plain_from_search_preserves_existing_tags(self):
        for ext in ("mp3", "flac", "m4a", "ogg", "opus"):
            with self.subTest(ext=ext):
                path = self.audio(f"Song.{ext}", title="Song", artist="Band", album="Demo")
                match = dict(trackName="Song", artistName="Band", duration=4, plainLyrics=PLAIN)
                self.http.side_effect = [response({}), response([match])]
                self.assertEqual(lrcget_cli.main([str(path)]), 0, self.stderr.getvalue())
                tags = MediaFile(path)
                self.assertEqual(tags.lyrics, PLAIN)
                self.assertEqual((tags.artist, tags.title, tags.album), ("Band", "Song", "Demo"))
                self.assertFalse(path.with_suffix(".lrc").exists())

    def test_existing_embedded_lyrics_are_preserved_by_default(self):
        path = self.audio("Band - Song.flac", lyrics="previous")
        original = path.read_bytes()
        self.http.side_effect = [response({"plainLyrics": PLAIN}), response([])]
        self.assertEqual(lrcget_cli.main([str(path)]), 0)
        self.assertEqual(path.read_bytes(), original)
        self.assertIn("Kept existing", self.stdout.getvalue())

    def test_failed_tag_write_preserves_audio(self):
        path = self.audio("Band - Song.flac")
        original = path.read_bytes()
        self.http.side_effect = [response({"plainLyrics": PLAIN}), response([])]
        with patch.object(MediaFile, "save", side_effect=OSError("disk full")):
            self.assertEqual(lrcget_cli.main([str(path)]), 1)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_failed_write_preserves_original_and_cleans_up(self):
        output = self.root / "Song.lrc"
        output.write_text("original")
        with patch.object(Path, "write_text", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                lrcget_cli.save_lyrics(output, LRC, force=True)
        self.assertEqual(output.read_text(), "original")
        self.assertEqual(list(self.root.iterdir()), [output])

    def test_directory_keeps_going_after_errors_and_plain_lyrics(self):
        (self.root / "bad.mp3").write_bytes(b"bad")
        (self.root / "cover.jpg").touch()
        plain = self.audio("disc1/01 - Band - One.MP3")
        synced = self.audio("disc2/02.ogg", ARTIST="Band", TITLE="Two")
        self.http.side_effect = [
            response({"plainLyrics": "plain", "syncedLyrics": None}),
            response([]), response({"syncedLyrics": LRC}),
        ]
        self.assertEqual(lrcget_cli.main([str(self.root)]), 1)
        self.assertIn("bad.mp3", self.stderr.getvalue())
        self.assertNotIn("cover", self.stderr.getvalue())
        self.assertEqual(self.request(0)[1]["artist_name"], ["Band"])
        self.assertEqual(self.request(0)[1]["track_name"], ["One"])
        self.assertEqual(self.request(2)[1]["track_name"], ["Two"])
        self.assertFalse(plain.with_suffix(".lrc").exists())
        self.assertEqual(MediaFile(plain).lyrics, "plain")
        self.assertEqual(synced.with_suffix(".lrc").read_text(), LRC)

    def test_search_after_404_filters_versions(self):
        path = self.audio("Band - Test.m4a")
        record = dict(trackName="Test", artistName="Band", duration=4, syncedLyrics=LRC)
        self.http.side_effect = [
            HTTPError("url", 404, "missing", {}, None),
            response([
                dict(record, duration=20, syncedLyrics="[00:01] Wrong length"),
                dict(record, artistName="Other", syncedLyrics="[00:01] Wrong artist"),
                dict(record, trackName="Test live", syncedLyrics="[00:01] Wrong title"),
                dict(record, duration=5, syncedLyrics="[00:01] Less accurate"),
                record,
            ]),
        ]
        self.assertEqual(lrcget_cli.main([str(path)]), 0)
        self.assertEqual(self.request(1), ("/api/search", {
            "artist_name": ["Band"], "track_name": ["Test"],
        }))
        self.assertEqual(path.with_suffix(".lrc").read_text(), LRC)

    def test_title_only_rejects_ambiguous_search(self):
        path = self.audio("Test.wav")
        self.http.return_value = response([
            dict(trackName="Test", artistName=artist, duration=4, syncedLyrics=LRC)
            for artist in ("A", "B")
        ])
        self.assertEqual(lrcget_cli.main([str(path)]), 1)
        self.assertIn("ambiguous", self.stderr.getvalue())
        self.assertFalse(path.with_suffix(".lrc").exists())

    def test_rate_limit(self):
        self.http.side_effect = [
            HTTPError("url", 429, "slow down", {"Retry-After": "10"}, None),
            response({"syncedLyrics": LRC}),
        ]
        with patch("lrcget_cli.time.monotonic", return_value=100):
            result = lrcget_cli.LRCLib().lookup(lrcget_cli.Track("Test", "Band", "", 4))
        self.assertEqual(result, lrcget_cli.Lyrics(LRC, True))
        self.assertGreaterEqual(self.sleep.call_args.args[0], 10)

    def test_invalid_and_instrumental_results_are_ignored(self):
        for lyrics in [None, "", "plain", "[ar:artist]\nplain"]:
            self.assertIsNone(lrcget_cli.parse_lyrics({"syncedLyrics": lyrics}))
        self.assertIsNone(lrcget_cli.parse_lyrics({
            "syncedLyrics": LRC, "plainLyrics": PLAIN, "instrumental": True,
        }))
