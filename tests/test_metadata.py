import io
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from mutagen.id3 import APIC, ID3, TIT2, TPE1
from mutagen.mp3 import MP3
from PIL import Image
from yt_dlp import YoutubeDL

from app import create_app
from app.downloader import cancel_download, download_youtube
from app.metadata import tag_mp3


class MetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.path = self.directory / "Video [abc].mp3"
        app = create_app()
        app.config.update(TESTING=True, OUTPUT_DIR_MP3=temp.name, OUTPUT_DIR_MP4=temp.name)
        self.client = app.test_client()

    def test_music_fields_take_priority_and_keep_cover(self):
        audio = b"audio data"
        self.path.write_bytes(audio)
        cover = ID3()
        cover.add(APIC(mime="image/jpeg", type=3, data=b"image"))
        cover.save(self.path)
        tag_mp3(self.path, {
            "title": "Label - Video title (Official Video)", "channel": "Label",
            "track": "Über Nacht (Live)", "artists": ["Artist", "Guest"],
            "album": "Concert", "album_artist": "Artist", "track_number": 3,
            "release_date": "20230102", "upload_date": "20250202", "disc_number": 2,
            "genres": ["Rock"], "composers": ["Writer"], "description": "Ad",
        })
        tags = ID3(self.path)
        self.assertEqual(tags.version[:2], (2, 3))
        self.assertEqual(str(tags["TIT2"]), "Über Nacht (Live)")
        self.assertEqual(str(tags["TPE1"]), "Artist, Guest")
        self.assertEqual(str(tags["TPE2"]), "Artist")
        self.assertEqual(str(tags["TALB"]), "Concert")
        self.assertEqual(str(tags["TDRC"]), "2023")
        self.assertEqual(str(tags["TRCK"]), "3")
        self.assertEqual(str(tags["TPOS"]), "2")
        self.assertEqual(str(tags["TCON"]), "Rock")
        self.assertEqual(str(tags["TCOM"]), "Writer")
        self.assertEqual(tags.getall("APIC")[0].data, b"image")
        self.assertFalse(tags.getall("COMM"))
        self.assertTrue(self.path.read_bytes().endswith(audio))

    def test_fallbacks_preserve_versions_and_do_not_invent_release_dates(self):
        for title, channel, artist, song in [
            ("A-B – New Day (Club Remix) [Official Music Video] (HD)", "Label", "A-B", "New Day (Club Remix)"),
            ("A - Song (Official Video) ft. B", "Label", "A", "Song ft. B"),
            ("Song (feat. B) [Lyrics]", "A - Topic", "A", "Song (feat. B)"),
            ("Track (Live)", "ArtistVEVO", "Artist", "Track (Live)"),
        ]:
            with self.subTest(title=title):
                self.path.write_bytes(b"audio")
                tag_mp3(self.path, {"title": title, "channel": channel, "upload_date": "20250202"})
                tags = ID3(self.path)
                self.assertEqual(str(tags["TIT2"]), song)
                self.assertEqual(str(tags["TPE1"]), artist)
                self.assertNotIn("TDRC", tags)
                self.assertNotIn("TALB", tags)

    def test_title_first_uploads_and_explicit_music_fields(self):
        for info, artist, song in [
            ({"title": "Beste Leben - 187 (Bonez Mc, Raf Camora) Original Version"},
             "Bonez Mc, Raf Camora", "Beste Leben"),
            ({"title": "Nur Ein Wort – Wir sind Helden", "channel": "Wir sind Helden - Topic"},
             "Wir sind Helden", "Nur Ein Wort"),
            ({"title": "Song - Artist", "artist": "Artist"}, "Artist", "Song"),
            ({"title": "Song - Artist", "track": "Song"}, "Artist", "Song"),
            ({"title": "Artist - Song (A, B) Original Version", "artist": "Artist"},
             "Artist", "Song (A, B) Original Version"),
        ]:
            with self.subTest(info=info):
                self.path.write_bytes(b"audio")
                tag_mp3(self.path, info)
                tags = ID3(self.path)
                self.assertEqual(str(tags["TIT2"]), song)
                self.assertEqual(str(tags["TPE1"]), artist)

    @unittest.skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_real_postprocessing_without_network(self):
        # Exercise the actual yt-dlp hooks and FFmpeg using a generated tone.
        def local_download(ydl, urls):
            stage = Path(ydl.params["paths"]["temp"])
            wav = stage / "Test.wav"
            cover = stage / "Test.jpg"
            subprocess.run([
                "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=0.2",
                "-f", "lavfi", "-i", "color=blue:s=128x72",
                "-map", "0:a", str(wav), "-map", "1:v", "-frames:v", "1", str(cover),
            ], check=True)
            ydl.post_process(str(wav), {
                "id": "test", "title": "Artist - Song [Official Audio]", "ext": "wav",
                "thumbnails": [{"filepath": str(cover), "url": cover.as_uri()}],
            })
            return 0

        with patch.object(YoutubeDL, "download", local_download):
            download_youtube("https://example.com/song", output_dir=self.directory)
        song, = self.directory.iterdir()
        audio = MP3(song)
        self.assertGreater(audio.info.length, 0)
        self.assertEqual(str(audio.tags["TIT2"]), "Song")
        self.assertEqual(str(audio.tags["TPE1"]), "Artist")
        with Image.open(BytesIO(audio.tags.getall("APIC")[0].data)) as cover:
            self.assertEqual(cover.size, (72, 72))

    def test_existing_files_are_read_only_and_untagged_files_stay_accessible(self):
        tags = ID3()
        tags.add(TIT2(text="Title"))
        tags.add(TPE1(text="Artist"))
        tags.save(self.path)
        original = self.path.read_bytes()
        (self.directory / "old.mp3").write_bytes(b"untagged")
        expected = {self.path.name: "Artist – Title"}
        page = self.client.get("/").get_data(as_text=True)
        initial = json.loads(page.split('id="initial-data" type="application/json">')[1].split("</script>")[0])
        stream = self.client.get("/events", buffered=False)
        try:
            event = json.loads(next(stream.response).removeprefix(b"data: "))
        finally:
            stream.close()
        for data in [initial, event, self.client.get("/api/file-list").get_json()]:
            self.assertEqual(data["mp3_files"], [self.path.name, "old.mp3"])
            self.assertEqual(data["mp3_labels"], expected)
        self.assertEqual(self.path.read_bytes(), original)

    def simulate_download(self, entries, progress, **kwargs):
        def download(urls):
            opts = ydl.call_args.args[0]
            stage = Path(opts["paths"]["home"])
            self.assertEqual(stage, Path(opts["paths"]["temp"]))
            for name, title in entries:
                path = stage / name
                path.write_bytes(b"audio")
                opts["postprocessor_hooks"][0]({
                    "status": "finished", "postprocessor": "MoveFiles",
                    "info_dict": {"filepath": str(path), "title": title},
                })
            return 0

        with patch("app.downloader.yt_dlp.YoutubeDL") as ydl:
            ydl.return_value.__enter__.return_value.download.side_effect = download
            download_youtube("https://example.com/song", output_dir=str(self.directory),
                             progress_callback=progress, download_id="job", **kwargs)

    def test_playlist_entries_only_appear_after_tagging(self):
        published = []

        def check_staged(path, info, **kwargs):
            self.assertEqual(self.client.get("/api/file-list").get_json()["mp3_files"], published)
            self.assertEqual(self.client.get("/mp3s/" + str(Path(path).relative_to(self.directory))).status_code, 404)
            response = self.client.get("/download-all/mp3")
            with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
                self.assertEqual(archive.namelist(), published)
            response.close()
            return tag_mp3(path, info, **kwargs)

        def progress(job, data):
            name = Path(data["info_dict"]["filepath"]).name
            published.append(name)
            library = self.client.get("/api/file-list").get_json()
            self.assertEqual(library["mp3_files"], published)
            self.assertEqual(library["mp3_labels"][name], f"A – {data['info_dict']['title'][4:]}")

        with patch("app.downloader.tag_mp3", side_effect=check_staged):
            self.simulate_download([("One.mp3", "A - One"), ("Two.mp3", "A - Two")], progress, playlist=True)
        self.assertEqual(published, ["A - One.mp3", "A - Two.mp3"])

    def test_duplicate_downloads_are_distinct_and_not_overwritten(self):
        original = self.directory / "Artist - Song.mp3"
        original.write_bytes(b"old")
        self.simulate_download([("1.mp3", "Artist - Song"), ("2.mp3", "Artist - Song")],
                               Mock(), playlist=True)
        self.assertEqual(original.read_bytes(), b"old")
        for number in (2, 3):
            self.assertEqual(str(ID3(self.directory / f"Artist - Song ({number}).mp3")["TIT2"]), "Song")

    def test_tagging_failure_keeps_previous_copy_and_does_not_count_song(self):
        self.path.write_bytes(b"original")
        progress = Mock()
        with patch("app.downloader.tag_mp3", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.simulate_download([(self.path.name, "Song")], progress)
        progress.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), b"original")

    def test_cancellation_during_tagging_does_not_publish(self):
        progress = Mock()
        with patch("app.downloader.tag_mp3", side_effect=lambda *_, **kw: cancel_download("job")):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                self.simulate_download([(self.path.name, "Song")], progress)
        progress.assert_not_called()
        self.assertEqual(list(self.directory.iterdir()), [])
