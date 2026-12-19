"""A web page that uploads files to the ComfyUI input folder.

The page uses the file picker of the browser. It calculates the sha256 of each
file in the browser. It asks the server for the hash of a file with the same
name. It sends the file only if the hash is different. The upload uses the
PUT /input/{FILE_KEY}/{path} route of mcp_app.py.
"""

# Pinned version. The integrity value is the sha384 of the file in the npm package.
HASH_WASM_URL = "https://cdn.jsdelivr.net/npm/hash-wasm@4.12.0/dist/sha256.umd.min.js"
HASH_WASM_SRI = "sha384-Wgjx+8tLxXJSOx0qsuYHWUruquWEGSmkfn24UY1UGLJpwzCAMKZ3kbRI89jpYIVm"

CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline' 'wasm-unsafe-eval' https://cdn.jsdelivr.net; "
    "style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; form-action 'none'"
)

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Upload to ComfyUI input</title>
<style>
  :root { --bg:#fff; --fg:#1b1b1b; --muted:#666; --line:#d5d5d5; --acc:#2557d6; --ok:#17803d; --warn:#a15c00; --err:#c4281c; }
  @media (prefers-color-scheme: dark) { :root { --bg:#161616; --fg:#eee; --muted:#9a9a9a; --line:#3a3a3a; --acc:#7da2ff; --ok:#4ec47a; --warn:#e0a33d; --err:#ff7b70; } }
  body { margin:0; padding:16px; font:16px/1.4 system-ui,sans-serif; background:var(--bg); color:var(--fg); max-width:640px; margin-inline:auto; }
  h1 { font-size:20px; margin:0 0 12px; }
  label { display:block; margin:12px 0 4px; font-size:14px; color:var(--muted); }
  input[type=text], input[type=password] { width:100%; box-sizing:border-box; padding:10px; font-size:16px; border:1px solid var(--line); border-radius:8px; background:transparent; color:inherit; }
  .row { display:flex; gap:8px; margin-top:14px; }
  button { flex:1; padding:14px 10px; font-size:16px; border:0; border-radius:10px; background:var(--acc); color:#fff; }
  button.alt { background:transparent; color:var(--acc); border:1px solid var(--acc); }
  button:disabled { opacity:.5; }
  .check { display:flex; gap:8px; align-items:center; margin-top:12px; font-size:14px; color:var(--muted); }
  #note, #dirnote { font-size:13px; color:var(--muted); margin-top:10px; }
  #list { margin-top:16px; }
  .item { border-top:1px solid var(--line); padding:10px 0; }
  .name { word-break:break-all; font-size:15px; }
  .st { font-size:13px; color:var(--muted); margin-top:2px; }
  .st.ok { color:var(--ok); } .st.warn { color:var(--warn); } .st.err { color:var(--err); }
  progress { width:100%; height:6px; margin-top:6px; }
  .pend { display:flex; gap:10px; align-items:center; border-top:1px solid var(--line); padding:8px 0; }
  .pend .name { flex:1; }
  button.x { flex:none; padding:6px 12px; font-size:14px; background:transparent; color:var(--err); border:1px solid var(--err); }
  #sum { font-size:13px; color:var(--muted); margin-top:8px; }
  h2 { font-size:16px; margin:18px 0 0; }
</style>
</head>
<body>
<h1>Upload to ComfyUI input</h1>

<label for="token">MCP token</label>
<input id="token" type="password" autocomplete="off" placeholder="The value of COMFYUI_MCP_HTTP_TOKEN">

<label for="sub">Subfolder (optional)</label>
<input id="sub" type="text" autocomplete="off" placeholder="for example clips">

<div class="check"><input id="over" type="checkbox" checked><label for="over" style="margin:0">Replace a file that has other content</label></div>

<div class="row">
  <button id="pickFiles">Choose files</button>
  <button id="pickDir" class="alt">Choose folder</button>
</div>
<div id="dirnote">After you pick a folder, your browser can ask "Upload files to this site?". The browser shows this message, not this page. Tap its button to continue. The page only adds the files to the list. It sends nothing until you tap Upload below.</div>
<input id="files" type="file" multiple hidden>
<input id="dir" type="file" webkitdirectory multiple hidden>

<div id="note"></div>

<div id="pending"></div>
<div id="sum"></div>
<div class="row">
  <button id="go" disabled>Upload</button>
  <button id="clear" class="alt" disabled>Clear list</button>
</div>

<div id="list"></div>

<script src="__HASH_URL__" integrity="__HASH_SRI__" crossorigin="anonymous"></script>
<script>
const KEY = location.pathname.split('/').filter(Boolean)[1] || '';
const $ = (id) => document.getElementById(id);
const CHUNK = 8 * 1024 * 1024;
let busy = false;
const MAX_FAILS = 12;

try { $('token').value = localStorage.getItem('cmcp-token') || ''; $('sub').value = localStorage.getItem('cmcp-sub') || ''; } catch (e) {}

const hasHash = typeof hashwasm !== 'undefined' && hashwasm.createSHA256;
$('note').textContent = hasHash
  ? 'Pick files, check the list, then tap Upload. Keep this page open during the upload. If it stops, select the same files again to continue. A file is not sent if the server has the same file.'
  : 'The hash tool did not load. The page cannot compare hashes before it sends a file. The server still checks the content after the upload.';

function fmt(n) {
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return n.toFixed(i ? 1 : 0) + ' ' + u[i];
}
function encPath(p) { return p.split('/').filter(Boolean).map(encodeURIComponent).join('/'); }

function addRow(name, size) {
  const el = document.createElement('div'); el.className = 'item';
  const n = document.createElement('div'); n.className = 'name'; n.textContent = name + ' (' + fmt(size) + ')';
  const s = document.createElement('div'); s.className = 'st'; s.textContent = 'Waiting';
  const p = document.createElement('progress'); p.max = 1; p.value = 0;
  el.append(n, s, p); $('list').prepend(el);
  return {
    status(text, cls) { s.textContent = text; s.className = 'st ' + (cls || ''); },
    progress(v) { p.value = v; },
    is(text) { return s.textContent === text; },
    done() { p.remove(); },
  };
}

async function sha256(file, onProgress) {
  const h = await hashwasm.createSHA256();
  h.init();
  for (let i = 0; i < file.size; i += CHUNK) {
    h.update(new Uint8Array(await file.slice(i, i + CHUNK).arrayBuffer()));
    onProgress(Math.min(1, (i + CHUNK) / file.size));
  }
  return h.digest();
}

function xhr(method, url, headers, body, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open(method, url);
    x.timeout = 300000;
    for (const k in headers) x.setRequestHeader(k, headers[k]);
    if (onProgress) x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded); };
    x.onload = () => {
      let json = {}; try { json = JSON.parse(x.responseText); } catch (e) {}
      resolve({ status: x.status, json, text: x.responseText });
    };
    x.onerror = () => reject(new Error('Network error'));
    x.ontimeout = () => reject(new Error('Timeout'));
    x.send(body);
  });
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function waitOnline() {
  if (navigator.onLine !== false) return;
  await new Promise((r) => { window.addEventListener('online', r, { once: true }); setTimeout(r, 60000); });
}
const hex = (bytes) => Array.from(bytes).map((b) => b.toString(16).padStart(2, '0')).join('');
async function makeId(text) {
  // The same file gives the same id. This is how an upload can resume.
  try {
    return hex(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text)))).slice(0, 48);
  } catch (e) {
    return hex(crypto.getRandomValues(new Uint8Array(24)));
  }
}

function report(row, res) {
  const b = res.json || {};
  if (res.status === 201 || (res.status === 200 && b.status === 'created')) row.status('Uploaded', 'ok');
  else if (res.status === 200 && b.status === 'skipped') row.status('Skipped. The server has the same file.', 'ok');
  else if (res.status === 200 && b.status === 'replaced') row.status('Replaced the old file', 'ok');
  else if (res.status === 409) row.status('Not changed. The file exists with other content.', 'warn');
  else if (res.status === 422) row.status('The hash is different. The server removed the data. Try again.', 'err');
  else if (res.status === 404) row.status('Not found. Check the token and the key in the address.', 'err');
  else row.status('Error ' + res.status + ': ' + (b.error || (res.text || '').slice(0, 120)), 'err');
}

async function uploadOne(file, token, sub, overwrite) {
  const rel = file.webkitRelativePath || file.name;
  const full = (sub ? sub + '/' : '') + rel;
  const row = addRow(full, file.size);
  const auth = { authorization: 'Bearer ' + token };
  let fails = 0;
  const retry = async () => {
    fails++;
    if (fails > MAX_FAILS) throw new Error('The connection failed too many times. Select the file again to continue.');
    row.status('Connection problem. Trying again (' + fails + ')');
    await waitOnline();
    await sleep(Math.min(30000, 1000 * 2 ** fails));
  };
  try {
    let digest = null;
    if (hasHash) {
      row.status('Calculating hash');
      digest = await sha256(file, row.progress);
      row.progress(0);
    }
    const id = await makeId(full + '|' + file.size + '|' + (digest || file.lastModified));
    const url = location.origin + '/chunks/' + encodeURIComponent(KEY) + '/' + id;
    const start = async () => {
      for (;;) {
        try {
          const r = await xhr('POST', url, Object.assign({ 'content-type': 'application/json' }, auth),
            JSON.stringify({ name: full, size: file.size, sha256: digest, overwrite }));
          if (r.status < 500) return r;
        } catch (e) {}
        await retry();
      }
    };
    row.status('Asking the server');
    const first = await start();
    if (first.status !== 200 && first.status !== 201) { report(row, first); row.done(); return; }
    let st = first.json;
    if (st.status === 'ready' && st.offset > 0) row.status('Continuing from ' + fmt(st.offset), 'warn');
    else if (st.status === 'ready') row.status('Uploading');
    while (st.status === 'ready' || st.status === 'partial') {
      const offset = st.offset;
      const end = Math.min(file.size, offset + (st.chunk_size || CHUNK));
      row.progress(offset / file.size);
      let r = null;
      try {
        r = await xhr('PATCH', url,
          Object.assign({ 'upload-offset': String(offset), 'content-type': 'application/octet-stream' }, auth),
          file.slice(offset, end), (loaded) => row.progress((offset + loaded) / file.size));
      } catch (e) {}
      if (r && r.status === 409 && r.json.status === 'offset_mismatch') {
        st = { status: 'partial', offset: r.json.offset, chunk_size: st.chunk_size };
        continue;
      }
      if (!r || r.status >= 500 || (r.status === 404 && r.json.status === 'unknown_session')) {
        await retry();
        const again = await start();
        if (again.status !== 200 && again.status !== 201) { report(row, again); row.done(); return; }
        st = again.json;
        continue;
      }
      fails = 0;
      if (r.status === 200 && r.json.status === 'partial') {
        st = r.json;
        if (!row.is('Uploading')) row.status('Uploading');
        continue;
      }
      report(row, r); row.done(); return;
    }
    report(row, first);
  } catch (e) {
    row.status('Error: ' + e.message, 'err');
  }
  row.done();
}

const pending = [];
const relOf = (f) => f.webkitRelativePath || f.name;
const subVal = () => $('sub').value.trim().replace(/^\\/+|\\/+$/g, '');

function renderPending() {
  const box = $('pending');
  box.textContent = '';
  const sub = subVal();
  let total = 0;
  pending.forEach((f, i) => {
    total += f.size;
    const el = document.createElement('div'); el.className = 'pend';
    const n = document.createElement('div'); n.className = 'name';
    n.textContent = 'input/' + (sub ? sub + '/' : '') + relOf(f) + ' (' + fmt(f.size) + ')';
    const x = document.createElement('button'); x.className = 'x'; x.textContent = 'Remove';
    x.onclick = () => { pending.splice(i, 1); renderPending(); };
    el.append(n, x); box.append(el);
  });
  $('sum').textContent = pending.length ? pending.length + ' file(s), ' + fmt(total) + ' in total' : '';
  $('go').textContent = pending.length ? 'Upload ' + pending.length + (pending.length === 1 ? ' file' : ' files') : 'Upload';
  $('go').disabled = busy || !pending.length;
  $('clear').disabled = !pending.length;
}

function addFiles(fileList) {
  const known = new Set(pending.map((f) => relOf(f) + '|' + f.size + '|' + f.lastModified));
  for (const f of Array.from(fileList)) {
    const k = relOf(f) + '|' + f.size + '|' + f.lastModified;
    if (!known.has(k)) { known.add(k); pending.push(f); }
  }
  renderPending();
}

async function startUpload() {
  if (busy || !pending.length) return;
  const token = $('token').value.trim();
  if (!token) { alert('Enter the MCP token first.'); return; }
  const sub = subVal();
  try { localStorage.setItem('cmcp-token', token); localStorage.setItem('cmcp-sub', sub); } catch (e) {}
  busy = true;
  const batch = pending.splice(0);  // files that you pick during the upload stay in the list
  renderPending();
  let lock = null;
  try { lock = await navigator.wakeLock.request('screen'); } catch (e) {}
  for (const f of batch) await uploadOne(f, token, sub, $('over').checked);
  try { if (lock) await lock.release(); } catch (e) {}
  busy = false;
  renderPending();
}

$('pickFiles').onclick = () => $('files').click();
$('pickDir').onclick = () => $('dir').click();
for (const id of ['files', 'dir']) {
  $(id).onchange = () => { const picked = Array.from($(id).files); $(id).value = ''; addFiles(picked); };
}
$('go').onclick = startUpload;
$('clear').onclick = () => { pending.length = 0; renderPending(); };
$('sub').oninput = renderPending;
renderPending();
</script>
</body>
</html>
"""

PAGE = _PAGE.replace("__HASH_URL__", HASH_WASM_URL).replace("__HASH_SRI__", HASH_WASM_SRI)
