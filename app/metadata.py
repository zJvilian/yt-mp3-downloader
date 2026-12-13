"""Music tags for downloaded MP3s and read-only labels for the library."""

import logging
import os
import re
import sqlite3
import stat
import threading
import unicodedata
from functools import lru_cache
from pathlib import Path

from mutagen import MutagenError
from mutagen.id3 import (
    ID3, ID3NoHeaderError, TALB, TCOM, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK,
)

from .artwork import square_covers
from .corrections import duration, recall
from .unreleased import identify

# Keep version names such as "(Live)" or "(Club Remix)".
_VIDEO_LABEL = re.compile(
    r"\s*(?:[-–—|]\s*)?[(\[]\s*(?:official\s+)?"
    r"(?:(?:(?:music|lyrics?)\s+)?video|audio|lyrics?|visuali[sz]er|hd|4k|(?:full )?leak(?:ed)?|unreleased)"
    r"(?:\s+(?:hd|4k))?\s*[)\]]"
    r"|\s+(?:[-–—|]\s*)?official\s+(?:music video|video|audio|lyric video)$",
    re.IGNORECASE,
)
_VIDEO_ID = re.compile(r"\s*\[[a-zA-Z0-9_-]{11}\]$")
_PROMO = re.compile(
    r"\s*(?:[/⧸|•–—-]+\s*)?(?:"
    r"(?:telegram|instagram|tiktok|discord|twitter)\s*(?:[:/\-]\s*@?|@)[\w.\-]+"
    r"|(?:https?://)?(?:t\.me|instagram\.com|tiktok\.com|discord\.gg)/\S+"
    r"|(?<!ft\. )(?<!feat\. )(?<!ft )(?<!feat )@[\w.\-]+)\s*$",
    re.IGNORECASE,
)
# Some uploads credit a group and its performers after the song title.
_GROUP_CREDITS = re.compile(
    r"[^()]+\s+\((?P<names>[^(),]+(?:,\s*[^(),]+)+)\)\s+Original Version",
    re.IGNORECASE,
)


def _text(value):
    if isinstance(value, (list, tuple)):
        return ", ".join(dict.fromkeys(filter(None, map(_text, value))))
    return " ".join(str(value or "").replace("\x00", "").split())


def _clean_title(title):
    cleaned = _VIDEO_ID.sub("", title)
    cleaned = _VIDEO_LABEL.sub(" ", cleaned).strip()
    cleaned = _PROMO.sub("", cleaned).strip()
    return _text(_VIDEO_LABEL.sub(" ", cleaned)) or title


def music_tags(info):
    """Prefer music fields from the extractor over guesses from video titles."""
    def field(name):
        return _text(info.get(name))

    artist = field("artists") or field("artist")
    title = _clean_title(field("title"))
    track = _clean_title(field("track"))
    channel = field("channel") or field("uploader")
    channel = re.sub(r"(?:\s+- Topic|VEVO)$", "", channel, flags=re.IGNORECASE).strip()
    parts = re.split(r"\s+[-–—]\s+", title, maxsplit=1)
    if len(parts) == 2:
        left, right = parts
        credits = _GROUP_CREDITS.fullmatch(right)
        if artist.casefold() == left.casefold() or track.casefold() == right.casefold():
            artist, title = artist or left, right
        elif (credits or track.casefold() == left.casefold()
              or (artist or channel).casefold() == right.casefold()):
            artist = artist or (credits["names"] if credits else right)
            title = left
        elif not artist and not track:
            artist, title = left, right
    artist = artist or channel

    # A provider may supply only the base track for a live or guest version.
    if track and title.casefold().startswith(track.casefold() + " "):
        suffix = title[len(track):]
        if re.search(r"\b(remix|live|acoustic|instrumental|feat|ft|featuring)\b", suffix, re.I):
            track += suffix

    year = field("release_year") or field("release_date")[:4]
    return {
        TIT2: track or title or field("id"),
        TPE1: artist,
        TPE2: field("album_artists") or field("album_artist") or artist,
        TALB: field("album"),
        TDRC: year if re.fullmatch(r"[1-9]\d{3}", year) else "",
        TRCK: field("track_number"),
        TPOS: field("disc_number"),
        TCON: field("genres") or field("genre"),
        TCOM: field("composers") or field("composer"),
    }


FIELDS = {
    "title": TIT2, "artist": TPE1, "album_artist": TPE2, "album": TALB,
    "year": TDRC, "genre": TCON, "track": TRCK, "disc": TPOS, "composer": TCOM,
}

# One worker, multiple download and Flask threads. Keep disk publication and
# collision checks in the same critical section, never the network lookup.
library_lock = threading.RLock()


def read_tags(path):
    try:
        return ID3(path)
    except ID3NoHeaderError:
        return ID3()


def tag_mp3(path, info, *, lookup=False, unreleased=False, group_unreleased=False,
            library=None):
    tags = read_tags(path)
    values = music_tags(info)
    saved = {}
    if library:
        try:
            saved = recall(library, path, tags, values[TPE1], values[TIT2])
        except (sqlite3.Error, OSError, ValueError):
            logging.exception("Could not read local corrections")
    if unreleased:
        result = identify(values[TPE1], values[TIT2], info.get("duration") or duration(path))
        suggestion = result.get("fields", {})
        values[TIT2] = suggestion.get("title", values[TIT2])
        if values[TPE2] == values[TPE1]:
            values[TPE2] = suggestion.get("artist", values[TPE2])
        values[TPE1] = suggestion.get("artist", values[TPE1])
        values[TCON] = values[TCON] or suggestion.get("genre", "")
        if group_unreleased and not values[TALB] and not tags.get("TALB"):
            values[TALB] = "Unreleased"
    elif lookup and values[TPE1] and values[TIT2]:
        from .catalog import enrich
        enrich(values, tags, info.get("duration"))
    # Apply manual changes last, including fields deliberately cleared in the editor.
    if "artist" in saved and values[TPE2] == values[TPE1] and "album_artist" not in saved:
        saved["album_artist"] = saved["artist"]
    for key, value in saved.items():
        if key in FIELDS:
            values[FIELDS[key]] = value
            tags.delall(FIELDS[key].__name__)
    square_covers(tags)
    for frame, value in values.items():
        if value:
            tags.add(frame(encoding=1, text=value))
    tags.save(path, v2_version=3, v1=0)
    return song_filename(values[TPE1], values[TIT2])


def song_filename(artist, title):
    return safe_filename(" - ".join(filter(None, (artist, title))))


def safe_filename(stem):
    stem = unicodedata.normalize("NFC", _text(stem))
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", stem).strip(" .")
    stem = stem.encode()[:220].decode(errors="ignore").rstrip(" .") or "Untitled"
    if re.match(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", stem, re.I):
        stem = "_" + stem
    return stem + ".mp3"


def available_name(directory, name, original=None):
    """Retain a duplicate's existing suffix when cleaning the same song again."""
    base = name[:-4]
    if original and re.fullmatch(re.escape(base) + r"(?: \([0-9]+\))?\.mp3", original):
        return original
    index = 1
    while os.path.lexists(Path(directory) / name):
        index += 1
        name = f"{base} ({index}).mp3"
    return name


@lru_cache(maxsize=4096)
def _read_label(path, mtime_ns, size):
    # Cache only text, never the (potentially large) embedded artwork.
    try:
        tags = ID3(path)
    except (OSError, MutagenError):
        return None
    title = _text(tags["TIT2"].text) if "TIT2" in tags else ""
    if not title:
        return None
    artist = _text(tags["TPE1"].text) if "TPE1" in tags else ""
    return f"{artist} – {title}" if artist else title


def library_labels(directory, names):
    labels = {}
    for name in names:
        path = os.path.join(directory, name)
        try:
            details = os.stat(path, follow_symlinks=False)
        except OSError:
            continue  # A concurrent delete can race the directory listing.
        if stat.S_ISREG(details.st_mode):
            label = _read_label(path, details.st_mtime_ns, details.st_size)
            if label:
                labels[name] = label
    return labels
