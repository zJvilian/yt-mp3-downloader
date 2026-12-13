import json
import os
import time

from flask import current_app

from .metadata import library_labels, library_lock

file_changes = {"last_update": time.monotonic(), "clients": 0}


def get_filtered_files():
    """Only completed media in the root of each library is public."""
    def listed(directory, extension):
        with library_lock, os.scandir(directory) as entries:
            return sorted(entry.name for entry in entries
                          if entry.name.lower().endswith(extension)
                          and entry.is_file(follow_symlinks=False))

    return (listed(current_app.config["OUTPUT_DIR_MP3"], ".mp3"),
            listed(current_app.config["OUTPUT_DIR_MP4"], ".mp4"))


def notify_clients():
    file_changes["last_update"] = time.monotonic()


def get_files_response(active_downloads):
    mp3_files, mp4_files = get_filtered_files()
    return {
        "mp3_files": mp3_files,
        "mp3_labels": library_labels(current_app.config["OUTPUT_DIR_MP3"], mp3_files),
        "mp4_files": mp4_files,
        "active_downloads": active_downloads.copy(),
        "type": "update",
    }


def handle_event_stream(active_downloads):
    file_changes["clients"] += 1
    try:
        last_update = None
        while True:
            # Snapshot before reading files so a completion during rendering is
            # picked up on the next pass, even if the client is slow.
            revision = file_changes["last_update"]
            if revision != last_update:
                data = get_files_response(active_downloads)
                if last_update is None:
                    data["type"] = "initial"
                last_update = revision
                last_sent = time.monotonic()
                yield f"data: {json.dumps(data)}\n\n"
            elif time.monotonic() - last_sent > 15:
                last_sent = time.monotonic()
                yield 'data: {"type": "heartbeat"}\n\n'
            time.sleep(0.3)
    finally:
        file_changes["clients"] -= 1
