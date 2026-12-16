const state = {
  albums: [],
  current: null,   // selected album id
  visible: [],     // assets currently shown in the grid
  open: -1,        // index into visible for the viewer
};

const $ = (sel) => document.querySelector(sel);

const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[c]);

async function getJSON(url) {
  const res = await fetch(url);
  if (!res.ok) throw new Error(`${url} returned ${res.status}`);
  return res.json();
}

function mediaTag(asset, { controls = false } = {}) {
  if (!asset.has_media) return '<div class="missing">Not downloaded yet</div>';
  if (asset.kind === "video") {
    return `<video src="/media/${asset.id}" ${controls ? "controls autoplay" : "preload=\"metadata\" muted"}></video>`;
  }
  // /display is a copy every browser can show (HEIC photos become JPEG); /media/<id> is the original.
  // If the copy can't be served (an older server), fall back to the original.
  return `<img src="/media/${asset.id}/display" onerror="this.onerror=null;this.src='/media/${asset.id}'" alt="${esc(asset.caption || asset.filename)}" loading="lazy">`;
}

function renderAlbums() {
  $("#albums").innerHTML = state.albums.map((a) => `
    <button class="album ${a.id === state.current ? "active" : ""}" data-id="${a.id}">
      <span class="title">${esc(a.title || a.external_id)}</span>
      <span class="count">${a.asset_count} items · ${a.comment_count} comments${a.like_count ? ` · ${a.like_count} likes` : ""}
        ${a.removed_count ? `· <em>${a.removed_count} removed upstream</em>` : ""}</span>
      ${a.migration_expunge_at ? `<span class="count warn">Apple deletes ${esc(a.migration_expunge_at.slice(0, 10))}</span>` : ""}
      ${a.skip_reason ? `<span class="count warn">Not synced: ${esc(a.skip_reason)}</span>` : ""}
    </button>`).join("");
}

function renderGrid(list) {
  state.visible = list;
  if (!list.length) {
    $("#grid").innerHTML = '<p class="empty">Nothing to show.</p>';
    return;
  }
  $("#grid").innerHTML = list.map((a, i) => `
    <figure class="tile ${a.removed_upstream ? "removed" : ""}" data-i="${i}">
      ${mediaTag(a)}
      <figcaption>
        ${a.comment_count ? `💬 ${a.comment_count}` : ""}
        ${a.like_count ? `♥ ${a.like_count}` : ""}
        ${a.removed_upstream ? " · removed upstream" : ""}
      </figcaption>
    </figure>`).join("");
}

async function selectAlbum(id) {
  state.current = id;
  renderAlbums();
  const album = state.albums.find((a) => a.id === id);
  const warnings = [];
  if (album.migration_expunge_at) {
    warnings.push(`Apple has scheduled the original shared album for deletion on ${esc(album.migration_expunge_at.slice(0, 10))}. Your local copy is kept.`);
  }
  if (album.skip_reason) warnings.push(`Not synced: ${esc(album.skip_reason)}`);
  $("#album-meta").innerHTML = `
    <h2>${esc(album.title)}</h2>
    <p class="muted">${album.sharing_type ? `${esc(album.sharing_type)} · ` : ""}Last synced ${esc(album.last_synced_at || "never")} ·
      <a href="${esc(album.url)}" target="_blank" rel="noopener">original album</a></p>
    ${warnings.map((w) => `<p class="warning">${w}</p>`).join("")}`;
  renderGrid(await getJSON(`/api/albums/${id}/assets`));
}

function likesLine(comments) {
  const likes = comments.filter((c) => c.kind === "like" && !c.removed_upstream);
  if (!likes.length) return "";
  const names = [...new Set(likes.map((c) => c.author || "Someone"))];
  return `<p class="likes">♥ Liked by ${names.map(esc).join(", ")}</p>`;
}

async function openViewer(index) {
  if (index < 0 || index >= state.visible.length) return;
  state.open = index;
  const asset = state.visible[index];
  const detail = await getJSON(`/api/assets/${asset.id}`);
  $("#media").innerHTML = mediaTag(detail, { controls: true });
  $("#details").innerHTML = `
    <h3>${esc(detail.filename)}</h3>
    <dl>
      <dt>Taken</dt><dd>${esc(detail.taken_at || "unknown")}</dd>
      <dt>Shared by</dt><dd>${esc(detail.contributor || "unknown")}</dd>
      ${detail.width ? `<dt>Size</dt><dd>${detail.width} × ${detail.height}</dd>` : ""}
      ${detail.caption ? `<dt>Caption</dt><dd>${esc(detail.caption)}</dd>` : ""}
      ${detail.removed_upstream ? "<dt>Status</dt><dd>Removed from the shared album; kept locally</dd>" : ""}
    </dl>
    ${detail.has_media ? `<p class="original"><a href="/media/${detail.id}" download="${esc(detail.filename || "")}">Download original</a></p>` : ""}
    ${likesLine(detail.comments)}
    <h4>Comments (${detail.comments.filter((c) => c.kind === "comment").length})</h4>
    <ul class="comments">
      ${detail.comments.filter((c) => c.kind === "comment").map((c) => `
        <li class="${c.removed_upstream ? "removed" : ""}">
          <strong>${esc(c.author || "Someone")}</strong>
          <time>${esc(c.created_at || "")}</time>
          <p>${esc(c.text)}</p>
        </li>`).join("") || '<li class="muted">No comments</li>'}
    </ul>`;
  if (!$("#viewer").open) $("#viewer").showModal();
}

$("#albums").addEventListener("click", (e) => {
  const btn = e.target.closest(".album");
  if (btn) selectAlbum(Number(btn.dataset.id));
});

$("#grid").addEventListener("click", (e) => {
  const tile = e.target.closest(".tile");
  if (tile) openViewer(Number(tile.dataset.i));
});

$("#close").addEventListener("click", () => $("#viewer").close());
$("#prev").addEventListener("click", () => openViewer(state.open - 1));
$("#next").addEventListener("click", () => openViewer(state.open + 1));
$("#viewer").addEventListener("close", () => { $("#media").innerHTML = ""; });

document.addEventListener("keydown", (e) => {
  if (!$("#viewer").open) return;
  if (e.key === "ArrowLeft") openViewer(state.open - 1);
  if (e.key === "ArrowRight") openViewer(state.open + 1);
});

let searchTimer = null;
$("#search").addEventListener("input", (e) => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(async () => {
    const q = e.target.value.trim();
    if (!q) {
      if (state.current !== null) selectAlbum(state.current);
      return;
    }
    $("#album-meta").innerHTML = `<h2>Search: “${esc(q)}”</h2>`;
    renderGrid(await getJSON(`/api/search?q=${encodeURIComponent(q)}`));
  }, 250);
});

async function init() {
  state.albums = await getJSON("/api/albums");
  renderAlbums();
  if (state.albums.length) {
    selectAlbum(state.albums[0].id);
  } else {
    $("#grid").innerHTML = '<p class="empty">Nothing saved yet. <a href="/bridge">Set up saving from iCloud</a>: it takes a couple of minutes.</p>';
  }
}

init().catch((err) => {
  $("#grid").innerHTML = `<p class="empty">Could not load the library: ${esc(err.message)}</p>`;
});
