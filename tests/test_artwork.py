import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from mutagen.id3 import APIC, ID3, TIT2
from PIL import Image

from app import create_app
from app.artwork import square_covers


def png(size):
    image = Image.new("RGBA", size)
    for x in range(image.width):
        for y in range(image.height):
            image.putpixel((x, y), (x, y, 42, 128))
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


class ArtworkTests(unittest.TestCase):
    def test_center_crop_without_stretching(self):
        for size, offset in [((16, 9), (3, 0)), ((9, 16), (0, 3))]:
            with self.subTest(size=size):
                tags = ID3()
                tags.add(APIC(mime="image/png", type=3, data=png(size)))
                square_covers(tags)
                picture, = tags.getall("APIC")
                with Image.open(BytesIO(picture.data)) as cover:
                    self.assertEqual(cover.size, (9, 9))
                    self.assertEqual(cover.getpixel((0, 0)), (*offset, 42, 128))
                    self.assertEqual(cover.getpixel((8, 8)), (offset[0]+8, offset[1]+8, 42, 128))
                self.assertEqual(square_covers(tags), [])

    def test_square_and_noncover_pictures_are_untouched(self):
        tags = ID3()
        self.assertEqual(square_covers(tags), [])
        front, back = png((7, 7)), png((16, 9))
        tags.add(APIC(mime="image/png", type=3, desc="front", data=front))
        tags.add(APIC(mime="image/png", type=4, desc="back", data=back))
        self.assertEqual(square_covers(tags), [])
        self.assertEqual(tags["APIC:front"].data, front)
        self.assertEqual(tags["APIC:back"].data, back)

    def test_cover_only_cleanup_is_previewed_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app()
            app.config.update(TESTING=True, OUTPUT_DIR_MP3=directory, OUTPUT_DIR_MP4=directory)
            client = app.test_client()
            path = Path(directory) / "Song.mp3"
            path.write_bytes(b"audio")
            tags = ID3()
            tags.add(TIT2(text="Song"))
            tags.add(APIC(mime="image/png", type=0, data=png((16, 9))))
            tags.save(path)
            before = path.read_bytes()
            item, = client.get("/api/cleanup").get_json()["changes"]
            self.assertEqual(item["crops"], [{"width": 16, "height": 9, "side": 9}])
            self.assertEqual(path.read_bytes(), before)
            result = client.post("/api/mp3/Song.mp3", json=dict(fields={}, revision=item["revision"]))
            self.assertTrue(result.get_json()["success"])
            self.assertEqual(client.get("/api/cleanup").get_json()["changes"], [])
            self.assertTrue(path.read_bytes().endswith(b"audio"))
            with Image.open(BytesIO(ID3(path).getall("APIC")[0].data)) as cover:
                self.assertEqual(cover.size, (9, 9))
