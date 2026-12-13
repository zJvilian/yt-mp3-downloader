import io
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from mutagen.id3 import ID3

from app import create_app
from app.metadata import tag_mp3


class CorrectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        app = create_app()
        app.config.update(TESTING=True, OUTPUT_DIR_MP3=temp.name, OUTPUT_DIR_MP4=temp.name)
        self.client = app.test_client()
        self.path = self.directory / 'song.mp3'
        self.path.write_bytes(b'audio')
        self.info = dict(title='A - Song', genre='Wrong')
        tag_mp3(self.path, self.info)

    def edit(self, path, changes, remember=True):
        url = '/api/mp3/' + quote(path.name)
        revision = self.client.get(url).get_json()['revision']
        result = self.client.post(url, json=dict(revision=revision, fields=changes, remember=remember))
        self.assertEqual(result.status_code, 200)
        self.assertIsNone(result.get_json()['warning'])
        return self.directory / result.get_json()['name']

    @patch('app.metadata.identify', return_value={'fields': {'title': 'Online', 'genre': 'Rock'}})
    def test_remember_across_rename_repeated_edits_clear_and_download(self, lookup):
        renamed = self.edit(self.path, {'artist': 'New', 'title': 'Correct', 'genre': ''})
        self.edit(renamed, {'year': '2025'})
        self.client.post('/clear')
        self.path.write_bytes(b'audio' + b'TAG' + bytes(125))
        name = tag_mp3(self.path, self.info, library=self.directory, unreleased=True)
        self.assertEqual(name, 'New - Correct.mp3')
        tags = ID3(self.path)
        self.assertEqual(str(tags['TPE2']), 'New')
        self.assertEqual(str(tags['TDRC']), '2025')
        self.assertNotIn('TCON', tags)

    @patch('app.corrections.duration', return_value=185)
    def test_different_encoding_requires_unique_artist_title_duration(self, duration):
        self.edit(self.path, {'title': 'Better'})
        self.path.write_bytes(b'different encoding')
        duration.return_value = 186
        self.assertEqual(tag_mp3(self.path, self.info, library=self.directory), 'A - Better.mp3')
        duration.return_value = 198
        self.assertEqual(tag_mp3(self.path, self.info, library=self.directory), 'A - Song.mp3')
        duration.return_value = 185
        self.assertEqual(tag_mp3(self.path, dict(title='B - Song'), library=self.directory), 'B - Song.mp3')

    @unittest.skipUnless(shutil.which('ffmpeg'), 'requires FFmpeg')
    def test_remember_across_real_mp3_encodings_and_app_restart(self):
        def generate(rate):
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-f', 'lavfi',
                            '-i', 'sine=duration=3', '-b:a', rate, str(self.path)], check=True)

        generate('128k')
        tag_mp3(self.path, self.info)
        self.edit(self.path, {'artist': 'New', 'title': 'Better'})
        generate('192k')
        app = create_app()
        app.config.update(TESTING=True, OUTPUT_DIR_MP3=str(self.directory))
        name = tag_mp3(self.path, self.info, library=app.config['OUTPUT_DIR_MP3'])
        self.assertEqual(name, 'New - Better.mp3')
        details = app.test_client().get('/api/mp3/song.mp3').get_json()
        self.assertEqual(details['fields']['title'], 'Better')

    def test_no_database_for_unchecked_or_bulk_edits(self):
        self.edit(self.path, {'title': 'Local only'}, remember=False)
        self.assertFalse((self.directory / '.metadata').exists())

    def test_database_survives_clear_and_stays_out_of_media_routes(self):
        self.edit(self.path, {'genre': 'Rap'})
        database = self.directory / '.metadata' / 'corrections.sqlite3'
        self.assertTrue(database.exists())
        self.assertEqual(self.client.get('/mp3s/.metadata/corrections.sqlite3').status_code, 404)
        self.assertEqual(self.client.post('/delete/mp3/.metadata/corrections.sqlite3').status_code, 400)
        response = self.client.get('/download-all/mp3')
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(archive.namelist(), ['A - Song.mp3'])
        response.close()
        self.client.post('/clear')
        self.assertTrue(database.exists())
