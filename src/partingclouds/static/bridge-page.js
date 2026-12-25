// The /bridge page. Two modes:
//  - opened directly: shows how to install the bookmarklet;
//  - opened by the bookmarklet from an icloud.com tab: acts as the receiver. Start tells the
//    tab to begin; then this page relays the client's calls to this server.
// The client code lives inside the bookmarklet: icloud.com's CSP forbids eval, and bookmarklet
// code is exempt from page CSP. Messages are accepted only from iCloud origins and only from
// the window that opened us.

const TOKEN = document.querySelector('meta[name="partingclouds-token"]').content;
const BRIDGE_ENABLED = document.querySelector('meta[name="partingclouds-bridge"]').content === '1';
const ICLOUD_ORIGINS = ['https://www.icloud.com', 'https://icloud.com'];
const $ = (selector) => document.querySelector(selector);

function stripComments(code) {
  // Only whole-line comments are used in bridge-client.js, so this is safe.
  return code.split('\n').filter((line) => !/^\s*\/\//.test(line)).join('\n');
}

function bookmarkletSource(serverOrigin, clientCode) {
  return `(()=>{const O=${JSON.stringify(serverOrigin)};` +
    `if(!/^https:\\/\\/(www\\.)?icloud\\.com$/.test(location.origin)){alert('PartingClouds: open https://www.icloud.com/photos, sign in, and click this bookmark there.');return}` +
    `if(window.__partingcloudsBridge){alert('PartingClouds: a sync is already running in this tab.');return}` +
    `const run=(receiver,origin,options)=>{\n${stripComments(clientCode)}\n};` +
    `const w=window.open(O+'/bridge','partingclouds-bridge','width=600,height=780');` +
    `if(!w){alert('PartingClouds: allow pop-ups for icloud.com, then click the bookmark again.');return}` +
    `const h=e=>{if(e.origin!==O||e.source!==w||!e.data||e.data.type!=='partingclouds:start')return;` +
    `removeEventListener('message',h);window.__partingcloudsBridge=true;` +
    `try{run(w,O,e.data.options||{})}` +
    `catch(err){window.__partingcloudsBridge=false;alert('PartingClouds: the bridge failed to start: '+err)}};` +
    `addEventListener('message',h)})()`;
}

// --- setup mode ----------------------------------------------------------------

const BOOKMARK_KEY = 'partingclouds-bookmark';
const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

async function sha256(text) {
  if (!crypto.subtle) return text.length.toString(16);
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest).slice(0, 8), (b) => b.toString(16).padStart(2, '0')).join('');
}

async function settingsCall(method, params = {}) {
  const res = await fetch(`/settings/api/${method}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-PartingClouds-Token': TOKEN },
    body: JSON.stringify(params),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function folderStatus(message, kind = '') {
  const el = $('#folder-status');
  el.hidden = !message;
  el.className = `note ${kind}`;
  el.textContent = message;
}

async function setFolder(folder) {
  folderStatus('Saving…');
  try {
    const result = await settingsCall('set_library', { folder });
    $('#library-path').textContent = result.library;
    folderStatus(result.existing
      ? 'Done. That folder already has a PartingClouds library, so new albums are added to it.'
      : 'Done. New albums will be saved there.', 'ok');
  } catch (err) {
    folderStatus(`Couldn't use that folder: ${err.message}`, 'error');
  }
}

async function setUpFolderStep() {
  let settings;
  try {
    const res = await fetch('/api/settings', { cache: 'no-store' });
    if (!res.ok) return;
    settings = await res.json();
  } catch (_) {
    return;
  }
  $('#step-folder').hidden = false;
  $('#library-path').textContent = settings.library;
  $('#awake-note').hidden = !settings.keeps_awake;
  if (!settings.can_change) {
    $('#type-folder').hidden = true;
    folderStatus('This folder was set when PartingClouds was started, so it can\'t be changed here.');
    return;
  }
  if (settings.can_choose) {
    $('#choose-folder').hidden = false;
    $('#choose-folder').addEventListener('click', async () => {
      $('#choose-folder').disabled = true;
      folderStatus('A folder picker has opened. It may be behind this window.');
      try {
        const { folder } = await settingsCall('choose_folder');
        if (folder) await setFolder(folder);
        else folderStatus('');
      } catch (err) {
        folderStatus(err.message, 'error');
      } finally {
        $('#choose-folder').disabled = false;
      }
    });
  }
  $('#folder-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const folder = $('#folder-input').value.trim();
    if (folder) setFolder(folder);
  });
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {
    const input = $('#bookmarklet-code');
    input.focus();
    input.select();
    return document.execCommand && document.execCommand('copy');
  }
}

async function showInstall() {
  $('#install').hidden = false;
  $('#origin').textContent = location.origin;
  if (!isMac) {
    $('#bar-keys').textContent = 'Ctrl Shift B';
    $('#bookmark-keys').textContent = 'Ctrl D';
  }
  setUpFolderStep();

  const res = await fetch('/static/bridge-client.js', { cache: 'no-store' });
  if (!res.ok) {
    $('#bookmarklet').textContent = 'Couldn\'t build the button. Reload this page.';
    return;
  }
  const href = 'javascript:' + encodeURIComponent(bookmarkletSource(location.origin, await res.text()));
  const version = await sha256(href);
  const remember = () => localStorage.setItem(BOOKMARK_KEY, version);
  const saved = localStorage.getItem(BOOKMARK_KEY);
  $('#update-banner').hidden = !saved || saved === version;

  const button = $('#bookmarklet');
  button.href = href;
  button.addEventListener('dragstart', remember);
  button.addEventListener('click', (e) => {
    e.preventDefault();
    alert('Drag this button up to your bookmarks bar instead of clicking it. Then click it on icloud.com.');
  });

  $('#bookmarklet-code').value = href;
  $('#bookmarklet-code').addEventListener('focus', (e) => e.target.select());
  $('#copy-code').addEventListener('click', async () => {
    const ok = await copyText(href);
    if (ok) remember();
    $('#copy-code').textContent = ok ? 'Copied!' : (isMac ? 'Press ⌘C' : 'Press Ctrl+C');
    setTimeout(() => { $('#copy-code').textContent = 'Copy'; }, 2000);
  });
}

// --- receiver mode -----------------------------------------------------------

let running = false;

function log(message) {
  const li = document.createElement('li');
  li.textContent = `${new Date().toLocaleTimeString()}  ${message}`;
  $('#log').appendChild(li);
  // A long sync logs thousands of lines; keep the latest ones.
  while ($('#log').children.length > 500) $('#log').firstElementChild.remove();
  $('#log').scrollTop = $('#log').scrollHeight;
}

function status(message, kind = '') {
  const el = $('#status');
  el.hidden = false;
  el.className = `status ${kind}`;
  el.textContent = message;
}

function recordAlbumResult(result) {
  const li = document.createElement('li');
  li.className = result.status === 'ok' ? '' : 'partial';
  const parts = [`${result.seen} items`, `${result.downloaded} new files`,
    `${result.comments_new} new comments/likes`];
  if (result.removed) parts.push(`${result.removed} removed upstream`);
  li.textContent = `${result.status === 'ok' ? '✓' : '!'} ${result.title}: ${parts.join(', ')}`;
  if (result.errors && result.errors.length) li.title = result.errors.join('\n');
  $('#albums-done').appendChild(li);
  for (const error of result.errors || []) log(`  ${result.title}: ${error}`);
}

function describe(method, params, reply) {
  if (!reply.ok) {
    log(`${method} failed: ${reply.error}`);
    return;
  }
  const result = reply.result || {};
  if (method === 'log' && params.msg) {
    log(params.msg);
    status(params.msg);
  } else if (method === 'plan') {
    const message = `${result.sync.length} album(s) to sync, ${result.unchanged} unchanged` +
      (result.skipped.length ? `, ${result.skipped.length} skipped` : '') +
      (result.not_selected ? `, ${result.not_selected} filtered out` : '');
    log(message);
    status(message);
    for (const s of result.skipped) log(`  skipped ${s.title}: ${s.reason}`);
    if (!result.sync.length && !result.unchanged && !result.skipped.length && result.not_selected && params.filter) {
      log(`No album name contains "${params.filter}". Check the spelling in the "Only albums whose name contains" box, or clear it to sync everything.`);
    }
  } else if (method === 'album_end') {
    recordAlbumResult(result);
  } else if (method === 'done') {
    running = false;
    if (params.error) {
      status(`Stopped: ${params.error}`, 'error');
      log(`Stopped: ${params.error}`);
    } else {
      status('Finished. You can close this window and open the viewer.', 'done');
      log('Finished.');
    }
  }
}

async function relay(event) {
  if (event.source !== window.opener || !ICLOUD_ORIGINS.includes(event.origin)) return;
  const message = event.data;
  if (!message || message.type !== 'partingclouds:rpc' || typeof message.method !== 'string') return;
  clearTimeout(startTimer);
  lastHeard = Date.now();
  if (stalled) { stalled = false; log('The iCloud tab is responding again.'); }
  let reply;
  try {
    const res = await fetch(`/bridge/api/${encodeURIComponent(message.method)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-PartingClouds-Token': TOKEN },
      body: JSON.stringify(message.params || {}),
    });
    const data = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
    reply = res.ok ? { ok: true, result: data } : { ok: false, error: data.error || `HTTP ${res.status}` };
  } catch (err) {
    reply = { ok: false, error: `PartingClouds server unreachable: ${err.message}` };
  }
  describe(message.method, message.params || {}, reply);
  event.source.postMessage({ type: 'partingclouds:rpc-result', id: message.id, ...reply }, event.origin);
}

let startTimer = null;

// Browsers can pause or unload a background tab (for example when the screen turns off), and
// the script in it stops without a word. Normal gaps between messages are a few minutes at most.
const STALL_MS = 10 * 60000;
let lastHeard = 0;
let stalled = false;

setInterval(() => {
  if (!running || !lastHeard || stalled || Date.now() - lastHeard < STALL_MS) return;
  stalled = true;
  const minutes = Math.round((Date.now() - lastHeard) / 60000);
  const message = `No word from the iCloud tab for ${minutes} minutes. The browser may have paused or ` +
    'reloaded it, which can happen when the screen turns off. To pick up where it stopped: reload ' +
    'icloud.com/photos, click the PartingClouds sync bookmark again, and press Start. Finished albums ' +
    'are skipped and saved files are not downloaded again.';
  status(message, 'error');
  log(message);
}, 30000);

function start() {
  $('#start').disabled = true;
  const options = { filter: $('#filter').value.trim(), full: $('#full').checked };
  running = true;
  lastHeard = Date.now();
  stalled = false;
  // Only one of these matches the opener's origin; the other is dropped by the browser.
  for (const target of ICLOUD_ORIGINS) window.opener.postMessage({ type: 'partingclouds:start', options }, target);
  $('#setup').hidden = true;
  status('Starting in your iCloud tab…');
  log('Asked the iCloud tab to start.');
  // An older bookmark waits for a different message and never answers.
  startTimer = setTimeout(() => {
    status('The iCloud tab did not respond. Your bookmark may be from an older PartingClouds: open ' +
      `${location.origin}/bridge in a normal tab, drag the new button to your bookmarks bar ` +
      'to replace the old one, then reload icloud.com and click it again.', 'error');
  }, 15000);
}

function showReceiver() {
  $('#receiver').hidden = false;
  window.addEventListener('message', relay);
  $('#start').addEventListener('click', start);
  window.addEventListener('beforeunload', (e) => {
    if (running) { e.preventDefault(); e.returnValue = ''; }
  });
}

if (!BRIDGE_ENABLED) {
  $('#disabled').hidden = false;
} else if (window.opener) {
  showReceiver();
} else {
  showInstall();
}
