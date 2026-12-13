"""Private per-library corrections, independent of filenames and container lifetime."""

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from mutagen import MutagenError
from mutagen.mp3 import MP3

from .unreleased import credits


def _database(directory):
    return Path(directory) / ".metadata" / "corrections.sqlite3"


def _identity(path, tags):
    # Ignore both the variable-length ID3v2 header (including the cover) and
    # the ID3v1 footer that FFmpeg may add before the first save.
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        end = stream.seek(0, 2)
        if end >= 128:
            stream.seek(end - 128)
            if stream.read(3) == b"TAG":
                end -= 128
        stream.seek(tags.size or 0)
        while stream.tell() < end:
            block = stream.read(min(1024 * 1024, end - stream.tell()))
            if not block:
                raise OSError("Audio changed while reading")
            digest.update(block)
    return digest.hexdigest()


def duration(path):
    try:
        return MP3(path).info.length
    except MutagenError:
        return None


def _key(artist, title):
    names, track = credits(artist, title)
    if not names or not track:
        return None
    return json.dumps([*names, track], ensure_ascii=False).casefold()


def remember(path, tags, before, after):
    changes = {key: value for key, value in after.items() if value != before[key]}
    if not changes:
        return
    database = _database(path.parent)
    database.parent.mkdir(mode=0o700, exist_ok=True)
    audio = _identity(path, tags)
    seconds = duration(path)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS corrections (audio TEXT PRIMARY KEY, edits TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS names
                      (name TEXT, seconds REAL, audio TEXT, PRIMARY KEY(name, audio))""")
        row = db.execute("SELECT edits FROM corrections WHERE audio=?", (audio,)).fetchone()
        edits = json.loads(row[0]) if row else {}
        edits.update(changes)
        db.execute("INSERT OR REPLACE INTO corrections VALUES (?, ?)", (audio, json.dumps(edits)))
        for fields in (before, after):
            name = _key(fields["artist"], fields["title"])
            if name and seconds:
                db.execute("INSERT OR REPLACE INTO names VALUES (?, ?, ?)", (name, seconds, audio))


def recall(directory, path, tags, artist, title):
    database = _database(directory)
    if not database.is_file():
        return {}
    with closing(sqlite3.connect(database)) as db:
        audio = _identity(path, tags)
        row = db.execute("SELECT edits FROM corrections WHERE audio=?", (audio,)).fetchone()
        if row:
            return json.loads(row[0])
        # A different bitrate changes the audio bytes. Only use a unique match.
        name = _key(artist, title)
        seconds = duration(path)
        if not name or not seconds:
            return {}
        rows = db.execute("""SELECT edits FROM names JOIN corrections USING(audio)
                             WHERE name=? AND abs(seconds - ?) <= 2 LIMIT 2""", (name, seconds)).fetchall()
        return json.loads(rows[0][0]) if len(rows) == 1 else {}
