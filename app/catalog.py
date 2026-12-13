"""Opt-in MusicBrainz matching for new downloads. The local tags are the fallback."""

import json
import re
import threading
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import UUID

from mutagen.id3 import APIC, TALB, TCON, TDRC, TIT2, TPE1

from .artwork import valid_catalog_jpeg

_AGENT = "yt-mp3-downloader/1.0 ( https://github.com/zJvilian/yt-mp3-downloader )"
_gate = threading.Lock()
_last_request = 0.0
_ERRORS = (OSError, HTTPException, ValueError, TypeError, AttributeError, KeyError, IndexError)


def _fetch(url, limit):
    with urlopen(Request(url, headers={"User-Agent": _AGENT}), timeout=4) as response:
        payload = response.read(limit + 1)
        if len(payload) > limit:
            raise ValueError("Catalog response too large")
        return payload


def _musicbrainz(endpoint, **params):
    global _last_request
    url = f"https://musicbrainz.org/ws/2/{endpoint}?" + urlencode(dict(params, fmt="json"))
    for attempt in range(2):
        with _gate:
            time.sleep(max(0, _last_request + 1.1 - time.monotonic()))
            _last_request = time.monotonic()
        try:
            return json.loads(_fetch(url, 4_000_000))
        except HTTPError as exc:
            delay = (exc.headers or {}).get("Retry-After", "1")
            if attempt or exc.code != 503 or delay not in {"0", "1", "2", "3"}:
                raise
            time.sleep(int(delay))


def _key(text):
    return " ".join(re.findall(r"\w+", text.casefold()))


def _match(values, duration):
    milliseconds = round(float(duration) * 1000)
    if milliseconds <= 0:
        return None
    artist, title = values[TPE1], values[TIT2]

    def quote(value):
        return value.replace("\\", "\\\\").replace('"', '\\"')

    query = (f'recording:"{quote(title)}" AND artist:"{quote(artist)}" AND status:official '
             f'AND dur:[{milliseconds - 4000} TO {milliseconds + 4000}]')
    results = _musicbrainz("recording/", query=query, limit=15)
    candidates = []
    for song in results["recordings"]:
        if (song.get("video") or song.get("disambiguation") or not song.get("length")
                or abs(song["length"] - milliseconds) > 4000 or _key(song["title"]) != _key(title)):
            continue
        credits = " ".join(c["name"] for c in song["artist-credit"])
        if _key(credits) != _key(artist):
            continue
        for release in song.get("releases", []):
            group = release.get("release-group", {})
            if (release.get("status") != "Official" or group.get("secondary-types")
                    or group.get("primary-type") not in {"Album", "EP", "Single"}
                    or not release.get("title") or not group.get("id")):
                continue
            release_artist = " ".join(c["name"] for c in release.get("artist-credit", []))
            if _key(release_artist) != _key(artist):
                continue
            if values[TALB] and _key(values[TALB]) != _key(release["title"]):
                continue
            candidates.append((song, release))
    # Prefer the original album to later editions and singles.
    for kind in ("Album", "EP", "Single"):
        releases = [(s, r) for s, r in candidates if r["release-group"]["primary-type"] == kind]
        if releases:
            if len({s["id"] for s, _ in releases}) != 1:
                return None
            first_year = str(releases[0][0].get("first-release-date", ""))[:4]
            original = [(s, r) for s, r in releases if first_year and r.get("date", "")[:4] == first_year]
            releases = original or releases
            if len({r["release-group"]["id"] for _, r in releases}) != 1:
                return None
            return releases[0]


def enrich(values, tags, duration):
    try:
        match = _match(values, duration)
        if not match:
            return
        song, release = match
        group_id = UUID(release["release-group"]["id"])
        year = str(song.get("first-release-date", ""))[:4]
        if not values[TDRC] and re.fullmatch(r"[1-9]\d{3}", year):
            values[TDRC] = year
        values[TALB] = values[TALB] or release["title"]
    except _ERRORS:
        return
    if not values[TCON]:
        try:
            genres = _musicbrainz(f'release-group/{group_id}', inc="genres")["genres"]
            if genres:
                genre = max(genres, key=lambda g: g["count"])["name"]
                if isinstance(genre, str):
                    values[TCON] = genre
        except _ERRORS:
            pass
    try:
        art = _fetch(f"https://coverartarchive.org/release-group/{group_id}/front-500", 3_000_000)
        if valid_catalog_jpeg(art):
            tags.delall("APIC")
            tags.add(APIC(mime="image/jpeg", type=3, desc="Album cover", data=art))
    except _ERRORS:
        pass
