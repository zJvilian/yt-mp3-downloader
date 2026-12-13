"""Read-only cleanup previews and copy-on-write MP3 edits."""

import os
import re
import shutil
import sqlite3
import tempfile
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request
from mutagen import MutagenError
from mutagen.id3 import TIT2, TPE1

from .artwork import square_covers
from .auto_reload import get_filtered_files, notify_clients
from .corrections import duration, remember
from .metadata import (
    FIELDS, _text, available_name, library_lock, music_tags, read_tags, safe_filename,
    song_filename,
)
from .unreleased import identify

editor = Blueprint("editor", __name__)


def _revision(path):
    stat = path.stat()
    return f"{stat.st_ino}-{stat.st_mtime_ns}-{stat.st_size}"


def _fields(tags):
    return {key: _text(tags[frame.__name__].text) if frame.__name__ in tags else ""
            for key, frame in FIELDS.items()}


def _preview(path):
    revision = _revision(path)
    tags = read_tags(path)
    fields = _fields(tags)
    parsed = music_tags({"title": fields["title"] or path.stem, "artist": fields["artist"]})
    cleaned = dict(fields, title=parsed[TIT2], artist=parsed[TPE1])
    if not fields["album_artist"] and not fields["artist"]:
        cleaned["album_artist"] = parsed[TPE1]
    proposed = song_filename(cleaned["artist"], cleaned["title"])
    return dict(name=path.name, revision=revision, fields=fields, cleaned=cleaned,
                crops=square_covers(tags, preview=True),
                proposed=available_name(path.parent, proposed, path.name))


@editor.get("/api/cleanup")
def preview_cleanup():
    directory = Path(current_app.config["OUTPUT_DIR_MP3"])
    changes, skipped = [], []
    for name in get_filtered_files()[0]:
        try:
            item = _preview(directory / name)
            if item["fields"] != item["cleaned"] or name != item["proposed"] or item["crops"]:
                changes.append(item)
        except (OSError, MutagenError):
            skipped.append(name)
    return jsonify(changes=changes, skipped=skipped)


def _save(path, data):
    if not isinstance(data, dict) or not isinstance(data.get("fields"), dict):
        raise ValueError("Expected song details.")
    if data.get("revision") != _revision(path):
        return jsonify(error="This song changed. Reopen it before saving."), 409
    tags = read_tags(path)
    old = _fields(tags)
    fields = old.copy()
    for key, value in data["fields"].items():
        if key not in FIELDS or not isinstance(value, str):
            raise ValueError("Invalid metadata field.")
        value = _text(value)
        if value == old[key]:
            continue
        if len(value) > 500:
            raise ValueError("Please use 500 characters or fewer per field.")
        if key == "year" and value and not re.fullmatch(r"[1-9][0-9]{3}", value):
            raise ValueError("Use a four-digit year.")
        if key in {"track", "disc"} and value and not re.fullmatch(r"[0-9]+(?:/[0-9]+)?", value):
            raise ValueError("Use a number or a number and total, like 2/12.")
        fields[key] = value
        frame = FIELDS[key]
        tags.delall(frame.__name__)
        if value:
            tags.add(frame(encoding=1, text=value))
    if not fields["title"]:
        raise ValueError("Enter a title.")
    custom = data.get("filename", "")
    if not isinstance(custom, str) or any(c in custom for c in "/\\\0"):
        raise ValueError("Use a filename without a directory.")
    if custom.strip():
        name = safe_filename(re.sub(r"(?i)\.mp3$", "", custom.strip()))
    else:
        name = song_filename(fields["artist"], fields["title"])
    target = path.with_name(available_name(path.parent, name, path.name))
    with tempfile.TemporaryDirectory(dir=path.parent, prefix="edit-") as temp:
        staged = Path(temp) / "audio.mp3"
        shutil.copy2(path, staged)
        crops = square_covers(tags)
        if crops or fields != old:
            tags.save(staged, v2_version=tags.version[1] if tags.version[1] in (3, 4) else 3, v1=0)
        if target == path:
            os.replace(staged, path)
        else:
            os.link(staged, target)
            try:
                path.unlink()
            except OSError:
                target.unlink()
                raise
    notify_clients()
    warning = None
    if data.get("remember") is True and fields != old:
        try:
            remember(target, read_tags(target), old, fields)
        except (OSError, sqlite3.Error, MutagenError, ValueError):
            current_app.logger.exception("Failed to save personal metadata")
            warning = "Song saved, but corrections could not be remembered."
    return jsonify(success=True, name=target.name, warning=warning)


@editor.route("/api/mp3/<filename>", methods=["GET", "POST"])
def song(filename):
    path = Path(current_app.config["OUTPUT_DIR_MP3"]) / filename
    data = request.get_json() if request.method == "POST" else None
    with library_lock:
        if ("\\" in filename or "\x00" in filename or path.suffix.lower() != ".mp3"
                or path.is_symlink() or not path.is_file()):
            return jsonify(error="Song not found."), 404
        try:
            if request.method == "GET":
                return jsonify(_preview(path))
            if isinstance(data, dict) and data.get("action") == "lookup":
                if data.get("revision") != _revision(path):
                    return jsonify(error="This song changed. Reopen it before searching."), 409
                artist, title = data.get("artist"), data.get("title")
                if not all(isinstance(s, str) and s.strip() and len(s) <= 500 for s in (artist, title)):
                    raise ValueError("Enter both an artist and a title.")
                parsed = music_tags({"artist": artist, "track": title})
                seconds = duration(path)
            else:
                return _save(path, data)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        except (MutagenError, OSError):
            return jsonify(error="Could not read or save this MP3."), 500

    # Release the library lock before any network call. The editor will check
    # the revision again at save time.
    result = identify(parsed[TPE1], parsed[TIT2], seconds)
    return jsonify(fields=result.get("fields", {}), sources=result.get("sources", []))
