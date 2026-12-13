import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import quote

from mutagen.id3 import APIC, ID3, TIT2, TPE1, TXXX

from app import create_app
from app.metadata import tag_mp3, safe_filename

RAW = 'Pashanim, Yasin - GG&CC [Full Leak] / Telegram @M10Leakz'
CLEAN = 'Pashanim, Yasin - GG&CC.mp3'


class EditorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.path = self.directory / (RAW.replace('/', '⧸') + ' [z3dNeja1Jq4].mp3')
        self.path.write_bytes(b'original audio')
        tags = ID3()
        tags.add(TIT2(text=RAW.split(' - ')[1]))
        tags.add(TPE1(text='Pashanim, Yasin'))
        tags.add(APIC(mime='image/png', data=b'cover', type=3))
        tags.add(TXXX(desc='custom', text='keep'))
        tags.save(self.path, v2_version=3)
        app = create_app()
        app.config.update(TESTING=True, OUTPUT_DIR_MP3=temp.name, OUTPUT_DIR_MP4=temp.name)
        self.client = app.test_client()
        self.url = '/api/mp3/' + quote(self.path.name)

    def test_new_and_existing_song_use_the_same_cleanup(self):
        original = self.path.read_bytes()
        preview, = self.client.get('/api/cleanup').get_json()['changes']
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(preview['proposed'], CLEAN)
        self.assertEqual(preview['cleaned']['title'], 'GG&CC')
        result = self.client.post(self.url, json=dict(fields=preview['cleaned'], revision=preview['revision']))
        self.assertEqual(result.get_json()['name'], CLEAN)
        self.assertFalse(self.path.exists())
        saved = self.directory / CLEAN
        tags = ID3(saved)
        self.assertEqual(str(tags['TIT2']), 'GG&CC')
        self.assertEqual(tags.getall('APIC')[0].data, b'cover')
        self.assertEqual(str(tags['TXXX:custom']), 'keep')
        self.assertTrue(saved.read_bytes().endswith(b'original audio'))
        self.assertEqual(self.client.get('/api/cleanup').get_json()['changes'], [])
        self.assertEqual(tag_mp3(saved, {'title': RAW}), CLEAN)
        self.assertEqual(self.client.get('/api/file-list').get_json()['mp3_labels'][CLEAN],
                         'Pashanim, Yasin – GG&CC')

    def test_manual_edit_and_collision(self):
        revision = self.client.get(self.url).get_json()['revision']
        (self.directory / 'Music.mp3').write_bytes(b'other')
        fields = dict(artist='Artist', title='New', year='2002', album='Record', track='1/2', genre='Soul')
        response = self.client.post(self.url, json=dict(fields=fields, revision=revision, filename='Music.mp3'))
        self.assertEqual(response.get_json()['name'], 'Music (2).mp3')
        self.assertEqual((self.directory / 'Music.mp3').read_bytes(), b'other')
        saved = self.client.get('/api/mp3/Music%20(2).mp3').get_json()
        for key, value in fields.items():
            self.assertEqual(saved['fields'][key], value)

    def test_no_lost_updates_and_no_partial_edits(self):
        revision = self.client.get(self.url).get_json()['revision']
        original = self.path.read_bytes()
        for fields in [dict(year='xx'), dict(title=' '), dict(track='-1'), dict(extra='oops')]:
            self.assertEqual(self.client.post(self.url, json=dict(revision=revision, fields=fields)).status_code, 400)
        with patch('mutagen.id3.ID3.save', side_effect=OSError()):
            self.assertEqual(self.client.post(self.url, json=dict(revision=revision, fields={'title':'New'})).status_code, 500)
        self.assertEqual(original, self.path.read_bytes())
        self.path.write_bytes(original + b'new')
        self.assertEqual(self.client.post(self.url, json=dict(revision=revision, fields={'title':'New'})).status_code, 409)
        self.assertEqual(self.path.read_bytes(), original + b'new')

    def test_only_regular_mp3s_can_be_edited(self):
        (self.directory / 'other.mp3').symlink_to(self.path)
        for url in ('/api/mp3/other.mp3', '/api/mp3/../other.mp3', '/api/mp3/movie.mp4'):
            self.assertEqual(self.client.get(url).status_code, 404)
        item = self.client.get(self.url).get_json()
        for filename in ['../out.mp3', r'..\out.mp3']:
            self.assertEqual(self.client.post(self.url, json=dict(item, filename=filename)).status_code, 400)
        self.assertLessEqual(len(safe_filename('🎵' * 255).encode()), 255)
        self.assertEqual(safe_filename('CON'), '_CON.mp3')

    def test_unlabeled_file_and_versions(self):
        raw = self.directory / 'A - Music (Acoustic) [Unreleased] [AbCDeFgh123].mp3'
        raw.write_bytes(b'audio')
        cleaned = self.client.get('/api/mp3/' + quote(raw.name)).get_json()['cleaned']
        self.assertEqual(cleaned['title'], 'Music (Acoustic)')
        self.assertEqual(cleaned['artist'], 'A')
        for label in ('(Remix)', '(Live)', '(feat. B)', 'ft. @Guest'):
            self.assertEqual(tag_mp3(raw, {'title': f'A - Music {label}', 'track': 'Music', 'artist': 'A'}),
                             f'A - Music {label}.mp3')
            self.assertEqual(tag_mp3(raw, {'title': f'A - Music {label} | t.me/ads'}),
                             f'A - Music {label}.mp3')
