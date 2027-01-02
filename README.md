# modal-comfyui

Run ComfyUI on Modal.com with auto-scaling, GPU snapshots, and easy model management.

Good for testing Wan2.2/LTX-2.5/MiniMax-H3 or other image/video/audio generation models.

<i><b>Note:</b> If you want to work (creating/editing) on your workflows locally while seamlessly runs the workflow on Cloud GPU, you can install ComfyUI-Proxy custom node on your local ComfyUI https://github.com/anr2me/comfyui-proxy  
(ComfyGPU's URL for Remote GPU URL, and optionally ComfyCPU's URL for Remote CPU URL).</i>

## Prerequisites

- A [Modal](https://modal.com/) account
- Python installed
- [`uv`](https://docs.astral.sh/uv/getting-started/installation/) installed

## Installation

1. Clone this repository:
   ```bash
   git clone https://github.com/anr2me/modal-comfyui.git
   cd modal-comfyui
   ```
2. Install the Modal client:
   ```bash
   uv sync
   ```
   2.1. Activate the virtual environment (if you're not already use a venv):
     ```
     source .venv/bin/activate
     ```
     Or on Windows (CMD):
     ```
     \.venv\Scripts\activate.bat 
     ```
     Or PowerShell:
     ```
     .\.venv\Scripts\Activate.ps1 
     ```
     _**Note:** If PowerShell shows a script execution error, you might need to run this first:_
     ```
     Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser 
     ```
4. Set up your modal account (if not done already):
   ```bash
   modal setup
   ```

## Configuration

### Models

Copy `models.example.py` to `models.py` and edit it to manage your models. You can specify:
- Hugging Face models(`models`) using `repo_id` and `filename`. Set your `HF_TOKEN` in `huggingface-secret` Secrets for a faster download speed and gated models.
- External models(`models_ext`, e.g. civitai) using a direct `url`. You can also set your `CIVITAI_TOKEN` in `custom-secret` Secrets to download gated models.

Models are downloaded to persistent volumes and symlinked to the specified `model_dir`.

`model_dir` accepts two styles:
- **Relative path** (recommended for standard ComfyUI folders): resolved under `/root/comfy/ComfyUI/models/`. e.g. `"checkpoints"` → `/root/comfy/ComfyUI/models/checkpoints`.
- **Absolute path**: used as-is. Use this when the target lives outside `ComfyUI/models/` (e.g. a custom node's own model directory).

See `models.example.py` for reference.

### Plugins and Custom Nodes

Copy `plugins.example.py` to `plugins.py`.
- **Workflow Dependencies**: If you have a `workflow_api.json` in the root directory, the setup will automatically install the necessary custom nodes for that workflow, including nodes inside subgraphs. Nodes are found by the registry ID (`cnr_id`) that ComfyUI records in the workflow.
- **Manual additions**: If some custom nodes are still missing, add their IDs to `plugins.py`.

### In case of Insufficient Custom Node

Open ComfyUI manager on comfyui and click "Used in Workflow" to see which custom nodes are used in the workflow.  
_**Note:** You can enable Legacy ComfyUI Manager by using `--enable-manager-legacy-ui` argument._

- Add these custom nodes to `comfy_plugins` in `plugins.py`(be careful of node id). You can find the node id at https://registry.comfy.org/
- You can also install custom nodes repository using `git` url. Add the url, branch, and their dependencies to `comfy_plugins_ext` in `plugins.py` (be careful of dependency conflicts).  
_**Note:** We are installing `requirements.txt` with`--no-deps` option (similar to what ComfyUI-Manager did), so there might be some missing packages that need to be added to `ext_deps`. Check the log console for missing modules._ 

## Usage

### Serve (Development)

Run the following command to start ComfyUI in development mode:
```bash
modal serve comfyui.py
```
This will provide a temporary URL where you can access the ComfyUI interface.

### Deploy (Production)

To deploy ComfyUI as a persistent app using the default L4 GPU:
```bash
modal deploy comfyui.py
```
Or rebuild the image and deploy (ie. after removing models at persistent volume to redownload them):
```bash
MODAL_FORCE_BUILD=1 modal deploy comfyui.py
```
Or deploy with cleared `shared_dict` (ie. when the App forcefully stopped):
```bash
python comfyui.py
```
Or change the GPU with:
```bash
export MODAL_GPU=RTX-PRO-6000
modal deploy comfyui.py
```
On Windows CMD, it should be:
```cmd
set MODAL_GPU=RTX-PRO-6000
...
```
Or PowerShell:
```powershell
$env:MODAL_GPU="RTX-PRO-6000"
...
```
You can find the GPU types available on modal.com at https://modal.com/docs/guide/gpu

Other Environment Variables you can use are:
```bash
COMFY_VER="latest" # or "nightly --commit <hash>" or "nightly --pr kijai:minimax_fun"
COMFYGPU_ARGS="--use-flash-attention --preview-method auto --front-end-version Comfy-Org/ComfyUI_frontend@1.45.21"
COMFYMIX_ARGS="--preview-method auto --front-end-version Comfy-Org/ComfyUI_frontend@1.45.21 --enable-manager-legacy-ui"
JOBS_CUTOFFTIME=172800
MODAL_MAXTIME=3600
MODAL_IDLETIME=38
MODAL_WAITTIME=20
MODAL_MAXSTARTTIME=300
MODAL_USE_AUTH=True
```
You can access ComfyUI from the provided persistent URL when successfully deployed.  
You will need to create a Modal's Proxy Token (from Settings) when using `MODAL_USE_AUTH`.

_**Note:** You can use `Cloudflare Workers` to access endpoint protected with Auth Key using a browser._

## MCP Server

`mcp_app.py` deploys [`comfyui-mcp`](https://github.com/artokun/comfyui-mcp) as a remote MCP server. An AI agent can then run your workflows on `ComfyGPU`. The server uses a CPU-only container. It also gives you links to your output files. It can add and delete files on the volume without the GPU container.

**Note:** Do not use the URL of `ComfyMix` for this server. `ComfyMix` needs a browser to keep its websocket connection open.

### Set Up

1. Deploy `comfyui.py`. Record the URL of `ComfyGPU`.
2. Create two long random values, one for `COMFYUI_MCP_HTTP_TOKEN` and one for `FILE_KEY`. Use only letters and numbers. You can use this command:
   ```bash
   python -c "import secrets; print(secrets.token_hex(32))"
   ```
3. Create the secret:
   ```bash
   modal secret create comfyui-mcp \
     COMFYUI_URL=https://YOUR-COMFYGPU-URL \
     COMFYUI_AUTH_TOKEN=wk-xxxx.ws-xxxx \
     COMFYUI_MCP_HTTP_TOKEN=YOUR_MCP_TOKEN \
     FILE_KEY=YOUR_FILE_KEY
   ```
   `COMFYUI_AUTH_TOKEN` is your Proxy Token ID and secret with a period between them. If you did not deploy `ComfyGPU` with `MODAL_USE_AUTH`, do not set this value.
4. Deploy the server:
   ```bash
   modal deploy mcp_app.py
   ```

By default, each deploy installs the latest version of `comfyui-mcp`. To use a specific version, set `MCP_VERSION` when you deploy:
```bash
MCP_VERSION=x.y.z modal deploy mcp_app.py
```

A new release can contain errors. If it does, set `MCP_VERSION` to the last version that operated correctly.

### Connect Your Client

There are three methods:

- If your client can send a request header, use method 1.
- If your client accepts only a URL, use method 2.
- If your client needs OAuth, for example Gemini, use method 3.

#### Method 1: Request Header

1. Add an MCP server with this URL: `https://YOUR-MCP-URL/mcp`
2. Add this request header: `Authorization: Bearer YOUR_MCP_TOKEN`

For a Claude custom connector, select no sign-in. Then add the header in `Request headers`. This section is in beta, and some accounts do not have it.

#### Method 2: Key in the URL

Use this method for a client that accepts only a URL, for example a ChatGPT custom connector. Gemini does not accept this method.

1. Create a new long random value. Use only letters and numbers. Do not use the value of `FILE_KEY` or `COMFYUI_MCP_HTTP_TOKEN`.
2. Add `MCP_URL_KEY=YOUR_URL_KEY` to the secret. Include all the other values and add `--force` (i.e. `modal secret create comfyui-mcp --force \`).
3. Deploy the server again.
4. Add an MCP server with this URL: `https://YOUR-MCP-URL/mcp/YOUR_URL_KEY`
5. Select no authentication.

If `MCP_URL_KEY` is not set, this URL is off.

**Warning:** A person who has this URL can control your ComfyUI and use your GPU. Do not share it. The URL can also show in logs. If the URL leaks, change `MCP_URL_KEY` and deploy again.

#### Method 3: Sign In with OAuth

Use this method for Gemini or Microsoft Copilot Studio. You do not need a new secret, a client ID or a client secret.

1. Deploy the server with `modal deploy mcp_app.py`.
2. Add a custom MCP connector with this URL: `https://YOUR-MCP-URL/mcp`
3. If the client shows fields for a client ID and a client secret, keep them empty.
4. The client opens the sign-in page of your server. Make sure that the address is your MCP URL.
5. Enter `YOUR_MCP_TOKEN` and tap **Allow**.

For Copilot Studio, add the server as an MCP tool. Select **OAuth 2.0**, then select the type **Dynamic discovery**.

For Grok, Le Chat and Perplexity, add the `/mcp` URL and select OAuth.

For GitHub Copilot, you can use method 1.

Method 1 and method 2 continue to operate.

**Warning:** Enter the token only if you started the connection. A person who sends you a sign-in link can try to get access to your server.

To remove all OAuth access, change `COMFYUI_MCP_HTTP_TOKEN` and deploy again. You must also update the clients that use this token in a header.

##### How Long a Sign-In Stays Active

You sign in one time. The client then stays connected for 1 year.

The client uses two tokens:

- The access token operates for 1 hour.
- The refresh token operates for 1 year. The client uses it to get a new access token.

The client renews the access token automatically. You do not lose the connection each hour, and you do not enter the MCP token again.

You must sign in again in these conditions:

- 1 year has passed since you signed in. Use of the server does not make this time longer.
- You changed `COMFYUI_MCP_HTTP_TOKEN`.
- The client deleted its saved tokens, for example after you removed the connector.

**Note:** The server accepts only the sign-in return addresses (redirect URIs) of Gemini, Claude, ChatGPT, Copilot Studio, VS Code, Grok, Le Chat, Perplexity, Cursor and local tools.

##### Add a New Client

You can allow a new client without a change to the source code.

1. Try to connect the client. The connection fails.
2. Open the log of the MCP app in the Modal dashboard.
3. Find each line with `oauth: refused redirect URI`. Copy the address between the quotation marks.
4. Make sure that the address belongs to the client that you want to use.
5. Add `OAUTH_REDIRECT_URIS` to the secret. Put a space between the addresses:
   ```bash
   modal secret create comfyui-mcp --force \
     OAUTH_REDIRECT_URIS="https://example.com/callback https://example.org/callback" \
     ...
   ```
   Replace `...` with all the other values of the secret.
6. Deploy the server again with `modal deploy mcp_app.py`.
7. Connect the client again.

The server compares these addresses exactly. To block an added address, remove it from the secret and deploy again. This stops new sign-ins. To also remove access that you gave before, change `COMFYUI_MCP_HTTP_TOKEN`.

##### Client Records

The server does not keep a list of registered clients. It puts the registration data in the client ID and signs it. Thus, you cannot remove one client only.

If you use a custom domain or a proxy and the sign-in shows incorrect addresses, add `MCP_PUBLIC_URL=https://YOUR-MCP-URL` to the secret.

**Note:** When you create the secret again, include all the values and add `--force`.

### Get Output Files

Use this link to open a file:

```
https://YOUR-MCP-URL/output/YOUR_FILE_KEY/<subfolder>/<filename>
```

`<subfolder>` is relative to the ComfyUI `output` folder. If there is no subfolder, remove it from the link.

To get links from your agent, add this text to its instructions:

> Give output links as `https://YOUR-MCP-URL/output/YOUR_FILE_KEY/<subfolder>/<filename>`. Do not fetch the file.

**Warning:** Each link contains `FILE_KEY`. A person who has one link can also get your other output files. If you share a link, change `FILE_KEY` and deploy again.

A new file can take a short time to appear. If you see `Not found`, load the link again.

### Manage Input and Output Files

The MCP container mounts the same volume as `ComfyGPU`. It can add and delete files without the GPU container. This saves GPU time. The files stay on the volume until you delete them.

#### The `volume_files` Tool

The server adds the `volume_files` tool to the same MCP connection. You do not need a second connector. The tool has these actions:

| Action | What it does |
| --- | --- |
| `list` | Shows the newest files of `input` or `output`. |
| `hash` | Calculates the sha256 of one file on the server. |
| `fetch` | Downloads a URL into `input`. It skips a file that has the same sha256. |
| `status` | Shows the progress of a `fetch` job. It also shows jobs from before a restart. |
| `delete` | Deletes files for good. |
| `empty_trash` | Deletes the `.cmcp-trash` folders for good. Use `older_than_days` to keep recent files. |

The `fetch` action works in these steps:

1. The server downloads the file in the background. It calculates the sha256 while it downloads.
2. If you give `sha256` and the file exists with this hash, the server does not download anything.
3. If the file exists and you give no `sha256`, the server downloads the new file. It compares the hashes. It keeps the old file if the content is the same.
4. If the content is different, the server keeps the old file. To replace it, set `overwrite` to `true`.

The server calculates the hash of an existing file on the volume. You do not download that file. The server saves each hash with the size and the modification time of the file. It calculates the hash again only when the file changes.

The `fetch` action continues after an interruption:

- **Network error:** the server tries again up to 8 times in a row. Each time, it continues from the last saved byte with an HTTP `Range` request. A try that makes progress resets the count.
- **Container stop:** the server saves the job and the downloaded data on the volume, in `/cache/.comfyui-mcp/fetch`. When the container starts again, it continues the jobs that were running. A stopped container does not start by itself. It starts at the next request to the server, for example `status`.
- **Too many errors:** the job gets the state `error`. The data stays on the volume. Call `fetch` again with the same `url` and `name` to continue.
- **Changed file:** the server sends `If-Range` with the saved `ETag` or date. If the file on the website changed, or the website does not support `Range`, the download starts again from the beginning.
- **Check at the end:** the server calculates the sha256 of the complete file. If you gave `sha256`, it compares the two values. Give `sha256` for large files. Then an error in the data cannot stay unseen.

The server keeps the state of a job for 3 days. This state includes the URL. If the URL has a secret, the secret is in the saved state. The server blocks URLs that point to private or local addresses.

The `delete` and `empty_trash` actions change nothing unless `confirm` is `true`. Without `confirm`, they show what they would delete. Tell your agent to ask you before it sets `confirm` to `true`.

**Note:** The `trash_outputs` action of `get_image` does not free space. It moves files to `<folder>/.cmcp-trash/` on the same volume. It also needs the ComfyUI panel, so it uses the GPU container. `comfyui-mcp` does not let the agent empty the trash. Use `empty_trash` to free the space. This action replaces the step in the Media tab of the panel.

##### Daily Cleanup

The MCP app has a Modal cron job, `cleanup`. It runs each day at 00:00 UTC. It does not use the GPU container. It deletes these items for good, without `confirm`:

| Item | Age when the job deletes it |
| --- | --- |
| Unfinished uploads | More than 3 days since the last write. |
| Temporary files of direct uploads in `/cache/.comfyui-mcp/tmp` | More than 3 days since the last write. |
| `fetch` job states and partial downloads | More than 3 days since the last write. |
| Trash in `input` and `output` | More than 3 days since you moved it to the trash. |

The job runs one time each day. Thus, an item can stay for almost 4 days. The job does not delete other files in `input` and `output`.

To start the job after `modal deploy mcp_app.py`, you do not need to do other steps. You can see its log in the Modal dashboard.

##### Request Log

The server writes one log line for each request to the MCP endpoint. Use the log to find why the container started. For example:

```
mcp: POST rpc='tools/call' tool='volume_files' agent='example-client/1.0'
```

- `rpc` is the MCP method. `initialize` and `tools/list` show that a client connected. `tools/call` shows that a client used a tool.
- `tool` is the name of the tool. It shows only for `tools/call`.
- `agent` is the name that the client sends.

The log does not include the arguments of the tool, the token, or the URL key.

If a client cannot connect, look for these lines:

| Line starts with | Meaning |
| --- | --- |
| `oauth: client registered` | The client found the server and registered. |
| `oauth: sign-in accepted` | The MCP token was correct. The server sent the client back to its return address. |
| `oauth: token issued` | The client got its tokens. |
| `oauth: error` or `oauth: authorize refused` | A sign-in step failed. The line gives the cause. |
| `mcp: 401` | A request had no token or a bad token. The first request of a client usually has no token. |
| `mcp: reply` | The MCP server refused a request. The line shows the status and some request headers, or the reply text. |
| `mcp: initialize params` | The data that a client sent when the first request failed. It includes the name and the functions of the client. |

The log does not include sign-in codes, access tokens, refresh tokens or client secrets.

##### Keep Recent Files in the Trash

Use `older_than_days` with the `empty_trash` action. It sets the minimum time that a file must be in the trash before the server deletes it.

| `older_than_days` | Files that the server deletes |
| --- | --- |
| Not set, or `0` (default) | All files in the trash, immediately. |
| `1` | Files that you moved to the trash more than 1 day ago. |
| `2` | Files that you moved to the trash more than 2 days ago. |

For example, this request deletes the files that are in the trash for more than 1 day:

```json
{"action": "empty_trash", "older_than_days": 1, "confirm": true}
```

**Note:** The server counts the days from the time when you moved the file to the trash. It does not use the date when the file was made. To find this time, it reads the modification time of each folder in `.cmcp-trash`.

#### Upload a File

Use this request to upload a file to the `input` folder:

```bash
curl -T video.mp4 \
  -H "Authorization: Bearer YOUR_MCP_TOKEN" \
  -H "X-Sha256: $(sha256sum video.mp4 | cut -d' ' -f1)" \
  https://YOUR-MCP-URL/input/YOUR_FILE_KEY/<subfolder>/video.mp4
```

The request needs `YOUR_FILE_KEY` in the URL and the token in the header. The server writes the file in a temporary file. It adds the file to the volume when the upload is complete.

To save bandwidth, send a `HEAD` request first. Use the same URL and header, with `curl -I`. The reply has the `X-Size` and `X-Sha256` headers. If the file does not exist, the reply is `404`. If the hash is the same, do not upload the file.

These are the replies to an upload:

| Status | Meaning |
| --- | --- |
| `201` | The server created the file. |
| `200` | The server replaced the file, or it skipped the file because the content is the same. |
| `409` | The file has other content. This reply occurs only if you add `?overwrite=0` to the URL. |
| `422` | The sha256 of the data is not the same as `X-Sha256`. The server did not keep the data. |

Modal can limit the size of a request body. If a large upload fails, use the `fetch` action.

#### Upload with a File Picker

Open this link in the browser of your phone:

```
https://YOUR-MCP-URL/upload/YOUR_FILE_KEY
```

1. Enter your MCP token. The page saves it in the browser of your phone.
2. Optional: enter a subfolder.
3. Tap **Choose files** and select one or more files. To select a whole folder, tap **Choose folder**. Some mobile browsers do not support this. The page keeps the folder structure. Your browser can ask `Upload files to this site?` at this step. The browser creates this message, and the page cannot change it. The page only adds the files to the list. It sends nothing until you tap **Upload**.
4. Check the list. Each line shows the target path in the `input` folder. Tap **Remove** to take one file out of the list. Tap **Clear list** to remove all files. The page does not add the same file twice.
5. Tap **Upload**. The page uploads the files in the list. If you pick more files during an upload, they wait in the list for the next upload.

For each file, the page does these steps:

1. It calculates the sha256 in the browser.
2. It asks the server if a file with the same name and the same hash exists. If it does, the page skips the file.
3. It sends the file in parts of 8 MiB. The server checks the sha256 of the complete file at the end.

Keep the page open until the upload is complete. The page asks the screen to stay on during the upload.

##### Resume an Upload

If the network fails, the page tries again by itself. It waits for the network to return. After 12 failures in a row, it stops.

If the page closes or you must stop, select the same file again and tap **Upload**. The page shows `Continuing from` and a size. It sends only the part that the server does not have. The file must be the same. The page uses the file name, the size and the hash to find the unfinished upload.

The server keeps the parts of an unfinished upload in `/cache/.comfyui-mcp/uploads` on the volume. It removes an unfinished upload after 3 days since the last write. The server ignores any data after the last part that it confirmed, for example data from a crash.

##### Technical Details

The page uses these requests. All of them need `YOUR_FILE_KEY` in the URL and the token in the `Authorization` header.

| Request | Use |
| --- | --- |
| `POST /chunks/YOUR_FILE_KEY/<id>` | Starts an upload, or gives the offset to continue from. The body is JSON with `name`, `size`, `sha256` and `overwrite`. |
| `PATCH /chunks/YOUR_FILE_KEY/<id>` | Adds the next part. The `Upload-Offset` header must be the offset that the server confirmed. |
| `DELETE /chunks/YOUR_FILE_KEY/<id>` | Removes an unfinished upload. |

The `<id>` has 16 to 64 letters, numbers, `-` or `_`. If the offset is wrong, the server answers `409` with the correct offset. If the final hash is wrong, the server answers `422` and removes the data.

The server does not check file extensions. ComfyUI nodes show only the files that have an extension they know. Some nodes, for example `VHS_LoadVideo`, show only files in the top level of the `input` folder. Upload videos without a subfolder if a node does not show them.

The page loads the `hash-wasm` library from jsDelivr. The version is fixed, and the page checks the file with an integrity hash. If the library does not load, the page sends the file without the hash check. The server then compares the content and keeps the old file if the content is the same.

The page contains no secret. A person who has only the link cannot upload a file, because an upload needs the token.

#### Use the Files in a Workflow

Put the file name in a loader node, for example `LoadImage` or `VHS_LoadVideo`. Before `ComfyGPU` gets a new prompt or an `object_info` request, it reloads the volume. This gives it the new files and removes the deleted files from its view.

`ComfyGPU` reloads the volume only when ComfyUI has no queued job. A reload fails if a file is open. During a reload, the volume looks empty. If a job runs, the new files appear after the job ends. If you see `Volume reload skipped` in the logs, this is the reason.

The server keeps the hash cache and the temporary files in `/cache/.comfyui-mcp` on the volume.

### Use Fewer Tokens

The server has many tools, and their definitions use many tokens. To show only 3 tools that find and call the other tools, add `COMFYUI_MCP_TOOL_MODE=compact` to the secret. The `volume_files` tool stays in the list.

**Note:** If the `Tool Call` didn't get a reply after 120 seconds, try changing the `COMFYUI_MCP_HTTP_TIMEOUT_S` value to 180 or higher (the default is 120 seconds), since it could be waiting for ComfyUI's cold-boot.

### Long Jobs

The MCP server checks the job status automatically while its container runs using the built-in job watcher (based on `COMFYUI_JOB_TIMEOUT_S` and `COMFYUI_JOB_POLL_INTERVAL_S`). These automatic checks keep the GPU container awake without the need for agent to poll the job status manually, thus can reduce token usage. The MCP container stops after 31 minutes (MCP container's scale-down window) without a request. For a job that is longer than 31 minutes, ask your agent to check the status every 25 minutes (or more often if the agent isn't receiving the job watcher's notifications). Also, make sure the MCP server's automatic check interval (default `COMFYUI_JOB_POLL_INTERVAL_S` is 2 seconds) to be less than the GPU container's idle/scale-down window (`MODAL_IDLETIME`), otherwise the job's id won't be valid anymore on the next cold-boot.

The MCP server's job watcher stops these checks after 30 minutes (default `COMFYUI_JOB_TIMEOUT_S` is 1800 seconds). To change this limit, add `COMFYUI_JOB_TIMEOUT_S` to the secret. When you create the secret again, include all the values and add `--force` (i.e. `modal secret create comfyui-mcp --force \`).

One request to the MCP server can run for up to 30 minutes (`COMFYUI_JOB_TIMEOUT_S` value). A request that starts the GPU container can wait for a free GPU. If the request is longer than 30 minutes, the server stops it. Send the request again.  
It's recommended to wake the GPU container (ie. using `get_system_stats`) before sending the prompt.

**Note:** The MCP might not be able to resume jobs paused (i.e. after restarting) by `ComfyUI-QueueControl` custom nodes, thus user will need to manually clicked the Resume button. Alternatively, use `ComfyUI-QueueControlMax` custom nodes instead for auto-resume support.

## Features

- **Auto-scaling**: Scales down to zero when not in use to save costs (modal's serverless can also auto-scales vertically, where CPU cores and RAM size can grow automatically as needed, so you don't need to overprovision them).
- **GPU Snapshots**: Fast startup times using Modal's GPU snapshots (cold-start can be under 3 seconds).
- **Model Caching**: Uses Modal Volumes to cache models across runs (modal's persistent volume is free for the first 1 TiB).
- **Custom Node Management**: Integrated with `comfy-cli` for easy plugin installation.
- **Mixed CPU and GPU instance**: Create/Edit your workflows using CPU-only instance for cheaper rates, but runs workflows on GPU instance seamlessly. Also have persistent completed jobs across sessions with their output assets accessible from Media Assets panel.
*<b>Note:</b> ComfyMix relies on websocket connection to re-routes the built-in ComfyUI frontend's API requests, thus it shouldn't be used as an endpoint for third-party frontend/client that use a different API and doesn't maintain the websocket connection.*
- **MCP Server**: Using `comfyui-mcp` with add-on tools for AI agents to manage. It also provides a simple Web UI for uploading input files with resume support (file operations on persistent volume are using CPU-only container).
- **Pre-installed Wheels**:
  - PyTorch+CUDA 13.0
  - FlashAttention 2.8.3, 3, and 4
  - SageAttention 2.2 and 3
  - SpargeAttention 0.1
  - nunchaku 1.3.0.dev20260306
  - llama-cpp-python

## Contributing

Please feel free to contribute to make this project better.
Performance improvements/optimizations are very welcome.
