import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from relay import match, track_id, transfer, read_rows, history

LINK = 'https://music.apple.com/cn/album/test/1?i=22'
ROW = dict(Title='Paper Moons', Artist='Example Quartet',
           Playlist='Demo Mix', Status='approved', URL=LINK)
HTML = f'<a href="{LINK}" aria-label="Paper Moons · 歌曲 · Example Quartet"></a>'


class Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / 'records'
        self.web = Mock()

    def test_csv(self):
        self.assertEqual(list(read_rows('example.csv'))[1]['Title'], 'North, Then West')

    def test_invalid_links(self):
        for url in ['http://music.apple.com/cn/album/a/1?i=1',
                    LINK.replace('.com', '.com.example.org'), LINK + '&i=3',
                    LINK.split('?')[0], 'file:///tmp/a']:
            self.assertIsNone(track_id(url))

    def test_distinct_recordings(self):
        self.assertEqual(match(ROW, HTML * 2), ('candidate', LINK))
        self.assertEqual(match(ROW, HTML + HTML.replace('i=22', 'i=23')), ('ambiguous', ''))

    def test_artist_and_version(self):
        for k in ['Artist', 'Title']:
            self.assertEqual(match(dict(ROW, **{k: ROW[k] + ' Live'}), HTML)[0], 'review')

    def test_preview_only(self):
        self.assertEqual(transfer(self.web, dict(ROW, Status='candidate'), self.log), 'skipped')
        self.assertFalse(self.web.mock_calls)

    def test_existing(self):
        self.web.contains.return_value = True
        self.assertEqual(transfer(self.web, ROW, self.log), 'already present')
        self.web.submit.assert_not_called()

    @patch('relay.time.sleep')
    def test_resume(self, sleep):
        self.web.contains.side_effect = [False, False, True]
        self.assertEqual(transfer(self.web, ROW, self.log), 'verified')
        self.assertEqual(transfer(self.web, ROW, self.log), 'already verified')
        self.web.submit.assert_called_once()

    def test_crash_after_submit(self):
        self.web.contains.return_value = False
        self.web.submit.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            transfer(self.web, ROW, self.log)
        self.assertEqual(transfer(self.web, ROW, self.log), 'pending')
        self.web.submit.assert_called_once()
        self.web.contains.return_value = True
        transfer(self.web, ROW, self.log)
        self.assertEqual(history(self.log)[('Demo Mix', '22')], 'verified')

    def test_prepare_failure(self):
        self.web.contains.return_value = False
        self.web.prepare.side_effect = RuntimeError
        with self.assertRaises(RuntimeError):
            transfer(self.web, ROW, self.log)
        self.assertFalse(self.log.exists())

    @patch('relay.time.sleep')
    @patch('relay.urlopen')
    def test_read_retry(self, opener, sleep):
        from relay import fetch
        opener.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            fetch('https://example.invalid')
        self.assertEqual(opener.call_count, 3)

    def test_guest_credit(self):
        row = dict(ROW, Artist='Example Quartet, Guest')
        for name, artist in [('Paper Moons (feat. Guest)', 'Example Quartet'),
                             ('Paper Moons', 'Example Quartet & Guest')]:
            html = HTML.replace('Paper Moons', name).replace('Example Quartet', artist)
            self.assertEqual(match(row, html), ('candidate', LINK))
            self.assertEqual(row['AppleTitle'], name)
            self.assertEqual(row['AppleArtist'], artist)
        self.assertEqual(match(row, HTML)[0], 'review')

    def test_version_punctuation(self):
        html = HTML.replace('Paper Moons', 'Paper Moons - Film Edit.')
        self.assertEqual(match(dict(ROW, Title='Paper Moons (Film Edit)'), html)[0], 'candidate')
        self.assertEqual(match(ROW, html)[0], 'review')

    def test_menu_uses_accessible_button_not_repeated_text(self):
        from relay import AppleWeb
        page = Mock()
        web = AppleWeb(page)
        page.locator.return_value.locator.return_value.filter.return_value.get_by_role.return_value.count.return_value = 1
        web.prepare(ROW, '22')
        page.get_by_role.assert_any_call('button', name='添加到歌单', exact=True)
        page.get_by_text.assert_not_called()
        page.get_by_role.return_value.click.assert_called_once()
        web.choice.first.click.assert_not_called()

    def test_split_artist_credits(self):
        from relay import compare_track
        row = dict(ROW, Artist='Example Quartet & Guest')
        self.assertEqual(compare_track(row, '', 'Paper Moons\nExample Quartet\n&\nGuest'), 'same')
        self.assertEqual(compare_track(row, 'Paper Moons、Example Quartet、Guest', ''), 'same')
        self.assertEqual(compare_track(row, 'Paper Moons、Guest', ''), 'conflict')
        self.assertEqual(compare_track(row, '', 'Paper Moons\nGuest'), 'conflict')
        self.assertEqual(compare_track(row, '', 'Paper Moons (Live)\nGuest'), 'other')

    def test_search_fallback_checks_artist_and_recording(self):
        from relay import AppleWeb, label_matches
        self.assertTrue(label_matches(ROW, 'Paper Moons · 歌曲 · Example Quartet'))
        self.assertFalse(label_matches(ROW, 'Paper Moons · 歌曲 · Other'))
        self.assertFalse(label_matches(ROW, 'Paper Moons (Live) · 歌曲 · Example Quartet'))
        page = Mock()
        links = page.locator.return_value
        links.count.return_value = 1
        links.nth.return_value.get_attribute.return_value = LINK
        with self.assertRaises(RuntimeError):
            AppleWeb(page).search_result(ROW, '23')

    def test_unavailable_recording_does_not_mark_pending(self):
        from relay import RecordingUnavailable
        self.web.contains.return_value = False
        self.web.prepare.side_effect = RecordingUnavailable()
        self.assertEqual(transfer(self.web, ROW, self.log), 'review recording')
        self.web.submit.assert_not_called()
        self.assertFalse(self.log.exists())

    def test_explicit_badge_is_not_an_artist(self):
        from relay import compare_track
        self.assertEqual(compare_track(ROW, '儿童不宜、Paper Moons、Example Quartet', ''), 'same')
        self.assertEqual(compare_track(ROW, '儿童不宜、Paper Moons、Other', ''), 'conflict')

    @patch('relay.fetch', return_value=HTML)
    def test_release_confirmation(self, fetch):
        from relay import confirmed_release
        row = dict(ROW, Search='https://music.apple.com/cn/search?term=example')
        self.assertTrue(confirmed_release(row))
        self.assertFalse(confirmed_release(dict(row, URL=LINK + '1')))
        self.assertFalse(confirmed_release(dict(row, Artist='Other')))
        self.assertFalse(confirmed_release(dict(row, Search='https://example.invalid')))
        self.assertEqual(fetch.call_count, 3)

    def test_favorite_checks_persistence(self):
        from relay import AppleWeb
        page = Mock()
        song = page.get_by_role.return_value.filter.return_value
        song.count.return_value = 1
        play, add, remove = Mock(), Mock(), Mock()
        play.count.return_value = 1
        song.get_by_role.side_effect = [play, add, remove]
        add.count.return_value = 1
        remove.count.return_value = 0
        self.assertEqual(AppleWeb(page).favorite(ROW, '22'), 'pending sync')
        page.reload.assert_called_once()
        add.click.assert_called_once()
        remove.click.assert_not_called()

    def test_favorite_never_unfavorites(self):
        from relay import AppleWeb
        page = Mock()
        song = page.get_by_role.return_value.filter.return_value
        song.count.return_value = 1
        play, add, remove = Mock(), Mock(), Mock()
        play.count.return_value = 1
        song.get_by_role.side_effect = [play, add, remove]
        remove.count.return_value = 1
        self.assertEqual(AppleWeb(page).favorite(ROW, '22'), 'already favorite')
        add.click.assert_not_called()
        remove.click.assert_not_called()

    def test_favorite_rejects_ambiguous_song(self):
        from relay import AppleWeb
        page = Mock()
        page.get_by_role.return_value.filter.return_value.count.return_value = 2
        self.assertEqual(AppleWeb(page).favorite(ROW, '22'), 'review recording')
        page.get_by_role.return_value.click.assert_not_called()

    def test_credit_variants(self):
        from relay import recording_key
        song = recording_key("Don’t Go (ft. B & C)", "A, B")
        self.assertEqual(song, recording_key("Don't Go", "A, C, B"))
        self.assertNotEqual(song, recording_key("Don't Go", "B, A, C"))
        self.assertNotEqual(song, recording_key("Don't Go", "A, B"))

    def test_local_album_and_duration(self):
        from relay import local_recording
        src = ("Sky", "River", "Blue", 121)
        target = ("Sky", "Rio", "Gold", 123)
        self.assertFalse(local_recording(src, target))
        self.assertTrue(local_recording(src, target, {"rio": "river"}))
        self.assertFalse(local_recording(src, ("Sky", "River", "Live", 121)))
        self.assertFalse(local_recording(src, ("Sky", "River", "Blue", 126)))

    def test_opt_in_aliases(self):
        from relay import load_aliases
        self.log.write_text('{"Echo": "Example Quartet"}')
        row = dict(ROW, Artist='Echo')
        self.assertEqual(match(row, HTML)[0], 'review')
        self.assertEqual(match(row, HTML, load_aliases(self.log))[0], 'candidate')
        self.log.write_text('{"A":"B","B":"C"}')
        with self.assertRaises(ValueError):
            load_aliases(self.log)

    def test_submission_uses_strict_menu_locator(self):
        from relay import AppleWeb
        web = AppleWeb(Mock())
        web.choice = Mock()
        web.submit()
        web.choice.click.assert_called_once()
        web.choice.first.click.assert_not_called()

    def test_repeated_destination_stops_before_click(self):
        from relay import AppleWeb, RecordingUnavailable
        page = Mock()
        choice = page.locator.return_value.locator.return_value.filter.return_value.get_by_role.return_value
        choice.count.return_value = 2
        with self.assertRaises(RecordingUnavailable):
            AppleWeb(page).prepare(ROW, '22')
        choice.click.assert_not_called()

    def test_guest_before_version(self):
        from relay import recording_key
        actual = recording_key("Example (feat. Echo) [Radio Edit]", "O’Example")
        self.assertEqual(actual, recording_key("Example (Radio Edit)", "O'Example, Echo"))
        self.assertNotEqual(actual, recording_key("Example", "O'Example, Echo"))
        self.assertNotEqual(actual, recording_key("Example (Live)", "O'Example, Echo"))

    def test_movement_requires_matching_id_and_credit(self):
        from relay import movement_matches
        song = Mock()
        song.count.return_value = 1
        song.get_by_role.return_value.count.return_value = 1
        row = dict(ROW, Title='Suite in C: IV. Finale')
        self.assertTrue(movement_matches(song, row, '22'))
        song.get_by_role.assert_called_once_with('button', name='播放Example Quartet的《IV. Finale》', exact=True)
        self.assertFalse(movement_matches(song, row, '23'))
        self.assertFalse(movement_matches(song, dict(ROW, Title='Song: Remix'), '22'))
        song.get_by_role.return_value.count.return_value = 0
        self.assertFalse(movement_matches(song, row, '22'))

    def test_destination_scoped_to_full_list(self):
        from relay import AppleWeb
        page = Mock()
        menu = page.locator.return_value
        groups = menu.locator.return_value
        full_list = groups.filter.return_value
        full_list.get_by_role.return_value.count.return_value = 1
        web = AppleWeb(page)
        web.prepare(ROW, '22')
        menu.locator.assert_called_with('ul > div')
        pattern = groups.filter.call_args.kwargs['has_text']
        self.assertTrue(pattern.search('所有播放列表 Demo Mix'))
        self.assertFalse(pattern.search('最近播放 Demo Mix'))
        full_list.get_by_role.assert_called_once_with('button', name=ROW['Playlist'], exact=True)

class RegionTests(unittest.TestCase):
    def compare(self, links, duration=200000):
        from regions import compare
        def song(i, country):
            return dict(trackId=i, artistId=8, trackName="Sky (feat. Echo)", artistName="River",
                        trackTimeMillis=duration, trackViewUrl=f"https://music.apple.com/{country}/album/1?i={i}")
        def query(action, country, **kw):
            if country != 'cn':
                return [song(5, country)]
            return [song(*link) for link in links] if kw.get('id') == '8' else []
        return compare(dict(Title='Sky', Artist='Echo, River', Seconds='200', Playlist='Demo',
                            Status='approved', URL='untrusted'), query)

    def test_foreign_cannot_be_approved(self):
        r = self.compare([(5, 'us')])
        self.assertEqual((r['Status'], r['URL']), ('review', ''))
        self.assertIn('/us/song/5', r['Foreign'])

    def test_alternate_release(self):
        r = self.compare([(9, 'cn')])
        self.assertEqual((r['Status'], r['Evidence']), ('candidate', 'metadata'))

    def test_exact_id(self):
        self.assertEqual(self.compare([(5, 'cn')])['Evidence'], 'same ID')

    def test_multiple_ids(self):
        self.assertEqual(self.compare([(5, 'cn'), (9, 'cn')])['Status'], 'ambiguous')

    def test_wrong_duration(self):
        self.assertEqual(self.compare([(5, 'cn')], 205000)['Evidence'], 'no match')
