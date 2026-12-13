import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from mutagen.id3 import APIC, ID3
from PIL import Image

from app.catalog import _musicbrainz
from app.metadata import tag_mp3


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "song.mp3"
        self.path.write_bytes(b"audio")
        tags = ID3()
        tags.add(APIC(mime="image/png", type=3, data=b"thumbnail"))
        tags.save(self.path)
        self.info = {"artist": "Artist", "title": "Song", "duration": 200}
        self.recording = {
            "id": "recording", "title": "Song", "artist-credit": [{"name": "Artist"}],
            "length": 201000, "first-release-date": "2003-02-01",
            "releases": [{
                "title": "Album", "status": "Official", "artist-credit": [{"name": "Artist"}],
                "release-group": {"primary-type": "Album", "id": "2692e21b-0616-41d9-a12b-f645c150584b"},
            }],
        }

    @patch("app.catalog._fetch")
    def test_lookup_is_opt_in_and_failures_keep_the_local_cover(self, fetch):
        tag_mp3(self.path, self.info)
        fetch.assert_not_called()
        fetch.side_effect = TimeoutError()
        tag_mp3(self.path, self.info, lookup=True)
        self.assertEqual(fetch.call_count, 1)
        tags = ID3(self.path)
        self.assertEqual(tags.getall("APIC")[0].data, b"thumbnail")
        self.assertNotIn("TALB", tags)

    @patch("app.catalog._musicbrainz")
    def test_wrong_version_duration_or_ambiguous_result_is_ignored(self, lookup):
        for changes in ({"length": 260000}, {"title": "Song (Remix)"}, {"disambiguation": "live"},
                        {"artist-credit": [{"name": "Other"}]}, {"releases": []}):
            lookup.return_value = {"recordings": [dict(self.recording, **changes)]}
            tag_mp3(self.path, self.info, lookup=True)
            self.assertNotIn("TALB", ID3(self.path))
        lookup.return_value = {"recordings": [self.recording, dict(self.recording, id="second")]}
        tag_mp3(self.path, self.info, lookup=True)
        self.assertNotIn("TALB", ID3(self.path))

    @patch("app.catalog._fetch")
    @patch("app.catalog._musicbrainz")
    def test_lookup_enriches_and_preserves_known_fields(self, lookup, fetch):
        jpeg = BytesIO()
        Image.new("RGB", (81, 120), "red").save(jpeg, "JPEG")
        fetch.return_value = jpeg.getvalue()
        lookup.side_effect = [{"recordings": [self.recording]}, {"genres": [{"name": "Pop", "count": 3}]}]
        tag_mp3(self.path, dict(self.info, release_year=2002), lookup=True)
        tags = ID3(self.path)
        self.assertEqual(str(tags["TALB"]), "Album")
        self.assertEqual(str(tags["TDRC"]), "2002")
        self.assertEqual(str(tags["TCON"]), "Pop")
        cover, = tags.getall("APIC")
        self.assertEqual(cover.mime, "image/jpeg")
        with Image.open(BytesIO(cover.data)) as square:
            self.assertEqual(square.size, (81, 81))

    @patch("app.catalog._fetch", return_value=b"\xff\xd8\xffbroken\xff\xd9")
    @patch("app.catalog._musicbrainz")
    def test_bad_catalog_image_keeps_original_thumbnail(self, lookup, fetch):
        lookup.side_effect = [{"recordings": [self.recording]}, {"genres": []}]
        tag_mp3(self.path, self.info, lookup=True)
        self.assertEqual(ID3(self.path).getall("APIC")[0].data, b"thumbnail")

    @patch("app.catalog.time.sleep")
    @patch("app.catalog._fetch")
    def test_short_busy_response_gets_one_retry(self, fetch, sleep):
        fetch.side_effect = [HTTPError("test", 503, "Busy", {"Retry-After": "1"}, None),
                             b'{"recordings":[]}']
        self.assertEqual(_musicbrainz("recording/", query="test"), {"recordings": []})
        self.assertEqual(fetch.call_count, 2)
        sleep.assert_any_call(1)
