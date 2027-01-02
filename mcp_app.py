"""Remote MCP server (comfyui-mcp) for ComfyUI on Modal.

Deploy with: modal deploy mcp_app.py
"""

import json
import os
import secrets
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

import modal
from oauth import OAuth
from upload_page import CSP, PAGE
from volume_tools import (
    TOOL_NAME,
    ToolError,
    VolumeFiles,
    add_tool_to_tools_list,
    describe_rpc,
    parse_rpc,
    purge_expired,
)

# Read on your machine at deploy time, when Modal builds the image.
MCP_VERSION = os.getenv("MCP_VERSION") or "latest"
if MCP_VERSION == "latest" and modal.is_local():
    # Use the real version number. If the text stays "latest", Modal reuses
    # the cached image and keeps the old release.
    url = "https://registry.npmjs.org/comfyui-mcp/latest"
    with urllib.request.urlopen(url, timeout=30) as response:
        MCP_VERSION = json.load(response)["version"]
MCP_PORT = 9100
INPUT_DIR = Path("/cache/ComfyUI/input")
OUTPUT_DIR = Path("/cache/ComfyUI/output")
# Hash cache and temporary files of volume_files. Keep this outside the ComfyUI folders.
STATE_DIR = Path("/cache/.comfyui-mcp")
# If one of these changes, the server from the memory snapshot must restart.
ENV_KEYS = (
    "COMFYUI_URL",
    "COMFYUI_AUTH_TOKEN",
    "COMFYUI_AUTH_SCHEME",
    "COMFYUI_MCP_HTTP_TOKEN",
    "COMFYUI_MCP_HTTP_TIMEOUT_S",
    "COMFYUI_JOB_TIMEOUT_S",
    "COMFYUI_JOB_POLL_INTERVAL_S",
    "COMFYUI_MCP_TOOL_MODE",
    "MCP_URL_KEY",
)

image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("curl")
    .run_commands(
        "curl -fsSL https://deb.nodesource.com/setup_24.x | bash -",
        "apt-get install -y nodejs",
        f"npm install -g comfyui-mcp@{MCP_VERSION}",
    )
    .pip_install("fastapi", "httpx")
    .add_local_python_source("volume_tools", "upload_page", "oauth")
)

app = modal.App("comfyui-mcp", image=image)
vol = modal.Volume.from_name("hf-hub-cache", create_if_missing=True, version=2)


def read_env() -> tuple:
    return tuple(os.environ.get(key) for key in ENV_KEYS)


# Runs each day at 00:00 UTC. It does not use the GPU.
@app.function(
    schedule=modal.Cron("0 0 * * *"),
    volumes={"/cache": vol},
    cpu=0.125,
    memory=128,
    timeout=600,
    max_containers=1,
    scaledown_window=7,
    enable_memory_snapshot=True,
)
@modal.concurrent(max_inputs=10)
def cleanup():
    vol.reload()  # A warm container can have an old view of the volume.
    result = purge_expired({"input": INPUT_DIR, "output": OUTPUT_DIR}, STATE_DIR)
    vol.commit()
    print(f"cleanup: removed {result}")


@app.cls(
    secrets=[modal.Secret.from_name("comfyui-mcp")],
    volumes={"/cache": vol},
    cpu=0.125,
    memory=128,
    max_containers=1,
    # Must be longer than the job status checks (COMFYUI_JOB_TIMEOUT_S): they keep the GPU awake.
    scaledown_window=1860,
    # Longest time for one request. A request that starts the GPU container
    # can wait for a free GPU.
    timeout=1800,
    startup_timeout=180,
    enable_memory_snapshot=True,
)
@modal.concurrent(max_inputs=128)
class ComfyMCP:
    def start_server(self):
        # The public proxy reaches the server through localhost, so never
        # start without a token.
        if not os.environ.get("COMFYUI_MCP_HTTP_TOKEN"):
            raise RuntimeError("COMFYUI_MCP_HTTP_TOKEN is not set")
        self.env = read_env()
        self.proc = subprocess.Popen(
            ["comfyui-mcp", "--http", "--host", "127.0.0.1", "--port", str(MCP_PORT)]
        )
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"comfyui-mcp exited: {self.proc.returncode}")
            try:
                socket.create_connection(("127.0.0.1", MCP_PORT), 1).close()
                return
            except OSError:
                time.sleep(0.2)
        raise RuntimeError("comfyui-mcp did not open its port in time")

    @modal.enter(snap=True)
    def checkpoint(self):
        # Modal takes the memory snapshot after this returns.
        self.start_server()

    @modal.enter(snap=False)
    def restore(self):
        if self.proc.poll() is None and self.env == read_env():
            return
        self.proc.terminate()
        self.proc.wait()
        self.start_server()

    @modal.asgi_app()
    def web(self):
        import httpx
        from starlette.applications import Starlette
        from starlette.background import BackgroundTask
        from contextlib import asynccontextmanager

        from starlette.requests import ClientDisconnect
        from starlette.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
        from starlette.routing import Route

        client = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{MCP_PORT}", timeout=None
        )
        file_key = os.environ["FILE_KEY"].encode()
        # Optional: for clients that cannot send a request header.
        url_key = os.environ.get("MCP_URL_KEY", "").encode()
        token = os.environ["COMFYUI_MCP_HTTP_TOKEN"]
        # Sign-in for clients that need OAuth, for example Gemini.
        oauth = OAuth(
            token,
            public_url=os.environ.get("MCP_PUBLIC_URL", ""),
            extra_redirects=os.environ.get("OAUTH_REDIRECT_URIS", ""),
        )
        files = VolumeFiles(
            {"input": INPUT_DIR, "output": OUTPUT_DIR},
            STATE_DIR,
            reload=vol.reload.aio,
            commit=vol.commit.aio,
        )

        def bearer_ok(value: str) -> bool:
            return secrets.compare_digest(value.encode(), f"Bearer {token}".encode())

        async def output(request):
            key = request.path_params["key"].encode()
            if not secrets.compare_digest(key, file_key):
                return Response("Not found", status_code=404)
            # Modal mounts the volume through a symlink, and resolve() follows
            # it. Resolve the output folder too, so both paths match.
            root = OUTPUT_DIR.resolve()
            path = (root / request.path_params["path"]).resolve()
            if not path.is_relative_to(root):
                return Response("Not found", status_code=404)
            if not path.is_file():
                try:
                    await vol.reload.aio()  # Get files from the GPU container.
                except Exception as e:
                    print(f"Volume reload failed: {e!r}")
            if not path.is_file():
                return Response("Not found", status_code=404)
            return FileResponse(path)

        def upstream_headers(request, auth=None):
            # The body is sent again with a Content-Length. Do not forward the
            # headers of the first connection. With Transfer-Encoding and
            # Content-Length together, comfyui-mcp answers 400.
            skip = {"host", "content-length", "connection", "accept-encoding",
                    "transfer-encoding", "te", "trailer", "upgrade", "keep-alive",
                    "expect", "proxy-authorization", "proxy-connection"}
            headers = {k: v for k, v in request.headers.items() if k not in skip}
            if auth:
                headers.pop("x-api-key", None)
                headers["authorization"] = auth
            return headers

        async def forward(request, auth=None):
            body = await request.body()
            message = parse_rpc(body) if request.method == "POST" else None
            method = message.get("method") if message else None
            params = message.get("params") if message else None
            detail = describe_rpc(body) if request.method == "POST" else ""
            agent = request.headers.get("user-agent", "")[:120]
            print(f"mcp: {request.method} {detail} agent={agent!r}", flush=True)

            if method == "tools/call" and isinstance(params, dict) and params.get("name") == TOOL_NAME:
                # This call does not reach comfyui-mcp, so check the token here.
                if not bearer_ok(auth or request.headers.get("authorization", "")):
                    return Response("Unauthorized", status_code=401,
                                    headers={"www-authenticate": "Bearer"})
                result = await files.call(params.get("arguments") or {})
                return JSONResponse({"jsonrpc": "2.0", "id": message.get("id"), "result": result})

            def log_status(status):
                if status >= 400:
                    names = ("accept", "content-type", "mcp-protocol-version", "origin")
                    seen = {n: request.headers.get(n) for n in names}
                    print(f"mcp: reply {status} {detail} {seen}", flush=True)
                    # Handshake data only. It holds no secret and no tool arguments.
                    if method == "initialize":
                        print(f"mcp: initialize params {json.dumps(params)[:1500]}", flush=True)

            if method == "tools/list":
                upstream = await client.post(
                    "/mcp", headers=upstream_headers(request, auth), content=body)
                data = upstream.content
                log_status(upstream.status_code)
                if upstream.status_code == 200:
                    data = add_tool_to_tools_list(data, upstream.headers.get("content-type", ""))
                drop = {"content-length", "transfer-encoding", "connection", "content-encoding"}
                return Response(
                    data,
                    status_code=upstream.status_code,
                    headers={k: v for k, v in upstream.headers.items() if k not in drop},
                )

            upstream = await client.send(
                client.build_request(
                    request.method,
                    "/mcp",
                    headers=upstream_headers(request, auth),
                    content=body,
                ),
                stream=True,
            )
            log_status(upstream.status_code)
            if upstream.status_code >= 400:
                # Read an error reply here, so that a broken read does not crash.
                data = b""
                try:
                    async for chunk in upstream.aiter_bytes():
                        data += chunk
                except httpx.HTTPError as e:
                    print(f"mcp: error reply cut off: {e!r}", flush=True)
                finally:
                    await upstream.aclose()
                print(f"mcp: reply body {data[:500]!r}", flush=True)
                drop = {"content-length", "transfer-encoding", "connection", "content-encoding"}
                return Response(
                    data,
                    status_code=upstream.status_code,
                    headers={k: v for k, v in upstream.headers.items() if k not in drop},
                )
            drop = {"content-length", "transfer-encoding", "connection"}
            return StreamingResponse(
                upstream.aiter_raw(),
                status_code=upstream.status_code,
                headers={k: v for k, v in upstream.headers.items() if k not in drop},
                background=BackgroundTask(upstream.aclose),
            )

        async def mcp(request):
            # Accepts the MCP token or an OAuth access token.
            if not oauth.authorized(request):
                sent = "a bad token" if "authorization" in request.headers else "no token"
                print(f"mcp: 401 {request.method}, {sent}", flush=True)
                return oauth.unauthorized(request)
            return await forward(request, auth=f"Bearer {token}")

        async def mcp_url_key(request):
            key = request.path_params["key"].encode()
            if not url_key or not secrets.compare_digest(key, url_key):
                return Response("Not found", status_code=404)
            return await forward(request, auth=f"Bearer {token}")

        async def upload_page(request):
            # The page holds no secret. The upload itself needs the token.
            key = request.path_params["key"].encode()
            if not secrets.compare_digest(key, file_key):
                return Response("Not found", status_code=404)
            return HTMLResponse(PAGE, headers={
                "cache-control": "no-store",
                "content-security-policy": CSP,
                "referrer-policy": "no-referrer",
            })

        def write_allowed(request) -> bool:
            # A write needs FILE_KEY in the URL and the MCP token in the header.
            key = request.path_params["key"].encode()
            return secrets.compare_digest(key, file_key) and bearer_ok(
                request.headers.get("authorization", "")
            )

        async def input_file(request):
            # Upload to the input folder. The link needs FILE_KEY and the token.
            if not write_allowed(request):
                return Response("Not found", status_code=404)
            name = request.path_params["path"]
            try:
                if request.method == "HEAD":
                    info = await files.head_input(name)
                    if info is None:
                        return Response(status_code=404)
                    return Response(
                        status_code=200,
                        headers={"x-size": str(info["size"]), "x-sha256": info["sha256"]},
                    )
                expected = request.headers.get("x-sha256")
                overwrite = request.query_params.get("overwrite", "1") != "0"
                status, body = await files.put_input(
                    name, request.stream(), expected.lower() if expected else None, overwrite)
            except ToolError as exc:
                return JSONResponse({"status": "error", "error": str(exc)}, status_code=400)
            return JSONResponse(body, status_code=status)

        async def chunks(request):
            # Resumable upload. POST starts it or gives the offset to resume from.
            # PATCH adds the next part. DELETE removes an unfinished upload.
            if not write_allowed(request):
                return Response("Not found", status_code=404)
            upload_id = request.path_params["id"]
            try:
                if request.method == "POST":
                    try:
                        info = await request.json()
                    except ValueError:
                        raise ToolError("The body must be JSON.")
                    status, body = await files.upload_session(upload_id, info)
                elif request.method == "PATCH":
                    try:
                        offset = int(request.headers.get("upload-offset", ""))
                    except ValueError:
                        raise ToolError("The Upload-Offset header is missing.")
                    if offset < 0:
                        raise ToolError("Upload-Offset must be 0 or more.")
                    status, body = await files.upload_chunk(upload_id, offset, request.stream())
                else:
                    status, body = await files.upload_abort(upload_id)
            except ToolError as exc:
                return JSONResponse({"status": "error", "error": str(exc)}, status_code=400)
            except ClientDisconnect:
                return Response(status_code=499)
            return JSONResponse(body, status_code=status)

        @asynccontextmanager
        async def lifespan(_app):
            # A container can stop at any time. Continue the downloads that it left.
            await files.resume_pending()
            yield

        return Starlette(
            lifespan=lifespan,
            routes=[
                Route("/mcp", mcp, methods=["GET", "POST", "DELETE"]),
                Route("/mcp/{key}", mcp_url_key, methods=["GET", "POST", "DELETE"]),
                Route("/output/{key}/{path:path}", output),
                Route("/input/{key}/{path:path}", input_file, methods=["PUT", "HEAD"]),
                Route("/chunks/{key}/{id}", chunks, methods=["POST", "PATCH", "DELETE"]),
                Route("/upload/{key}", upload_page),
                *oauth.routes(),
            ]
        )
