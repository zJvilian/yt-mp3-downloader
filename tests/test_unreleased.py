import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mutagen.id3 import ID3, APIC

from app import create_app
from app.metadata import tag_mp3
from app.unreleased import identify


class UnreleasedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.path = self.directory / 'Song.mp3'
        self.path.write_bytes(b'audio')
        self.recording = {
            'id': 'eba0d4c8-30e4-4d49-9568-26fa2edd449d', 'title': 'GG&CC', 'length': 185100,
            'artist-credit': [
                {'name': 'Pashanim', 'artist': {'name': 'Pashanim', 'aliases': [{'name': 'Pasha'}]}},
                {'name': 'Yasin'},
            ]
        }
        self.row = {'artistName': 'Pashanim & Yasin', 'trackName': 'GG&CC', 'duration': 185}
        app = create_app()
        app.config.update(TESTING=True, OUTPUT_DIR_MP3=temp.name, OUTPUT_DIR_MP4=temp.name)
        self.client = app.test_client()

    @patch('app.unreleased._fetch')
    @patch('app.unreleased._musicbrainz')
    def test_standalone_credits_alias_and_collaboration(self, mb, fetch):
        mb.side_effect = [{'recordings': [self.recording]}, {'genres': [{'name': 'hip hop', 'count': 2}]}]
        fetch.return_value = json.dumps([self.row]).encode()
        found = identify('Pasha', 'gg&cc (feat. Yasin)', 185)
        self.assertEqual(found['fields'], dict(title='GG&CC', artist='Pashanim, Yasin', genre='hip hop'))
        self.assertEqual(found['sources'], ['MusicBrainz', 'LRCLIB'])
        self.assertNotIn('status:official', mb.call_args_list[0].kwargs['query'])
        self.assertIn('artist_name=Pashanim', fetch.call_args.args[0])

    @patch('app.unreleased._fetch', return_value=b'[]')
    @patch('app.unreleased._musicbrainz')
    def test_bootlegs_and_promos_do_not_supply_release_tags(self, mb, fetch):
        for status in ('Bootleg', 'Promotion'):
            song = dict(self.recording, releases=[dict(status=status, title='Fake album')])
            mb.side_effect = [{'recordings': [song]}, {'genres': []}]
            tag_mp3(self.path, {'title': 'Pashanim x Yasin - gg&cc [Full Leak]', 'duration': 186},
                    lookup=True, unreleased=True, group_unreleased=True)
            tags = ID3(self.path)
            self.assertEqual(str(tags['TIT2']), 'GG&CC')
            self.assertEqual(str(tags['TPE1']), 'Pashanim, Yasin')
            self.assertEqual(str(tags['TALB']), 'Unreleased')
            self.assertNotIn('TDRC', tags)

    @patch('app.unreleased._fetch', return_value=b'[]')
    @patch('app.unreleased._musicbrainz')
    def test_uncertain_matches_leave_title_and_artist_alone(self, mb, fetch):
        for other in (dict(length=190000), dict(video=True), dict(title='GG&CC (Live)'),
                      dict(disambiguation='remix'), dict(releases=[dict(status='Official')]),
                      {'artist-credit': [{'name': 'Pashanim'}]}):
            mb.return_value = {'recordings': [dict(self.recording, **other)]}
            self.assertFalse(identify('Pashanim x Yasin', 'GG&CC', 185))
        mb.return_value = {'recordings': [self.recording, dict(self.recording, id='other')]}
        self.assertFalse(identify('Pashanim x Yasin', 'GG&CC', 185))
        mb.side_effect = [{'recordings': [self.recording]}, {'genres': []}]
        self.assertFalse(identify('Pasha x Yasin', 'GG&CC', 185))

    @patch('app.unreleased._fetch')
    @patch('app.unreleased._musicbrainz', side_effect=TimeoutError)
    def test_secondary_source_and_offline_fallback(self, mb, fetch):
        fetch.return_value = json.dumps([self.row]).encode()
        match = identify('Pashanim, Yasin', 'gg&cc', 185)
        self.assertEqual(match['sources'], ['LRCLIB'])
        self.assertEqual(match['fields']['title'], 'GG&CC')
        fetch.side_effect = TimeoutError
        tags = ID3()
        tags.add(APIC(type=3, mime='image/png', data=b'thumbnail'))
        tags.save(self.path)
        info = dict(title='Pashanim, Yasin - GG&CC [Full Leak] / Telegram @M10Leakz',
                    duration=185, album='Keep')
        self.assertEqual(tag_mp3(self.path, info, unreleased=True, group_unreleased=True),
                         'Pashanim, Yasin - GG&CC.mp3')
        tags = ID3(self.path)
        self.assertEqual(str(tags['TALB']), 'Keep')
        self.assertEqual(tags.getall('APIC')[0].data, b'thumbnail')

    @patch('app.editor.duration', return_value=185)
    @patch('app.editor.identify', return_value={'fields': {'title': 'Song'}, 'sources': ['LRCLIB']})
    def test_editor_lookup_only_previews(self, search, length):
        url = '/api/mp3/Song.mp3'
        revision = self.client.get(url).get_json()['revision']
        data = dict(action='lookup', revision=revision, artist='Artist', title='Song [Full Leak]')
        result = self.client.post(url, json=data)
        self.assertEqual(result.get_json()['sources'], ['LRCLIB'])
        search.assert_called_once_with('Artist', 'Song', 185)
        self.assertEqual(self.path.read_bytes(), b'audio')
        self.assertEqual(self.client.post(url, json=dict(data, revision='stale')).status_code, 409)
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_download_switches_are_forwarded(self):
        with patch('app.routes.threading.Thread') as thread, patch('app.routes.download_youtube') as download:
            self.client.post('/', data={'url': 'https://example.com/song', 'unreleased': 'on',
                                        'group_unreleased': 'on'})
            thread.call_args.kwargs['target']()
        self.assertTrue(download.call_args.kwargs['unreleased'])
        self.assertTrue(download.call_args.kwargs['group_unreleased'])
