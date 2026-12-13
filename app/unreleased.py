"""Conservative recording-level matches for tracks without a formal release."""

import json
import re
import unicodedata
from urllib.parse import urlencode
from uuid import UUID

from .catalog import _ERRORS, _fetch, _musicbrainz

_JOIN = re.compile(r"\s*(?:,|;|\s+(?:x|&|feat\.?|ft\.?|featuring)\s+)\s*", re.I)
_FEATURE = re.compile(r"\s+[\[(]?(?:feat\.?|ft\.?|featuring)\s+([^()\[\]]+)[\])]?$", re.I)
_OTHER_VERSION = re.compile(r"\b(live|remix|instrumental|cover|karaoke|acoustic|sped up|slowed)\b", re.I)


def _key(value):
    # Keep punctuation in names such as P!nk, AC/DC and GG&CC.
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def credits(artist, title):
    feature = _FEATURE.search(title)
    if feature:
        artist += ", " + feature[1]
        title = title[:feature.start()]
    names = {}
    for part in _JOIN.split(artist):
        if part.strip():
            names.setdefault(_key(part), part.strip())
    return list(names.values()), title.strip()


def _artist_names(song, names):
    """Match every credit in order, accepting aliases from the same artist."""
    artists = song.get("artist-credit", [])
    if len(artists) != len(names):
        return None
    canonical = []
    for credit, name in zip(artists, names):
        artist = credit.get("artist", {})
        primary = artist.get("name") or credit["name"]
        aliases = [alias.get("name") for alias in artist.get("aliases", [])]
        if _key(name) not in {_key(a) for a in [primary, credit.get("name"), *aliases] if a}:
            return None
        canonical.append(primary)
    return canonical


def _recordings(names, title, seconds):
    # Search by title and length so an artist alias doesn't exclude the right result.
    escaped = title.replace("\\", "\\\\").replace('"', '\\"')
    ms = round(seconds * 1000)
    query = f'recording:"{escaped}" AND dur:[{ms - 4000} TO {ms + 4000}]'
    result = _musicbrainz("recording/", query=query, limit=25)
    matches = {}
    for song in result["recordings"]:
        if (song.get("video") or not song.get("length") or abs(song["length"] - ms) > 4000
                or _key(song["title"]) != _key(title)
                or _OTHER_VERSION.search(song.get("disambiguation") or "")):
            continue
        releases = song.get("releases") or []
        if releases and not any(r.get("status") in {"Bootleg", "Promotion"} for r in releases):
            continue
        artists = _artist_names(song, names)
        if artists:
            matches[song["id"]] = (artists, song["title"])
    return matches


def _lrclib(names, title, seconds):
    # Only request search summaries. No lyrics or audio are needed.
    params = urlencode({"track_name": title, "artist_name": names[0]})
    rows = json.loads(_fetch("https://lrclib.net/api/v2/search?" + params, 256_000))
    matches = set()
    for row in rows:
        if not row.get("duration") or abs(row["duration"] - seconds) > 4:
            continue
        artists, track = credits(row["artistName"], row["trackName"])
        if _key(track) == _key(title) and list(map(_key, artists)) == list(map(_key, names)):
            matches.add((", ".join(artists), track))
    return matches


def identify(artist, title, duration):
    """Return suggestions only. Never infer album, year or cover from an upload."""
    names, track = credits(artist, title)
    if not names or not track or not isinstance(duration, (float, int)) or not 0 < duration < 86400:
        return {}
    try:
        matches = _recordings(names, track, duration)
    except _ERRORS:
        matches = {}
    if len(matches) > 1:
        return {}
    if matches:
        recording, (canonical, matched_title) = next(iter(matches.items()))
    else:
        canonical, matched_title = names, track
    try:
        corroboration = _lrclib(canonical, matched_title, duration)
    except _ERRORS:
        corroboration = set()
    sources = []
    fields = {}
    if matches:
        sources.append("MusicBrainz")
        # A credited alias can be intentional. Only replace it when corroborated.
        if corroboration or list(map(_key, names)) == list(map(_key, canonical)):
            fields.update(artist=", ".join(canonical), title=matched_title)
        try:
            genres = _musicbrainz(f"recording/{UUID(recording)}", inc="genres")["genres"]
            if genres:
                genre = max(genres, key=lambda g: g["count"])
                if genre["count"] > 0 and isinstance(genre["name"], str):
                    fields["genre"] = genre["name"]
        except _ERRORS:
            pass
    if corroboration:
        sources.append("LRCLIB")
        if not matches and len(corroboration) == 1:
            artist, title = next(iter(corroboration))
            fields.update(artist=artist, title=title)
    return {"fields": fields, "sources": sources} if fields else {}
