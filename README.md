# Universal Media Downloader

A Flask app powered by yt-dlp and FFmpeg, with MP3/MP4 downloads, playlist support, a local media library, audio/video playback, and live job updates.

## Run

Use Python 3.11+ and install FFmpeg on the host:

```sh
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/flask --app app run
```

Or run `docker compose up --build -d`, then open http://localhost:5000.
Docker binds to localhost by default. This is a trusted local application, without authentication; do not expose it directly to the internet. Use one Gunicorn worker because jobs are held in memory.

## Settings

Expand **Download settings** for 128/192/320 kbps audio, maximum 720p/1080p/4K video resolution, and entire-playlist downloads. Preferences and the selected format are remembered in this browser. Quality cannot exceed the source. The header switch controls light/dark appearance.

Cookies are optional for local use. Docker mounts the root `cookies.txt`; supply a Netscape-format cookie file there if required. Cookies are copied into a job's private temporary directory so the original can stay read-only. Never commit account cookies.

## MP3 metadata

Each song stays in a temporary directory until conversion, cover embedding (when available), and ID3v2.3 tagging finish. The library and ZIP download then include it, even while the rest of a playlist is downloading. A failed or cancelled tagging step leaves any previous copy in place.

New MP3s use `Artist - Title.mp3` or just the title when the artist is unknown. A duplicate gets a suffix such as ` (2)` to protect the existing file. The app prefers the source's music fields and falls back to parsing the video title and channel. It removes common video labels, promotional links and leak tags while retaining remix names, guest credits and live versions.

**Look up MP3 tags and artwork** is off by default under Download settings. Enabling it sends the artist, title and duration of each new MP3 to [MusicBrainz](https://musicbrainz.org/doc/MusicBrainz_API/Search). A close duration and matching credits and title are required. A clear match can fill missing album, year and genre fields and replace the video thumbnail with a cover from the [Cover Art Archive](https://musicbrainz.org/doc/Cover_Art_Archive/API). Missing or ambiguous results and network errors leave local data in place. The setting is remembered in the current browser.

MP3 covers are center-cropped to a square after artwork selection and before the song appears. For example, a 1280 × 720 thumbnail becomes 720 × 720 without stretching. Square covers are preserved byte for byte. Songs without artwork stay coverless.

Use the pencil beside a song to edit tags, choose a filename or preview **Clean up** before saving. **Clean up MP3s** previews local changes for the library and lets you select which files to update. The editor and cleanup preview show any proposed cover crops. Saving applies them locally, even when only the cover needs updating. Saving a renamed song changes its download URL. Audio is copied without re-encoding.

## Unreleased music

Turn on **Unreleased music** in **Download settings** to use a recording search for new MP3s instead of the regular release lookup. The switch is off by default and remembered in this browser. You can group tracks without an album under **Unreleased**. This mode keeps the square source thumbnail and never takes release dates or album names from unofficial uploads.

The search sends the title and duration to [MusicBrainz](https://musicbrainz.org/doc/MusicBrainz_API/Search/RecordingSearch) and checks title and artist against [LRCLIB](https://lrclib.net/docs#api-v2-beta). Only track metadata is requested. Neither service receives audio. Matching includes standalone recordings, bootlegs and promotions. It requires the same title, matching artist credits and duration within four seconds. Artist aliases need corroboration. Ambiguous recordings or unavailable sources can leave the cleaned source tags unchanged. Use **Check unreleased track** in the song editor to preview a lookup without saving it.

**Remember corrections** in the editor is on by default. Only fields you change on save are remembered. Uncheck it for a one-off edit. Bulk cleanup does not train the library. Corrections take priority over catalog results on future downloads, including when online lookup is off. The app checks a local audio hash first, then accepts a unique artist and title match within two seconds for different encodings.

Corrections are shared by all users of the instance. The SQLite database in `mp3s/.metadata/corrections.sqlite3` survives Docker rebuilds and **Clear all**. It is excluded from library listings and ZIPs. To reset it, stop the app and move the database out of the media directory.

## Reliability and limitations

Downloads use separate temporary folders and absolute output paths. Errors, completion, and cancellation appear in the page. Cancellation is cooperative: it takes effect at the next downloader/postprocessor hook and may wait for network requests or FFmpeg. Finished files are retained. Jobs and their status history are lost on restart. Video selection requires an MP4-compatible source at the chosen resolution.

Some YouTube videos require a supported JavaScript runtime (such as Deno), authentication, or additional yt-dlp configuration; these are not bundled here. Live provider downloads need an integration check on the deployment host.

## Verification

```sh
.venv/bin/python -m unittest discover -s tests -v
```

Tests cover page rendering, settings propagation, invalid URLs, safe deletion, event streaming, ID3 tags, playlist visibility, cancellation and failure reporting.

## Suggested next functionality

1. A persistent queue with retry and a concurrency limit, so large playlists and restarts are manageable.
2. Library search, sorting, and storage usage.
3. A pre-download preview showing title, duration, available quality, and estimated size.
4. Authentication and request/network restrictions before any shared or remote deployment.

