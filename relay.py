"""Local CSV -> Apple Music web playlist helper. No developer token required."""
import argparse
import csv
import html.parser
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, urlsplit, parse_qs
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

BASE = 'https://music.apple.com'
HOME = Path.home() / '.playlist-relay'
FIELDS = ['Title', 'Artist', 'Album', 'Playlist', 'Status', 'URL', 'Search', 'AppleTitle', 'AppleArtist']


def norm(value):
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


def track_id(link):
    url = urlsplit(link)
    if url.scheme != 'https' or url.netloc != 'music.apple.com':
        return None
    if re.fullmatch(r'/cn/album/(?:[^/]+/)?[0-9]+', url.path):
        ids = parse_qs(url.query).get('i', [])
        if len(ids) == 1 and re.fullmatch('[0-9]+', ids[0]):
            return ids[0]
    return None


class Results(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.items = {}

    def handle_starttag(self, tag, attrs):
        if tag != 'a':
            return
        attrs = dict(attrs)
        label = attrs.get('aria-label') or ''
        link = attrs.get('href') or ''
        parts = re.split(r'\s*·\s*(?:歌曲|Song)\s*·\s*', label)
        sid = track_id(link)
        if sid and len(parts) == 2:
            self.items[sid] = (*parts, link)


def identity(title, artist):
    # Keep version words and artist order. Never silently drop a guest credit.
    title, artist = norm(title), norm(artist)
    guest = re.search(r'\s*[(\[]feat\.?\s+([^\])]+)[\])]$', title)
    if guest:
        artist += ', ' + guest[1]
        title = title[:guest.start()]
    title = re.sub(r'[()\[\].\s–—-]+', ' ', title).strip()
    return title, tuple(re.split(r',\s+|\s+&\s+|、', artist))


def recording_key(title, artist, aliases=None):
    """Keep the lead artist and version. Compare named guests as a set."""
    title = norm(title).replace("’", "'")
    artist = norm(artist).replace("’", "'")
    # Preserve any version or soundtrack label after a featured credit.
    guests = re.search(r'\s*[(\[](?:ft|feat|featuring)\.?\s+([^\])]+)[\])](?=\s*(?:$|[\[(]))', title)
    if guests:
        artist += ', ' + guests[1]
        title = title[:guests.start()] + ' ' + title[guests.end():]
    title, artists = identity(title, artist)
    credits = [(aliases or {}).get(a, a) for a in artists]
    return title, credits[0], tuple(sorted(set(credits[1:]) - {credits[0]}))


def local_recording(source, target, aliases=None):
    """Compare (title, artist, album, seconds) from two catalogs."""
    if recording_key(*source[:2], aliases) != recording_key(*target[:2], aliases):
        return False
    if not source[0].strip() or not source[1].strip():
        return False
    a, b = map(lambda x: norm(x[2]), (source, target))
    if a != b and re.search(r'\b(live|cover|remix|acoustic|karaoke|demo|instrumental|edit|version|sped up|slowed|unplugged)\b|现场|演唱会|翻唱|伴奏', a + ' ' + b):
        return False
    return min(float(source[3]), float(target[3])) > 0 and abs(float(source[3]) - float(target[3])) <= 4


def load_aliases(path):
    raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict) or not all(
            isinstance(v, str) and norm(v) for pair in raw.items() for v in pair):
        raise ValueError("Expected non-empty artist names in an alias object")
    names = {norm(k): norm(v) for k, v in raw.items()}
    if len(names) != len(raw) or set(names) & set(names.values()):
        raise ValueError("Use unique aliases pointing directly to canonical names")
    return names


def candidates(row, html, aliases=None):
    parser = Results()
    parser.feed(html)
    target = recording_key(row['Title'], row['Artist'], aliases)
    return [(t, a, link) for t, a, link in parser.items.values()
            if recording_key(t, a, aliases) == target]


def match(row, html, aliases=None):
    hits = candidates(row, html, aliases)
    if len(hits) == 1:
        row['AppleTitle'], row['AppleArtist'], link = hits[0]
        return 'candidate', link
    return ('ambiguous' if hits else 'review'), ''


def read_rows(path):
    with open(path, encoding='utf-8-sig', newline='') as src:
        for i, raw in enumerate(csv.DictReader(src), 2):
            row = {k: (raw.get(k) or '').strip() for k in FIELDS}
            if None in raw or not all(row[k] for k in ('Title', 'Artist', 'Playlist')):
                raise ValueError(f'Invalid CSV row {i}')
            yield row


def fetch(req):
    for attempt in range(3):
        try:
            with urlopen(req, timeout=20) as r:
                return r.read(6000000).decode('utf-8')
        except HTTPError as exc:
            if attempt == 2 or exc.code not in (502, 503, 504):
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(2 ** (attempt + 1))


def plan(args):
    aliases = load_aliases(args.aliases) if args.aliases else {}
    rows = list(read_rows(args.csv))
    with open(args.output, 'x', encoding='utf-8-sig', newline='') as dest:
        writer = csv.DictWriter(dest, fieldnames=FIELDS)
        writer.writeheader()
        cache = {}
        for row in rows[:args.limit]:
            q = row['Title'] + ' ' + row['Artist'].split(',')[0]
            url = BASE + '/cn/search?term=' + quote(q, safe='')
            row.update(Search=url, Status='error', URL='', AppleTitle='', AppleArtist='')
            try:
                if url not in cache:
                    time.sleep(args.interval)
                    req = Request(url, headers={'Accept-Language': 'zh-CN'})
                    if len(cache) >= 16:
                        cache.pop(next(iter(cache)))
                    cache[url] = fetch(req)
                row['Status'], row['URL'] = match(row, cache[url], aliases)
            except (OSError, UnicodeError) as exc:
                print('Search failed:', type(exc).__name__)
                if getattr(exc, 'code', None) in (403, 429):
                    raise SystemExit('Search temporarily unavailable. Stop and retry later.')
            writer.writerow(row)
            dest.flush()
            print(row['Status'], row['Title'])


def append_log(path, key, status):
    with path.open('a', encoding='utf-8') as log:
        log.write(json.dumps([key, status], ensure_ascii=False) + '\n')
        log.flush()
        os.fsync(log.fileno())


def history(path):
    if not path.exists():
        return {}
    return {tuple(key): state for key, state in
            map(json.loads, path.read_text(encoding='utf-8').splitlines())}


def transfer(web, row, path):
    sid = track_id(row['URL'])
    if row['Status'] != 'approved' or not sid:
        return 'skipped'
    key = (row['Playlist'], sid)
    previous = history(path).get(key)
    if previous == 'verified':
        return 'already verified'
    if web.contains(row):
        append_log(path, key, 'verified')
        return 'already present'
    if previous == 'pending':
        return 'pending'
    try:
        web.prepare(row, sid)
    except RecordingUnavailable:
        return 'review recording'
    append_log(path, key, 'pending')
    web.submit()
    for delay in (3, 6, 12):
        time.sleep(delay)
        if web.contains(row):
            append_log(path, key, 'verified')
            return 'verified'
    return 'pending'


def label_matches(row, label):
    parts = re.split(r'\s*·\s*(?:歌曲|Song)\s*·\s*', label)
    return len(parts) == 2 and identity(*parts) == identity(row['Title'], row['Artist'])


def compare_track(row, label, text):
    title = norm(row['Title'])
    label = re.sub(r"^儿童不宜、", "", norm(label))
    parts = [norm(v) for v in text.splitlines() if norm(v)]
    credits = identity(title, row['Artist'])[1]
    prefix = title + '、'
    if label.startswith(prefix):
        actual = label[len(prefix):]
        if identity(title, actual)[1] == credits:
            return 'same'
    if title in parts:
        start = parts.index(title) + 1
        for stop in range(start + 1, min(start + 2 * len(credits), len(parts)) + 1):
            if identity(title, ' '.join(parts[start:stop]))[1] == credits:
                return 'same'
    if label.startswith(prefix) or title in parts:
        return 'conflict'
    return 'other'


def movement_matches(song, row, sid):
    """Accept a shortened classical label only for the verified catalog ID."""
    _, sep, part = row['Title'].rpartition(': ')
    if not sep or not re.match(r'^(?:[IVXL]+\.|No\. \d+)\s+\S', part):
        return False
    if not sid or track_id(row.get('URL', '')) != sid or song.count() != 1:
        return False
    label = '播放' + row['Artist'] + '的《' + part + '》'
    return song.get_by_role('button', name=label, exact=True).count() == 1


def confirmed_release(row):
    query = row.get('Search', '')
    if not query.startswith(BASE + '/cn/search?term='):
        return False
    try:
        html = fetch(Request(query, headers={'Accept-Language': 'zh-CN'}))
    except (OSError, UnicodeError):
        return False
    return any(link == row['URL'] for _, _, link in candidates(row, html))


class TitleConflict(RuntimeError):
    pass


class RecordingUnavailable(RuntimeError):
    pass


class AppleWeb:
    """Experimental adapter for the simplified Chinese web player."""
    def __init__(self, page, assisted=False, allow_same_title=False):
        self.allow_same_title = allow_same_title
        self.page = page
        self.assisted = assisted
        page.set_default_timeout(20000)
        page.set_default_navigation_timeout(45000)

    def contains(self, row):
        page = self.page
        name = row['Playlist']
        if '/library/playlist/' in page.url and not page.get_by_role(
                'heading', name=name, exact=True).count():
            page.goto(BASE + '/cn/new', wait_until='domcontentloaded')
        if not page.url.startswith(BASE + '/'):
            raise RuntimeError('Unexpected browser origin')
        sidebar = page.get_by_role('button', name=name, exact=True)
        if '/library/playlist/' not in page.url:
            sidebar.click()
        page.wait_for_url(re.compile(r'https://music\.apple\.com/(?:cn/)?library/playlist/'))
        page.get_by_role('heading', name=name, exact=True).first.wait_for()
        tracks = page.get_by_role('row')
        tracks.first.wait_for()
        # Avoid writing if a long or virtualized list has not fully loaded.
        summary = page.get_by_text(re.compile(r'^\s*[\d,]+\s*首歌曲')).first
        # Long playlists can render the summary only after loading more rows.
        for _ in range(12):
            if summary.count():
                break
            tracks.last.scroll_into_view_if_needed()
            page.wait_for_timeout(500)
        total = int(re.search(r'[\d,]+', summary.inner_text()).group().replace(',', ''))
        for _ in range(12):
            if tracks.count() >= total:
                break
            tracks.last.scroll_into_view_if_needed()
            page.wait_for_timeout(500)
        if tracks.count() != total:
            raise RuntimeError('Playlist incomplete; check the web player.')
        conflict = False
        snapshot = tracks.evaluate_all(
            "rows => rows.map(r => [r.getAttribute('aria-label') || '', r.innerText])")
        if len(snapshot) != total:
            raise RuntimeError('Playlist changed during verification.')
        for label, text in snapshot:
            state = compare_track(row, label, text)
            if state == 'same':
                return True
            conflict |= state == 'conflict'
        if conflict and not self.allow_same_title:
            raise TitleConflict('Possible duplicate title. Check manually.')
        return False

    def search_result(self, row, sid):
        # Rebuild a trusted URL rather than opening an arbitrary CSV Search value.
        q = row['Title'] + ' ' + row['Artist'].split(' & ')[0]
        self.page.goto(BASE + '/cn/search?term=' + quote(q, safe=''),
                       wait_until='domcontentloaded')
        links = self.page.locator('[data-testid="top-search-result"] a[aria-label][href]')
        links.first.wait_for(state='attached')
        for i in range(links.count()):
            link = links.nth(i)
            href = link.get_attribute('href') or ''
            if href.startswith('/cn/'):
                href = BASE + href
            if track_id(href) != sid:
                continue
            if not label_matches(row, link.get_attribute('aria-label') or ''):
                continue
            cards = self.page.locator('[data-testid="top-search-result"]').filter(
                has=self.page.locator('a[href$="?i=' + sid + '"]'))
            if cards.count() == 1 and cards.get_by_role('button', name=re.compile('^播放')).count():
                return cards
        raise RecordingUnavailable('Could not verify this recording in search results.')

    def favorite(self, row, sid):
        """Only click an explicit positive action, never toggle blindly."""
        page = self.page
        page.goto(row['URL'], wait_until='domcontentloaded')
        page.get_by_role('button', name='喜爱歌曲', exact=True).first.wait_for(state='attached')
        page.get_by_role('row').first.wait_for()
        song = page.get_by_role('row').filter(has=page.locator(
            'a[href*="/song/"][href$="/' + sid + '"]'))
        label = '播放' + row['Artist'] + '的《' + row['Title'] + '》'
        if song.count() != 1 or (
                song.get_by_role('button', name=label, exact=True).count() != 1
                and not movement_matches(song, row, sid)):
            return 'review recording'
        song.hover()
        add = song.get_by_role('button', name='个人收藏', exact=True)
        remove = song.get_by_role('button', name=re.compile('^(撤销|取消|移除).*收藏'))
        page.wait_for_timeout(1500)  # Let account state load before clicking.
        if remove.count():
            return 'already favorite'
        if add.count() != 1 or not add.is_enabled():
            return 'review control'
        add.click()
        remove.wait_for(state='attached', timeout=8000)
        # Immediate UI feedback can disappear when navigating away.
        page.wait_for_timeout(2000)
        page.reload(wait_until='domcontentloaded')
        page.get_by_role('button', name='喜爱歌曲', exact=True).first.wait_for(state='attached')
        song.hover()
        for _ in range(10):
            page.wait_for_timeout(400)
            if remove.count() == 1:
                return 'favorited'
        return 'pending sync'

    def prepare(self, row, sid):
        page = self.page
        page.goto(row['URL'], wait_until='domcontentloaded')
        link = page.locator('a[href*="/song/"][href$="/' + sid + '"]')
        song = page.get_by_role('row').filter(has=link)
        label = '播放' + row['Artist'] + '的《' + row['Title'] + '》'
        play = page.get_by_role('button', name=label, exact=True)
        rows = page.get_by_role('row')
        rows.first.wait_for()
        if not song.count():
            # Some labeled recordings expose a menu but no inline playback link.
            explicit = page.get_by_role('row', name='儿童不宜、' + row['Title'], exact=True)
            if explicit.count() == 1 and track_id(page.url) == sid and confirmed_release(row):
                song = explicit
            else:
                song = self.search_result(row, sid)
        elif not song.filter(has=play).count() and not movement_matches(song, row, sid):
            raise RecordingUnavailable('Song credits differ or playback unavailable')
        song.wait_for()
        if self.assisted:
            song.scroll_into_view_if_needed()
            print('Check song:', row['Title'], row['Artist'], '->', row['Playlist'])
            return
        song.hover()
        song.get_by_role('button', name='更多', exact=True).click()
        page.get_by_role('button', name='添加到歌单', exact=True).click()
        # Limit choices to a visible menu, never a similarly named sidebar button.
        menu = page.locator('[role="menu"],[role="dialog"],[popover],amp-contextual-menu')
        # Recent entries can reorder while syncing. Only target the full list.
        full_list = menu.locator('ul > div').filter(has_text=re.compile(r'^\s*所有播放列表'))
        self.choice = full_list.get_by_role('button', name=row['Playlist'], exact=True)
        self.choice.first.wait_for()
        if self.choice.count() != 1:
            raise RecordingUnavailable('Ambiguous destination menu')

    def submit(self):
        if self.assisted:
            input('Use the song menu to add it once, then press Enter to verify: ')
        else:
            self.choice.click()


def apply(args):
    from playwright.sync_api import sync_playwright
    rows = [r for r in read_rows(args.csv) if r['Status'] == 'approved']
    for row in rows:
        if row['AppleTitle'] and row['AppleArtist']:
            row['Title'], row['Artist'] = row['AppleTitle'], row['AppleArtist']
    if not rows:
        raise SystemExit('No approved rows.')
    if args.allow_same_title and (args.action != 'apply' or len(rows) != 1):
        raise SystemExit('Use --allow-same-title with one reviewed playlist row only.')
    HOME.mkdir(exist_ok=True, mode=0o700)
    path = HOME / 'progress.jsonl'
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(str(HOME / 'browser'), headless=False,
                                                   channel=args.channel, locale='zh-CN')
        try:
            page = ctx.new_page()
            page.goto(BASE + '/cn/new', wait_until='domcontentloaded')
            if input('Log in and check the account. Type APPLY to write: ') != 'APPLY':
                return
            web = AppleWeb(page, args.assisted, args.allow_same_title)
            count = 0
            for row in rows:
                if args.action == 'favorite':
                    sid = track_id(row['URL'])
                    if not sid:
                        continue
                    status = web.favorite(row, sid)
                    print(status, row['Title'], flush=True)
                    count += int(status == 'favorited')
                    if count >= args.limit:
                        break
                    continue
                try:
                    status = transfer(web, row, path)
                except TitleConflict:
                    status = 'review title conflict'
                print(status, row['Playlist'], row['Title'])
                if status == 'pending':
                    print('Verify manually before resuming. No automatic resubmission.')
                    break
                count += int(status == 'verified')
                if count >= args.limit:
                    break
        finally:
            ctx.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['plan', 'apply', 'favorite'])
    parser.add_argument('csv')
    parser.add_argument('--channel', choices=['chrome', 'msedge'])
    parser.add_argument('--allow-same-title', action='store_true',
                        help='Only for a manually reviewed namesake by a different artist')
    parser.add_argument('--assisted', action='store_true')
    parser.add_argument('--aliases', help='Reviewed artist alias JSON for plan only')
    parser.add_argument('--output', default='plan.csv')
    parser.add_argument('--limit', type=int, default=10)
    parser.add_argument('--interval', type=float, default=2)
    args = parser.parse_args()
    if args.limit < 1 or args.interval < 1:
        parser.error('limit and interval must be at least 1')
    (plan if args.action == 'plan' else apply)(args)
