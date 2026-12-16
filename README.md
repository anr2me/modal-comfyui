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

## MCP Server

`mcp_app.py` deploys [`comfyui-mcp`](https://github.com/artokun/comfyui-mcp) as a remote MCP server. An AI agent can then run your workflows on `ComfyGPU`. The server uses a CPU-only container. It also gives you links to your output files.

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

There are two methods. If your client can send a request header, use the first method.

#### Method 1: Request Header

1. Add an MCP server with this URL: `https://YOUR-MCP-URL/mcp`
2. Add this request header: `Authorization: Bearer YOUR_MCP_TOKEN`

For a Claude custom connector, select no sign-in. Then add the header in `Request headers`. This section is in beta, and some accounts do not have it.

#### Method 2: Key in the URL

Use this method for a client that accepts only a URL, for example a ChatGPT custom connector.

1. Create a new long random value. Use only letters and numbers. Do not use the value of `FILE_KEY` or `COMFYUI_MCP_HTTP_TOKEN`.
2. Add `MCP_URL_KEY=YOUR_URL_KEY` to the secret. Include all the other values and add `--force` (i.e. `modal secret create comfyui-mcp --force \`).
3. Deploy the server again.
4. Add an MCP server with this URL: `https://YOUR-MCP-URL/mcp/YOUR_URL_KEY`
5. Select no authentication.

If `MCP_URL_KEY` is not set, this URL is off.

**Warning:** A person who has this URL can control your ComfyUI and use your GPU. Do not share it. The URL can also show in logs. If the URL leaks, change `MCP_URL_KEY` and deploy again.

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

### Use Fewer Tokens

The server has many tools, and their definitions use many tokens. To show only 3 tools that find and call the other tools, add `COMFYUI_MCP_TOOL_MODE=compact` to the secret.

### Long Jobs

The server checks the job status while its container runs. These checks keep the GPU container awake. The MCP container stops after 20 minutes without a request. For a job that is longer than 20 minutes, ask your agent to check the status every 15 minutes or less.

The server stops these checks after 30 minutes. To change this limit, add `COMFYUI_JOB_TIMEOUT_S` (in seconds) to the secret. When you create the secret again, include all the values and add `--force` (i.e. `modal secret create comfyui-mcp --force \`).

One request to the server can run for up to 30 minutes. A request that starts the GPU container can wait for a free GPU. If the request is longer than 30 minutes, the server stops it. Send the request again.

**Note:** The MCP might not be able to resume jobs paused (i.e. after restarting) by `ComfyUI-QueueControl` custom nodes, thus user will need to manually clicked the Resume button. Alternatively, use `ComfyUI-QueueControlMax` custom nodes instead for auto-resume support.

## Features

- **Auto-scaling**: Scales down to zero when not in use to save costs (modal's serverless can also auto-scales vertically, where CPU cores and RAM size can grow automatically as needed, so you don't need to overprovision them).
- **GPU Snapshots**: Fast startup times using Modal's GPU snapshots (cold-start can be under 3 seconds).
- **Model Caching**: Uses Modal Volumes to cache models across runs (modal's persistent volume is free for the first 1 TiB).
- **Custom Node Management**: Integrated with `comfy-cli` for easy plugin installation.
- **Mixed CPU and GPU instance**: Create/Edit your workflows using CPU-only instance for cheaper rates, but runs workflows on GPU instance seamlessly. Also have persistent completed jobs across sessions with their output assets accessible from Media Assets panel.  *<b>Note:</b> ComfyMix relies on websocket connection, thus it shouldn't be used as an endpoint for third-party frontend/client.*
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
