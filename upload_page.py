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
  #note { font-size:13px; color:var(--muted); margin-top:10px; }
  #list { margin-top:16px; }
  .item { border-top:1px solid var(--line); padding:10px 0; }
  .name { word-break:break-all; font-size:15px; }
  .st { font-size:13px; color:var(--muted); margin-top:2px; }
  .st.ok { color:var(--ok); } .st.warn { color:var(--warn); } .st.err { color:var(--err); }
  progress { width:100%; height:6px; margin-top:6px; }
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
<input id="files" type="file" multiple hidden>
<input id="dir" type="file" webkitdirectory multiple hidden>

<div id="note"></div>
<div id="list"></div>

<script src="__HASH_URL__" integrity="__HASH_SRI__" crossorigin="anonymous"></script>
<script>
const KEY = location.pathname.split('/').filter(Boolean)[1] || '';
const $ = (id) => document.getElementById(id);
const CHUNK = 8 * 1024 * 1024;
let busy = false;

try { $('token').value = localStorage.getItem('cmcp-token') || ''; $('sub').value = localStorage.getItem('cmcp-sub') || ''; } catch (e) {}

const hasHash = typeof hashwasm !== 'undefined' && hashwasm.createSHA256;
$('note').textContent = hasHash
  ? 'Keep this page open during the upload. A file is not sent if the server has the same file.'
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

function put(url, file, headers, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    x.open('PUT', url);
    for (const k in headers) x.setRequestHeader(k, headers[k]);
    x.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    x.onload = () => resolve({ status: x.status, text: x.responseText });
    x.onerror = () => reject(new Error('Network error'));
    x.send(file);
  });
}

async function uploadOne(file, token, sub, overwrite) {
  const rel = (file.webkitRelativePath || file.name);
  const path = encPath((sub ? sub + '/' : '') + rel);
  const row = addRow((sub ? sub + '/' : '') + rel, file.size);
  const url = location.origin + '/input/' + encodeURIComponent(KEY) + '/' + path;
  const auth = { authorization: 'Bearer ' + token };
  try {
    let digest = null;
    if (hasHash) {
      row.status('Calculating hash');
      digest = await sha256(file, row.progress);
      row.progress(0);
      row.status('Asking the server');
      const head = await fetch(url, { method: 'HEAD', headers: auth });
      if (head.status === 200 && head.headers.get('x-sha256') === digest) {
        row.status('Skipped. The server has the same file.', 'ok'); row.done(); return;
      }
    }
    row.status('Uploading');
    const headers = Object.assign({}, auth);
    if (digest) headers['x-sha256'] = digest;
    const res = await put(url + (overwrite ? '' : '?overwrite=0'), file, headers, row.progress);
    let body = {}; try { body = JSON.parse(res.text); } catch (e) {}
    if (res.status === 201) row.status('Uploaded', 'ok');
    else if (res.status === 200 && body.status === 'skipped') row.status('Skipped. The server has the same file.', 'ok');
    else if (res.status === 200) row.status('Replaced the old file', 'ok');
    else if (res.status === 409) row.status('Not changed. The file exists with other content.', 'warn');
    else if (res.status === 422) row.status('The hash is different. The server did not keep the file. Try again.', 'err');
    else if (res.status === 404) row.status('Not found. Check the token and the key in the address.', 'err');
    else row.status('Error ' + res.status + ': ' + (body.error || res.text.slice(0, 120)), 'err');
  } catch (e) {
    row.status('Error: ' + e.message, 'err');
  }
  row.done();
}

async function run(fileList) {
  const files = Array.from(fileList);
  if (!files.length || busy) return;
  const token = $('token').value.trim();
  if (!token) { alert('Enter the MCP token first.'); return; }
  const sub = $('sub').value.trim().replace(/^\\/+|\\/+$/g, '');
  try { localStorage.setItem('cmcp-token', token); localStorage.setItem('cmcp-sub', sub); } catch (e) {}
  busy = true; $('pickFiles').disabled = $('pickDir').disabled = true;
  let lock = null;
  try { lock = await navigator.wakeLock.request('screen'); } catch (e) {}
  for (const f of files) await uploadOne(f, token, sub, $('over').checked);
  try { if (lock) await lock.release(); } catch (e) {}
  busy = false; $('pickFiles').disabled = $('pickDir').disabled = false;
}

$('pickFiles').onclick = () => $('files').click();
$('pickDir').onclick = () => $('dir').click();
for (const id of ['files', 'dir']) {
  $(id).onchange = async () => { const l = $(id).files; await run(l); $(id).value = ''; };
}
</script>
</body>
</html>
"""

PAGE = _PAGE.replace("__HASH_URL__", HASH_WASM_URL).replace("__HASH_SRI__", HASH_WASM_SRI)
