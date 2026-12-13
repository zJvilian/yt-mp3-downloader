const $ = (sel) => document.querySelector(sel);
const audio = $('#audio');
const seek = $('#seek');
let data = JSON.parse($('#initial-data').textContent);
let currentTrack = null;
let seeking = false;

const toast = (message, variant = 'danger') => $('#toaster').create(message, { variant });

// ---- Confirm dialog (resolves true when the user confirms) ----
function confirmAction(message, okLabel = 'Delete') {
  const dialog = $('#confirm-dialog');
  $('#confirm-message').textContent = message;
  $('#confirm-ok').textContent = okLabel;
  dialog.open = true;
  return new Promise((resolve) => {
    const ok = () => { resolve(true); dialog.open = false; };
    $('#confirm-ok').addEventListener('click', ok, { once: true });
    dialog.addEventListener('wa-after-hide', () => { $('#confirm-ok').removeEventListener('click', ok); resolve(false); }, { once: true });
  });
}

async function post(url) {
  try {
    const res = await fetch(url, { method: 'POST' });
    const body = await res.json();
    if (!body.success) toast(body.error || 'Something went wrong.');
    return body.success;
  } catch {
    toast('Network error, please try again.');
    return false;
  }
}

// ---- Rendering ----
const formatTime = (s) => (isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}` : '0:00');

function trackLabel(name) {
  return data.mp3_labels?.[name] || name;
}

function renderFiles(type) {
  const list = $(`#${type}-list`);
  const files = data[`${type}_files`];
  $(`#${type}-count`).textContent = files.length;
  const signature = JSON.stringify([files, type === 'mp3' && data.mp3_labels]);
  if (list.dataset.files === signature) return; // unchanged, keep DOM and focus
  list.dataset.files = signature;
  if (type === 'mp3' && currentTrack) $('#now-playing').textContent = trackLabel(currentTrack);
  list.replaceChildren(...files.map((name) => {
    const row = $('#file-row').content.firstElementChild.cloneNode(true);
    row.dataset.name = name;
    if (type !== 'mp3') row.querySelector('[data-action="edit"]').remove();
    row.querySelector('.row-name').textContent = type === 'mp3' ? trackLabel(name) : name;
    row.querySelector('.row-name').title = name;
    row.querySelector('.row-download').href = `/${type}s/${encodeURIComponent(name)}`;
    row.querySelector('.row-download').download = name;
    return row;
  }));
  if (!files.length) {
    const empty = document.createElement('li');
    empty.className = 'empty';
    empty.textContent = type === 'mp3' ? 'No audio yet. Paste a link above to get started.' : 'No videos yet.';
    list.append(empty);
  }
  syncPlayingState();
}

function renderActive() {
  const jobs = Object.entries(data.active_downloads);
  const running = jobs.filter(([, job]) => job.status === 'downloading');
  $('#active-section').hidden = !running.length;
  $('#active-list').replaceChildren(...running.map(([id, job]) => {
    const row = $('#active-row').content.firstElementChild.cloneNode(true);
    row.dataset.id = id;
    row.querySelector('.row-name').textContent = job.url;
    row.querySelector('wa-tag').textContent = `${job.format.toUpperCase()} · ${job.current}/${job.total}`;
    const bar = row.querySelector('wa-progress-bar');
    bar.label = `Downloading ${job.url}`;
    if (job.total === '?' || !job.current) bar.indeterminate = true;
    else bar.value = (job.current / job.total) * 100;
    return row;
  }));
  $('#job-status').replaceChildren(...jobs.filter(([, job]) => job.status === 'failed').map(([, job]) => {
    const callout = document.createElement('wa-callout');
    callout.variant = 'danger';
    callout.size = 's';
    callout.textContent = `Download failed: ${job.error || job.url}`;
    return callout;
  }));
}

function render(next) {
  data = next;
  renderFiles('mp3');
  renderFiles('mp4');
  renderActive();
}

// ---- Audio player ----
function syncPlayingState() {
  const playing = !audio.paused;
  $('#play wa-icon').name = playing ? 'pause' : 'play';
  document.querySelectorAll('#mp3-list .row').forEach((row) => {
    const active = row.dataset.name === currentTrack;
    row.classList.toggle('playing', active);
    row.querySelector('.row-play wa-icon').name = active && playing ? 'pause' : 'play';
  });
}

function playTrack(name) {
  if (name === currentTrack) return audio.paused ? audio.play() : audio.pause();
  currentTrack = name;
  audio.src = `/mp3s/${encodeURIComponent(name)}`;
  $('#now-playing').textContent = trackLabel(name);
  $('#player').hidden = false;
  audio.play().catch(() => toast('Unable to play this file.'));
}

function step(delta) {
  const files = data.mp3_files;
  const next = files[files.indexOf(currentTrack) + delta];
  if (next) playTrack(next);
}

['play', 'pause', 'ended'].forEach((ev) => audio.addEventListener(ev, syncPlayingState));
audio.addEventListener('loadedmetadata', () => {
  seek.max = audio.duration || 1;
  $('#time-total').textContent = formatTime(audio.duration);
});
audio.addEventListener('timeupdate', () => {
  if (!seeking) seek.value = audio.currentTime;
  $('#time-current').textContent = formatTime(audio.currentTime);
});
seek.addEventListener('input', () => { seeking = true; $('#time-current').textContent = formatTime(seek.value); });
seek.addEventListener('change', () => { audio.currentTime = seek.value; seeking = false; });
$('#volume').addEventListener('input', (e) => { audio.volume = e.target.value / 100; audio.muted = false; });
audio.addEventListener('volumechange', () => {
  $('#mute wa-icon').name = audio.muted || audio.volume === 0 ? 'volume-xmark' : 'volume-high';
});
$('#mute').addEventListener('click', () => { audio.muted = !audio.muted; });
$('#play').addEventListener('click', () => (audio.paused ? audio.play() : audio.pause()));
$('#prev').addEventListener('click', () => step(-1));
$('#next').addEventListener('click', () => step(1));

// ---- Video ----
function playVideo(name) {
  const dialog = $('#video-dialog');
  $('#video').src = `/mp4s/${encodeURIComponent(name)}`;
  dialog.label = name;
  dialog.open = true;
  audio.pause();
  $('#video').play().catch(() => {});
}
$('#video-dialog').addEventListener('wa-hide', () => $('#video').pause());

// ---- MP3 editor and cleanup preview ----
const form = $('#song-form');
const songURL = name => `/api/mp3/${encodeURIComponent(name)}`;
let editing;
let cleanupItems = [];

async function requestJSON(url, body) {
  const res = await fetch(url, body ? {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  } : { cache: 'no-store' });
  const result = await res.json();
  if (!res.ok) throw new Error(result.error || 'Unable to update the library.');
  return result;
}

function filenameHint() {
  const { artist, title, filename } = form.elements;
  filename.placeholder = [artist.value.trim(), title.value.trim()].filter(Boolean).join(' - ') + '.mp3';
}

function fillSong(fields) {
  for (const [key, value] of Object.entries(fields)) form.elements[key].value = value;
  form.elements.filename.value = '';
  filenameHint();
}

function coverHint(item) {
  return item.crops.map(({width, height, side}) =>
    `Center-crop cover from ${width} × ${height} to ${side} × ${side} px`
  ).join(' · ');
}

async function editSong(name) {
  try {
    editing = await requestJSON(songURL(name));
    fillSong(editing.fields);
    $('#edit-cover').textContent = coverHint(editing);
    $('#edit-error').textContent = '';
    $('#lookup-status').textContent = 'Check artist, title and duration with MusicBrainz and LRCLIB.';
    $('#remember-tags').checked = true;
    $('#song-dialog').open = true;
  } catch (error) { toast(error.message); }
}

async function saveSong(item, fields, filename = '', remember = false) {
  const result = await requestJSON(songURL(item.name), { revision: item.revision, fields, filename, remember });
  if (result.warning) toast(result.warning, 'warning');
  if (currentTrack === item.name && result.name !== currentTrack) {
    const position = audio.currentTime;
    const resume = !audio.paused;
    currentTrack = result.name;
    audio.src = `/mp3s/${encodeURIComponent(currentTrack)}`;
    audio.currentTime = position;
    if (resume) audio.play().catch(() => toast('Unable to resume playback.'));
    $('#now-playing').textContent = trackLabel(currentTrack);
    syncPlayingState();
  }
  return result.name;
}

form.addEventListener('input', filenameHint);
$('#clean-song').addEventListener('click', () => {
  for (const [key, value] of Object.entries(editing.cleaned)) {
    if (form.elements[key].value === editing.fields[key]) form.elements[key].value = value;
  }
  filenameHint();
});
$('#lookup-song').addEventListener('click', async () => {
  const song = editing;
  const status = $('#lookup-status');
  const button = $('#lookup-song');
  const values = Object.fromEntries(new FormData(form));
  if (!values.artist.trim() || !values.title.trim()) {
    status.textContent = 'Enter both an artist and a title first.';
    return;
  }
  button.loading = true;
  status.textContent = 'Checking MusicBrainz and LRCLIB…';
  try {
    const { fields, sources } = await requestJSON(songURL(song.name), {
      action: 'lookup', revision: song.revision, artist: values.artist, title: values.title
    });
    if (editing !== song) return;
    if (form.elements.title.value !== values.title || form.elements.artist.value !== values.artist) {
      status.textContent = 'Details changed. Check again to update suggestions.';
      return;
    }
    let changed = false;
    for (const [key, value] of Object.entries(fields)) {
      if (key === 'genre' && form.elements.genre.value) continue;
      if (value !== values[key]) {
        form.elements[key].value = value;
        changed = true;
      }
    }
    if (fields.artist && form.elements.album_artist.value === values.artist) {
      form.elements.album_artist.value = fields.artist;
    }
    filenameHint();
    status.textContent = sources.length
      ? `${sources.join(' and ')} · ${changed ? 'Review suggestions before saving.' : 'Details already match.'}`
      : 'No reliable match. Your details are unchanged.';
  } catch (error) {
    if (editing === song) status.textContent = error.message;
  } finally { button.loading = false; }
});
$('#save-song').addEventListener('click', () => form.requestSubmit());
form.addEventListener('submit', async e => {
  e.preventDefault();
  if ($('#save-song').loading) return;
  const { filename, ...fields } = Object.fromEntries(new FormData(form));
  $('#save-song').loading = true;
  try {
    const saved = await saveSong(editing, fields, filename, $('#remember-tags').checked);
    $('#song-dialog').open = false;
    toast(`Saved ${saved}`, 'success');
  } catch (error) {
    $('#edit-error').textContent = error.message;
  } finally { $('#save-song').loading = false; }
});

const cleanupList = $('#cleanup-list');
const applyCleanup = $('#apply-cleanup');
const cleanupStatus = $('#cleanup-status');

function cleanupRow(item, index) {
  const row = document.createElement('label');
  const box = document.createElement('input');
  box.type = 'checkbox';
  box.value = index;
  box.checked = true;
  const description = document.createElement('span');
  const before = document.createElement('small');
  before.textContent = item.name;
  const after = document.createElement('strong');
  after.textContent = item.proposed;
  if (item.name !== item.proposed) description.append(before);
  description.append(after);
  if (item.crops.length) {
    const cover = document.createElement('small');
    cover.textContent = coverHint(item);
    description.append(cover);
  }
  for (const key of Object.keys(item.cleaned)) {
    if (item.fields[key] === item.cleaned[key]) continue;
    const detail = document.createElement('small');
    detail.textContent = `${key.replace('_', ' ')} · ${item.fields[key] || '—'} → ${item.cleaned[key]}`;
    description.append(detail);
  }
  row.append(box, description);
  return row;
}

cleanupList.addEventListener('change', () => {
  applyCleanup.disabled = !cleanupList.querySelector(':checked');
});
$('#clean-library').addEventListener('click', async () => {
  const button = $('#clean-library');
  button.loading = true;
  try {
    const { changes, skipped } = await requestJSON('/api/cleanup');
    cleanupItems = changes;
    cleanupList.replaceChildren(...changes.map(cleanupRow));
    cleanupStatus.textContent = (changes.length
      ? 'Review names, tags and square cover crops. Duplicates get a number.'
      : 'No changes needed.') + (skipped.length ? ` Skipped ${skipped.length} unreadable files.` : '');
    applyCleanup.disabled = !changes.length;
    $('#cleanup-dialog').open = true;
  } catch (error) { toast(error.message); }
  finally { button.loading = false; }
});
applyCleanup.addEventListener('click', async () => {
  const boxes = [...cleanupList.querySelectorAll(':checked')];
  if (!boxes.length || applyCleanup.loading) return;
  applyCleanup.loading = true;
  $('#clean-library').disabled = true;
  let saved = 0;
  let failed = 0;
  for (const box of boxes) {
    const item = cleanupItems[box.value];
    cleanupStatus.textContent = `Updating ${saved + failed + 1} of ${boxes.length}…`;
    try {
      await saveSong(item, item.cleaned);
      box.closest('label').remove();
      saved++;
    } catch (error) {
      failed++;
      box.nextElementSibling.append(document.createTextNode(error.message));
    }
  }
  applyCleanup.loading = false;
  $('#clean-library').disabled = false;
  const summary = `Updated ${saved} of ${boxes.length} songs.`;
  cleanupStatus.textContent = summary;
  if (!failed) $('#cleanup-dialog').open = false;
  toast(summary, failed ? 'warning' : 'success');
});

// ---- Row actions (one delegated listener per list) ----
document.querySelectorAll('#mp3-list, #mp4-list').forEach((list) => list.addEventListener('click', async (e) => {
  const button = e.target.closest('[data-action]');
  if (!button) return;
  const name = button.closest('.row').dataset.name;
  const type = list.dataset.type;
  if (button.dataset.action === 'edit') return editSong(name);
  if (button.dataset.action === 'play') return type === 'mp3' ? playTrack(name) : playVideo(name);
  if (await confirmAction(`Delete “${name}”? This cannot be undone.`)) {
    if (await post(`/delete/${type}/${encodeURIComponent(name)}`)) button.closest('.row').remove();
  }
}));

$('#active-list').addEventListener('click', async (e) => {
  const button = e.target.closest('[data-action="cancel"]');
  if (button && await confirmAction('Cancel this download?', 'Cancel download')) {
    await post(`/cancel/${button.closest('.row').dataset.id}`);
  }
});

$('#download-all').addEventListener('click', () => {
  const type = $('#library').active || 'mp3';
  if (!data[`${type}_files`].length) return toast(`No ${type === 'mp3' ? 'audio' : 'videos'} to download.`, 'neutral');
  location.href = `/download-all/${type}`;  // attachment response, so the page stays put
});

$('#clear-all').addEventListener('click', async () => {
  if (await confirmAction('Delete ALL downloaded audio and video files? This cannot be undone.', 'Delete everything')) {
    if (await post('/clear')) toast('Library cleared.', 'success');
  }
});

// ---- Theme ----
$('#theme-toggle').addEventListener('click', () => {
  const dark = document.documentElement.classList.toggle('wa-dark');
  try { localStorage.setItem('theme', dark ? 'dark' : 'light'); } catch {}
});

// ---- Download settings, remembered in this browser ----
document.querySelectorAll('[data-persist]').forEach((el) => {
  const key = `download-${el.getAttribute('name')}`;
  const prop = el.localName === 'wa-switch' ? 'checked' : 'value';
  try {
    const saved = localStorage.getItem(key);
    if (saved !== null && prop === 'checked') el.checked = saved === 'true';
    else if (saved !== null && el.querySelector(`[value="${CSS.escape(saved)}"]`)) el.value = saved;
  } catch { /* storage disabled: preferences are optional */ }
  el.addEventListener('change', () => { try { localStorage.setItem(key, el[prop]); } catch {} });
});

function syncLookupSettings() {
  const enabled = $('#unreleased').checked;
  $('#official-lookup').disabled = enabled;
  $('#unreleased-options').hidden = !enabled;
}
$('#unreleased').addEventListener('change', syncLookupSettings);
syncLookupSettings();

// ---- Live updates: SSE, falling back to polling ----
render(data);
const source = new EventSource('/events');
source.onmessage = (e) => {
  const msg = JSON.parse(e.data);
  if (msg.type !== 'heartbeat') render(msg);
};
source.onerror = () => {
  source.close();
  setInterval(() => fetch('/api/file-list').then((r) => r.json()).then(render).catch(() => {}), 1000);
};
