"""Read-only storefront comparison. Only CN links enter the approval column."""
import argparse
import csv
import json
import time
from urllib.parse import urlencode

from relay import FIELDS, Request, fetch, recording_key, track_id


def songs(endpoint, country, **params):
    query = urlencode(dict(country=country, entity='song', limit=200, **params))
    data = json.loads(fetch(Request('https://itunes.apple.com/' + endpoint + '?' + query)))
    return [x for x in data['results'] if x.get('kind') == 'song' and x.get('trackId')]


def credits(t, a):
    title, lead, guests = recording_key(t, a)
    return title, sorted([lead, *guests])


def matches(row, song):
    if credits(row['Title'], row['Artist']) != credits(song['trackName'], song['artistName']):
        return False
    seconds = row.get('Seconds')
    return not seconds or abs(float(seconds) * 1000 - song.get('trackTimeMillis', 0)) <= 4000


def compare(row, query):
    term = row.get('Query') or row['Title'] + ' ' + row['Artist'].split(',')[0]
    foreign = {}
    artists = set()
    for region in ('us', 'jp'):
        for song in query('search', region, term=term):
            if matches(row, song):
                if song.get('artistId'):
                    artists.add(song['artistId'])
                foreign.setdefault(song['trackId'], region)
    cn = query('search', 'cn', term=term)
    if foreign:
        ids = list(map(str, foreign))
        for offset in range(0, len(ids), 50):
            cn += query('lookup', 'cn', id=','.join(ids[offset:offset + 50]))
        # The artist catalog can contain releases with different track IDs.
        for artist in sorted(artists)[:3]:
            cn += query('lookup', 'cn', id=str(artist))
    hits = {x['trackId']: x for x in cn if matches(row, x)
            and track_id(x.get('trackViewUrl', '')) == str(x['trackId'])
            and x.get('isStreamable') is not False}
    result = {k: row.get(k, '') for k in FIELDS[:4]}
    result.update(Status='ambiguous' if hits else 'review', URL='',
                  Foreign=' | '.join(f'https://music.apple.com/{c}/song/{i}' for i, c in foreign.items()),
                  CNCount=len(hits), Evidence='foreign only' if foreign else 'no match')
    if hits:
        result['Evidence'] = 'multiple releases'
    if len(hits) == 1:
        sid, song = next(iter(hits.items()))
        result.update(Status='candidate', URL=song['trackViewUrl'], AppleTitle=song['trackName'],
                      AppleArtist=song['artistName'], Evidence='same ID' if sid in foreign else 'metadata')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('csv')
    parser.add_argument('--output', required=True)
    args = parser.parse_args()

    def query(*a, **kw):
        time.sleep(3.2)
        return songs(*a, **kw)

    with open(args.csv, encoding='utf-8-sig', newline='') as src, open(
            args.output, 'x', encoding='utf-8-sig', newline='') as dst:
        writer = csv.DictWriter(dst, FIELDS + ['Foreign', 'CNCount', 'Evidence'])
        writer.writeheader()
        for row in csv.DictReader(src):
            if not all(row.get(k, '').strip() for k in ('Title', 'Artist', 'Playlist')):
                raise ValueError('Missing Title, Artist or Playlist')
            result = compare(row, query)
            writer.writerow(result)
            dst.flush()
            print(result['Title'], result['Evidence'], flush=True)


if __name__ == '__main__':
    main()
