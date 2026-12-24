// partingclouds bridge client. Runs inside the user's signed-in https://www.icloud.com tab.
// This file is the body of a function the /bridge page embeds in the bookmarklet itself
// (icloud.com's CSP forbids eval, but bookmarklet code is exempt from page CSP). Free names:
//
//   receiver: the partingclouds /bridge window (on http://127.0.0.1:<port>)
//   origin:   that window's origin
//   options:  { filter, full }
//
// Keep comments on their own lines: the page strips them when building the bookmarklet.
// It makes READ-ONLY calls to Apple's shared-album service with the tab's own session and
// passes the results to partingclouds with postMessage. Cookies, passwords and tokens are never
// read or sent. The only identifiers sent are album/item/person ids and member names;
// member emails and phone numbers are dropped here, before anything leaves the tab.

const PROTOCOL = 4;
const READ_ONLY_OPS = new Set([
  'webgetalbumslist', 'webgetsharinginfos', 'webgetassetcount', 'webgetassets', 'getcomments',
]);
// Apple takes about a minute per listing call whatever its size (50 and 200 items alike, live
// 2026-12-15), so pages start big and grow while Apple keeps up.
const PAGE_SIZE = 200;
const MIN_PAGE_SIZE = 50;
const MAX_PAGE_SIZE = 1000;
const SAVE_BATCH = 100;  // items handed to partingclouds per request
const COMMENT_CONCURRENCY = 8;
// Apple takes ~70 s to list albums.
const LIST_TIMEOUT_MS = 180000;
const CALL_TIMEOUT_MS = 60000;
// Very large albums can take Apple minutes to count or page.
const ALBUM_TIMEOUT_MS = 240000;
// How long to wait for the PartingClouds window to answer. album_items downloads a page of files first.
const RPC_TIMEOUT_MS = { album_items: 30 * 60000 };
const DEFAULT_RPC_TIMEOUT_MS = 2 * 60000;

const done = () => { window.__partingcloudsBridge = false; };

// --- talking to partingclouds ---------------------------------------------------

let nextId = 1;
const pending = new Map();

function onReply(event) {
  if (event.origin !== origin || event.source !== receiver) return;
  const msg = event.data;
  if (!msg || msg.type !== 'partingclouds:rpc-result' || !pending.has(msg.id)) return;
  const { resolve, reject } = pending.get(msg.id);
  pending.delete(msg.id);
  if (msg.ok) resolve(msg.result); else reject(new Error(msg.error || 'PartingClouds error'));
}
window.addEventListener('message', onReply);

function rpc(method, params = {}) {
  return new Promise((resolve, reject) => {
    if (receiver.closed) { reject(new Error('the PartingClouds window was closed')); return; }
    const id = nextId++;
    const deadline = Date.now() + (RPC_TIMEOUT_MS[method] || DEFAULT_RPC_TIMEOUT_MS);
    const fail = (message) => {
      if (!pending.has(id)) return;
      pending.delete(id);
      clearInterval(watch);
      reject(new Error(message));
    };
    const watch = setInterval(() => {
      if (receiver.closed) fail('the PartingClouds window was closed');
      else if (Date.now() > deadline) fail(`the PartingClouds window did not answer ${method}`);
    }, 2000);
    pending.set(id, {
      resolve: (v) => { clearInterval(watch); resolve(v); },
      reject: (e) => { clearInterval(watch); reject(e); },
    });
    receiver.postMessage({ type: 'partingclouds:rpc', id, method, params }, origin);
  });
}

const say = (msg) => rpc('log', { msg }).catch(() => {});

// --- talking to iCloud ---------------------------------------------------------

class SessionError extends Error {}

function findClientParams() {
  // The web app adds these to every request; reuse them so our calls look like its own.
  const windows = [window];
  for (const frame of document.querySelectorAll('iframe')) {
    try { if (frame.contentWindow && frame.contentWindow.performance) windows.push(frame.contentWindow); } catch (_) {}
  }
  for (const w of windows) {
    let entries = [];
    try { entries = w.performance.getEntriesByType('resource'); } catch (_) {}
    for (let i = entries.length - 1; i >= 0; i--) {
      if (!/[?&]clientBuildNumber=/.test(entries[i].name)) continue;
      const q = new URL(entries[i].name).searchParams;
      const out = {};
      for (const key of ['clientBuildNumber', 'clientMasteringNumber', 'clientId']) {
        if (q.get(key)) out[key] = q.get(key);
      }
      if (out.clientId) return out;
    }
  }
  return { clientId: (crypto.randomUUID ? crypto.randomUUID() : String(Date.now())).toUpperCase() };
}

async function post(url, payload, timeoutMs) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const res = await fetch(url, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'text/plain;charset=UTF-8' },
      body: JSON.stringify(payload || {}),
      signal: controller.signal,
    });
    if (res.status === 401 || res.status === 403 || res.status === 421) {
      throw new SessionError('iCloud session expired or not signed in: reload icloud.com, sign in, and run the bookmark again');
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } catch (err) {
    if (err.name === 'AbortError') throw new Error(`timed out after ${Math.round(timeoutMs / 1000)} s`);
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

async function connect() {
  const params = findClientParams();
  const qs = new URLSearchParams(params);
  const info = await post(`https://setup.icloud.com/setup/ws/1/validate?${qs}`, {}, CALL_TIMEOUT_MS);
  const dsid = info && info.dsInfo && info.dsInfo.dsid;
  const service = info && info.webservices && info.webservices.sharedstreams;
  if (!dsid || !service || !service.url) {
    throw new SessionError('not signed in to iCloud in this tab (sign in at icloud.com/photos, then run the bookmark again)');
  }
  qs.set('dsid', dsid);
  const accountBase = `${service.url.replace(/\/$/, '')}/${dsid}/sharedstreams/`;

  const call = async (base, op, payload, timeoutMs = CALL_TIMEOUT_MS) => {
    if (!READ_ONLY_OPS.has(op)) throw new Error(`refusing non-read-only operation ${op}`);
    if (!/^https:\/\/[a-z0-9-]+\.icloud\.com(:443)?\//.test(base)) throw new Error('unexpected album location');
    try {
      return await post(`${base}${op}?${qs}`, payload, timeoutMs);
    } catch (err) {
      if (err instanceof SessionError) throw err;
      throw new Error(`${op}: ${err.message}`);
    }
  };
  return { call, accountBase, myName: info.dsInfo.fullName || null };
}

async function withRetry(fn, attempts = 3, label = '') {
  let last;
  for (let i = 0; i < attempts; i++) {
    try { return await fn(); } catch (err) {
      if (err instanceof SessionError) throw err;
      last = err;
      // Saying so also tells the PartingClouds window the tab is still alive.
      if (label && i + 1 < attempts) say(`${label}: ${err.message}; trying again (${i + 2} of ${attempts})…`);
      await new Promise((r) => setTimeout(r, 1000 * (i + 1)));
    }
  }
  throw last;
}

// Keep only what partingclouds stores: ids and names. No emails, no phone numbers.
const person = (p) => p && p.personid ? {
  personid: String(p.personid),
  firstname: p.firstname || null,
  lastname: p.lastname || null,
  fullname: p.fullname || null,
} : null;

// --- one album -------------------------------------------------------------------

async function mapLimit(items, limit, fn) {
  const out = new Array(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const i = next++;
      out[i] = await fn(items[i]);
    }
  };
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker));
  return out;
}

async function syncAlbum(api, album, people) {
  const guid = album.albumguid;
  const base = album.albumlocation;
  const begun = await rpc('album_begin', { albumguid: guid, people });
  // Items whose comments an interrupted run read in the last day: not asked for again.
  const recent = new Set((begun && begun.recent) || []);

  let complete = false;
  let error = null;
  try {
    await say(`${album.name}: counting items…`);
    if (recent.size) {
      await say(`${album.name}: picking up where the last run stopped; ${recent.size} items were checked recently`);
    }
    // The count only checks completeness. If Apple can't count a big album in time, page
    // until it returns an empty page instead.
    let total = null;
    try {
      const countReply = await withRetry(
        () => api.call(base, 'webgetassetcount', { albumguid: guid }, ALBUM_TIMEOUT_MS), 2, album.name);
      total = Number(countReply.albumassetcount) || 0;
    } catch (err) {
      if (err instanceof SessionError) throw err;
      await say(`${album.name}: could not count items (${err.message}); reading pages until the end`);
    }
    let offset = 0;
    let seen = 0;
    let reachedEnd = false;
    let newFiles = 0;
    let pageSize = PAGE_SIZE;
    let pageCap = MAX_PAGE_SIZE;  // lowered when a big page fails
    while (total === null || offset < total) {
      // Apple's "limit" is the end of the range (exclusive), not a page size.
      const listPage = (size) => api.call(base, 'webgetassets', {
        albumguid: guid, offset: String(offset), limit: String(offset + size), albumctag: album.albumctag,
      }, ALBUM_TIMEOUT_MS);
      const started = Date.now();
      let page;
      try {
        page = await listPage(pageSize);
      } catch (err) {
        if (err instanceof SessionError) throw err;
        if (pageSize > MIN_PAGE_SIZE) {
          pageSize = Math.max(MIN_PAGE_SIZE, Math.floor(pageSize / 2));
          pageCap = pageSize;
          await say(`${album.name}: ${err.message}; trying smaller pages (${pageSize})`);
          continue;
        }
        await say(`${album.name}: ${err.message}; trying again…`);
        page = await withRetry(() => listPage(pageSize), 2, album.name);
      }
      const pageSecs = Math.round((Date.now() - started) / 1000);
      const records = (page.records || []).filter((r) => r && (r.recordType === 'CPLAsset' || r.recordType === 'CPLMaster'));
      const assets = records.filter((r) => r.recordType === 'CPLAsset');
      if (!assets.length) { reachedEnd = true; break; }

      seen += assets.length;
      offset += assets.length;
      await say(`${album.name}: listed ${seen} of ${total === null ? '?' : total}` +
        (seen > assets.length ? ` (${assets.length} more in ${pageSecs} s)` : ` in ${pageSecs} s`));
      // Save in small batches: comments, then files, while the page's download links are fresh.
      const masters = new Map(records.filter((r) => r.recordType === 'CPLMaster').map((r) => [r.recordName, r]));
      const masterOf = (asset) => {
        const ref = asset.fields && asset.fields.masterRef && asset.fields.masterRef.value;
        return ref && masters.get(ref.recordName);
      };
      let done = seen - assets.length;
      for (let i = 0; i < assets.length; i += SAVE_BATCH) {
        const batch = assets.slice(i, i + SAVE_BATCH);
        const batchRecords = [];
        batch.forEach((asset) => { batchRecords.push(asset); const m = masterOf(asset); if (m) batchRecords.push(m); });
        const reused = batch.filter((asset) => recent.has(asset.recordName)).map((asset) => asset.recordName);
        const toRead = batch.filter((asset) => !recent.has(asset.recordName));
        const commentLists = await mapLimit(toRead, COMMENT_CONCURRENCY, async (asset) => {
          try {
            const reply = await withRetry(() => api.call(base, 'getcomments', { albumguid: guid, assetguid: asset.recordName }));
            return (reply.comments || []).map((c) => ({
              personid: c.personid, comment: c.comment, commenttype: c.commenttype,
              commentposition: c.commentposition, commenttimestamp: c.commenttimestamp,
              commentservertimestamp: c.commentservertimestamp, iscaption: c.iscaption,
              isbatchcomment: c.isbatchcomment,
              firstname: c.firstname, lastname: c.lastname, fullname: c.fullname,
            }));
          } catch (err) {
            if (err instanceof SessionError) throw err;
            // partingclouds records this item as incomplete.
            return null;
          }
        });
        const comments = {};
        toRead.forEach((asset, j) => { comments[asset.recordName] = commentLists[j]; });

        // partingclouds downloads this batch's files before answering.
        const saved = await rpc('album_items', { albumguid: guid, records: batchRecords, comments, reused });
        newFiles += (saved && saved.downloaded) || 0;
        done += batch.length;
        await say(`${album.name}: ${done} of ${total === null ? '?' : total} checked · ${newFiles} new file${newFiles === 1 ? '' : 's'} saved`);
      }
      // Each listing call costs Apple about the same whatever its size, so a big album goes
      // faster in bigger pages. Grow while full pages come back well inside the timeout.
      if (assets.length >= pageSize && pageSecs * 2 < ALBUM_TIMEOUT_MS / 1000) {
        pageSize = Math.min(pageCap, pageSize * 2);
      }
    }
    complete = total === null ? reachedEnd : seen >= total;
    if (!complete) error = `listed ${seen} of ${total} items`;
  } catch (err) {
    if (err instanceof SessionError) {
      await rpc('album_end', { albumguid: guid, complete: false, error: err.message }).catch(() => {});
      throw err;
    }
    error = err.message;
  }
  return rpc('album_end', { albumguid: guid, complete, error, ctag: album.albumctag });
}

// --- main ----------------------------------------------------------------------

(async () => {
  try {
    await rpc('hello', { protocol: PROTOCOL });
    const api = await connect();
    await say('Signed in. Asking iCloud for your shared albums (about a minute)…');
    const list = await api.call(api.accountBase, 'webgetalbumslist', {}, LIST_TIMEOUT_MS);
    const albums = (list.albums || []).filter((a) => a && a.albumguid && !a._deleted);
    await say(`iCloud lists ${albums.length} shared album(s).`);

    const byGuid = new Map(albums.map((a) => [a.albumguid, a]));
    const plan = await rpc('plan', {
      full: !!options.full,
      filter: options.filter || '',
      caller: list.callerId ? { personid: String(list.callerId), fullname: api.myName } : null,
      albums: albums.map((a) => ({
        albumguid: a.albumguid,
        name: (a.attributes && a.attributes.name) || a.name || null,
        sharingtype: a.sharingtype || null,
        albumctag: a.albumctag || null,
        requiresminimumos: !!a.requiresminimumos,
        migrationState: a.sharedCollectionMigrationState ?? null,
        migrationExpungeDate: a.sharedCollectionMigrationExpungeDate ?? null,
      })),
    });

    for (const [index, item] of plan.sync.entries()) {
      const raw = byGuid.get(item.albumguid);
      const album = { ...raw, name: item.title };
      await say(`(${index + 1}/${plan.sync.length}) ${album.name}: reading members…`);
      let people = [];
      try {
        const info = await withRetry(() => api.call(api.accountBase, 'webgetsharinginfos',
          { albums: [{ albumguid: raw.albumguid, ownerdsid: raw.ownerdsid }] }));
        const entry = (info.albums || []).find((x) => x.albumguid === raw.albumguid) || {};
        people = (entry.sharinginfo || []).map(person).filter(Boolean);
      } catch (err) {
        if (err instanceof SessionError) throw err;
        await say(`${album.name}: could not read members (${err.message}); names may be missing`);
      }
      const owner = person(raw);
      if (owner) people.push(owner);
      await syncAlbum(api, album, people);
    }
    await rpc('done', {});
  } catch (err) {
    await rpc('done', { error: err.message || String(err) }).catch(() => {});
  } finally {
    window.removeEventListener('message', onReply);
    done();
  }
})();
