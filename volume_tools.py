"""File tools for the ComfyUI volume. They run in the CPU container.

Nothing here starts the GPU container. The module has no Modal import, so
you can test it without Modal. It adds:

* the `volume_files` MCP tool (list, hash, fetch, status, delete, empty_trash)
* helpers for a streamed upload to the ComfyUI `input` folder
* helpers that add the tool to the `tools/list` reply of comfyui-mcp
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import os
import re
import shutil
import socket
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

TOOL_NAME = "volume_files"
# comfyui-mcp moves trashed files to <folder>/.cmcp-trash/<stamp>/.
TRASH_NAME = ".cmcp-trash"
CHUNK = 8 * 1024 * 1024
FLUSH = 4 * 1024 * 1024
MAX_NAMES = 100
MAX_LIST = 200
MAX_JOBS = 20
MAX_REDIRECTS = 5
# Resumable uploads
UPLOAD_CHUNK = 8 * 1024 * 1024
UPLOAD_TTL = 3 * 86400  # remove an unfinished upload after 3 days
COMMIT_EVERY = 64 * 1024 * 1024
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")

TOOL_DEFINITION = {
    "name": TOOL_NAME,
    "description": (
        "Manage files on the ComfyUI volume without starting the GPU. "
        "Actions: list (files of input or output); "
        "hash (sha256 of one file, calculated on the server); "
        "fetch (download a URL into input; skips a file that has the same sha256; "
        "runs in the background, so use status to check it); "
        "status (progress of fetch jobs); "
        "delete (PERMANENT delete of files; dry run unless confirm is true); "
        "empty_trash (PERMANENTLY remove the .cmcp-trash folders that get_image "
        "trash_outputs fills; dry run unless confirm is true). "
        "Ask the user before you set confirm to true."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["list", "hash", "fetch", "status", "delete", "empty_trash"],
            },
            "root": {
                "type": "string",
                "enum": ["input", "output"],
                "description": (
                    "Folder. Default: input. For delete it is required. "
                    "For empty_trash the default is both folders."
                ),
            },
            "name": {
                "type": "string",
                "description": (
                    "hash, fetch: path of the file, relative to the folder, "
                    "for example clips/a.mp4. For fetch the default is the "
                    "file name in the URL."
                ),
            },
            "names": {
                "type": "array",
                "items": {"type": "string"},
                "description": f"delete: relative paths of the files. At most {MAX_NAMES}.",
            },
            "folder": {"type": "string", "description": "list: only this subfolder."},
            "pattern": {
                "type": "string",
                "description": "list: keep paths that contain this text (not case sensitive).",
            },
            "limit": {
                "type": "integer",
                "description": f"list: number of newest files to show. Default 50, maximum {MAX_LIST}.",
            },
            "url": {"type": "string", "description": "fetch: public http or https URL."},
            "sha256": {
                "type": "string",
                "description": (
                    "fetch: expected sha256 (64 hex characters). If the file "
                    "exists and has this hash, nothing is downloaded."
                ),
            },
            "overwrite": {
                "type": "boolean",
                "description": "fetch: replace a file that has other content. Default false.",
            },
            "job_id": {"type": "string", "description": "status: one fetch job."},
            "confirm": {
                "type": "boolean",
                "description": "delete, empty_trash: must be true to delete. Default false (dry run).",
            },
            "older_than_days": {
                "type": "number",
                "description": "empty_trash: only trash folders older than this many days.",
            },
        },
        "required": ["action"],
    },
    "annotations": {
        "title": "Volume files",
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True,
    },
}


class ToolError(Exception):
    """An error with a message that is safe to show to the agent."""


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(CHUNK)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


class HashCache:
    """Remembers sha256 values, so a big file is not read again.

    An entry is valid only while the size and the modification time are the
    same. If another container changes the file, the entry is ignored.
    """

    def __init__(self, path: Path):
        self.path = path
        self._data: dict | None = None
        self._dirty = False

    def _load(self) -> dict:
        if self._data is None:
            try:
                data = json.loads(self.path.read_text())
                self._data = data if isinstance(data, dict) else {}
            except (OSError, ValueError):
                self._data = {}
        return self._data

    def get(self, key: str, size: int, mtime_ns: int) -> str | None:
        entry = self._load().get(key)
        if entry and entry.get("size") == size and entry.get("mtime_ns") == mtime_ns:
            return entry.get("sha256")
        return None

    def put(self, key: str, size: int, mtime_ns: int, digest: str) -> None:
        self._load()[key] = {"size": size, "mtime_ns": mtime_ns, "sha256": digest}
        self._dirty = True

    def drop(self, key: str) -> None:
        if self._load().pop(key, None) is not None:
            self._dirty = True

    def save(self) -> None:
        if not self._dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(self.path.name + ".tmp")
        temp.write_text(json.dumps(self._load()))
        os.replace(temp, self.path)
        self._dirty = False


def _move_into_place(temp: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(temp, dest)
    except OSError:
        shutil.move(str(temp), str(dest))


def _write_block(handle, digest, data: bytes) -> None:
    digest.update(data)
    handle.write(data)


def _scan_files(start: Path, base: Path, pattern: str) -> list[tuple[str, int, int, float]]:
    found = []
    needle = pattern.lower()
    for dirpath, dirnames, filenames in os.walk(start):
        dirnames[:] = [d for d in dirnames if d != TRASH_NAME]
        for filename in filenames:
            full = Path(dirpath) / filename
            rel = full.relative_to(base).as_posix()
            if needle and needle not in rel.lower():
                continue
            try:
                info = full.stat()
            except OSError:
                continue
            found.append((rel, info.st_size, info.st_mtime_ns, info.st_mtime))
    return found


def _scan_trash(trash: Path, min_age_s: float) -> list[dict]:
    items = []
    if not trash.is_dir():
        return items
    cutoff = time.time() - min_age_s if min_age_s > 0 else None
    for stamp in sorted(trash.iterdir(), key=lambda p: p.name):
        if stamp.is_symlink() or not stamp.is_dir():
            continue
        modified = stamp.stat().st_mtime
        if cutoff is not None and modified > cutoff:
            continue
        files = 0
        size = 0
        for dirpath, _dirs, filenames in os.walk(stamp):
            for filename in filenames:
                try:
                    size += os.lstat(os.path.join(dirpath, filename)).st_size
                    files += 1
                except OSError:
                    pass
        items.append(
            {"stamp": stamp.name, "files": files, "bytes": size,
             "modified": _iso(modified), "_path": stamp}
        )
    return items


class VolumeFiles:
    def __init__(
        self,
        roots: dict[str, Path],
        state_dir: Path,
        reload,
        commit,
        allow_private_urls: bool = False,
    ):
        self.roots = roots
        self.tmp_dir = state_dir / "tmp"
        self.upload_dir = state_dir / "uploads"
        self._locks: dict[str, asyncio.Lock] = {}
        self.cache = HashCache(state_dir / "hashes.json")
        self._reload = reload
        self._commit = commit
        self.allow_private_urls = allow_private_urls
        self.jobs: OrderedDict[str, dict] = OrderedDict()
        self._tasks: set[asyncio.Task] = set()
        self._client = None

    # ------------------------------------------------------------------ paths

    def _resolve(self, root: str, name) -> tuple[Path, Path, str]:
        if root not in self.roots:
            raise ToolError('root must be "input" or "output".')
        if not isinstance(name, str) or not name.strip():
            raise ToolError("A file name is missing.")
        name = name.strip()
        if name.startswith(("/", "\\")) or "\x00" in name:
            raise ToolError(f"Not allowed: {name!r}. Use a path relative to the folder.")
        # Modal mounts the volume through a symlink. resolve() follows it,
        # so resolve the folder too. Then both paths match.
        base = self.roots[root].resolve()
        path = (base / name).resolve()
        if not path.is_relative_to(base) or path == base:
            raise ToolError(f"Not allowed: {name!r}. The path is outside the folder.")
        rel = path.relative_to(base)
        if TRASH_NAME in rel.parts:
            raise ToolError(f"Not allowed: {name!r}. Use empty_trash for the trash folder.")
        return base, path, rel.as_posix()

    # --------------------------------------------------------- volume helpers

    async def _sync_view(self) -> None:
        # Get the changes that the GPU container made. This fails if a file
        # is open (for example a running download). That is not an error here.
        try:
            await self._reload()
        except Exception as exc:
            print(f"volume_files: reload skipped: {exc!r}")

    async def _commit_changes(self) -> str | None:
        try:
            await asyncio.to_thread(self.cache.save)
        except Exception as exc:
            print(f"volume_files: hash cache not saved: {exc!r}")
        try:
            await self._commit()
        except Exception as exc:
            print(f"volume_files: commit failed: {exc!r}")
            return f"The volume commit failed ({exc!r}). Other containers can not see the change yet."
        return None

    async def _hash(self, root: str, rel: str, path: Path) -> tuple[str, bool]:
        info = path.stat()
        key = f"{root}/{rel}"
        cached = self.cache.get(key, info.st_size, info.st_mtime_ns)
        if cached:
            return cached, True
        digest = await asyncio.to_thread(sha256_file, path)
        after = path.stat()
        if (after.st_size, after.st_mtime_ns) == (info.st_size, info.st_mtime_ns):
            self.cache.put(key, info.st_size, info.st_mtime_ns, digest)
            await asyncio.to_thread(self.cache.save)
        return digest, False

    def _remember(self, root: str, rel: str, path: Path, digest: str) -> None:
        info = path.stat()
        self.cache.put(f"{root}/{rel}", info.st_size, info.st_mtime_ns, digest)

    async def _spool(self, chunks, on_bytes=None) -> tuple[Path, str, int]:
        """Write a stream to a temporary file on the volume. Hash it on the way."""
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        temp = self.tmp_dir / f"{uuid.uuid4().hex}.part"
        digest = hashlib.sha256()
        size = 0
        buffer = bytearray()
        handle = open(temp, "wb")
        try:
            async for chunk in chunks:
                buffer += chunk
                size += len(chunk)
                if on_bytes:
                    on_bytes(size)
                if len(buffer) >= FLUSH:
                    data = bytes(buffer)
                    buffer.clear()
                    await asyncio.to_thread(_write_block, handle, digest, data)
            if buffer:
                await asyncio.to_thread(_write_block, handle, digest, bytes(buffer))
            handle.close()
        except BaseException:
            handle.close()
            temp.unlink(missing_ok=True)
            raise
        return temp, digest.hexdigest(), size

    # ----------------------------------------------------------- HTTP upload

    async def head_input(self, name: str) -> dict | None:
        """Used by HEAD /input/...: size and hash of an existing file."""
        _base, path, rel = self._resolve("input", name)
        await self._sync_view()
        if not path.is_file():
            return None
        digest, _cached = await self._hash("input", rel, path)
        return {"size": path.stat().st_size, "sha256": digest}

    async def put_input(self, name: str, chunks, expected: str | None, overwrite: bool = True) -> tuple[int, dict]:
        """Used by PUT /input/...: returns (HTTP status, JSON body)."""
        _base, dest, rel = self._resolve("input", name)
        if expected is not None and not _is_sha256(expected):
            raise ToolError("X-Sha256 must have 64 lowercase hex characters.")
        await self._sync_view()
        existing = dest.is_file()
        if dest.exists() and not existing:
            raise ToolError(f"{rel} is a folder.")
        old_hash = None
        if existing:
            old_hash, _cached = await self._hash("input", rel, dest)
            if expected and old_hash == expected:
                return 200, {"status": "skipped", "reason": "same sha256", "name": rel,
                             "size": dest.stat().st_size, "sha256": old_hash}
            if not overwrite:
                return 409, {"status": "exists", "name": rel, "sha256": old_hash,
                             "note": "The file has other content. Use overwrite=1."}
        temp, digest, size = await self._spool(chunks)
        try:
            if expected and digest != expected:
                temp.unlink(missing_ok=True)
                return 422, {"status": "hash_mismatch", "expected": expected, "received": digest}
            if existing and digest == old_hash:
                temp.unlink(missing_ok=True)
                return 200, {"status": "skipped", "reason": "same content", "name": rel,
                             "size": size, "sha256": digest}
            await asyncio.to_thread(_move_into_place, temp, dest)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        self._remember("input", rel, dest, digest)
        warning = await self._commit_changes()
        body = {"status": "replaced" if existing else "created", "name": rel,
                "size": size, "sha256": digest}
        if warning:
            body["warning"] = warning
        return (200 if existing else 201), body

    # ----------------------------------------------------- resumable upload

    def _upload_paths(self, upload_id) -> tuple[Path, Path]:
        if not isinstance(upload_id, str) or not _ID_RE.match(upload_id):
            raise ToolError("The upload id must have 16 to 64 letters, numbers, - or _.")
        return self.upload_dir / f"{upload_id}.json", self.upload_dir / f"{upload_id}.part"

    @staticmethod
    def _read_meta(meta_path: Path) -> dict | None:
        try:
            meta = json.loads(meta_path.read_text())
            return meta if isinstance(meta, dict) else None
        except (OSError, ValueError):
            return None

    @staticmethod
    def _write_meta(meta_path: Path, meta: dict) -> None:
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        temp = meta_path.with_name(meta_path.name + ".tmp")
        temp.write_text(json.dumps(meta))
        os.replace(temp, meta_path)

    @staticmethod
    def _drop_upload(meta_path: Path, part: Path) -> None:
        meta_path.unlink(missing_ok=True)
        part.unlink(missing_ok=True)

    @staticmethod
    def _safe_offset(meta: dict, part: Path) -> int:
        # The confirmed offset and the real file size must both allow the data.
        # Bytes after the confirmed offset can come from a crash. Ignore them.
        try:
            on_disk = part.stat().st_size
        except OSError:
            on_disk = 0
        return max(0, min(int(meta.get("offset", 0)), on_disk))

    def _lock(self, upload_id: str) -> asyncio.Lock:
        return self._locks.setdefault(upload_id, asyncio.Lock())

    def _purge_stale(self) -> None:
        if not self.upload_dir.is_dir():
            return
        cutoff = time.time() - UPLOAD_TTL
        for entry in self.upload_dir.iterdir():
            try:
                if entry.stat().st_mtime < cutoff and entry.suffix in (".json", ".part", ".tmp"):
                    entry.unlink()
            except OSError:
                pass

    async def upload_session(self, upload_id: str, info) -> tuple[int, dict]:
        """POST /chunks/...: start an upload or get the offset to resume from."""
        meta_path, part = self._upload_paths(upload_id)
        if not isinstance(info, dict):
            raise ToolError("The body must be a JSON object.")
        size = info.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ToolError("size must be a whole number that is 0 or more.")
        expected = info.get("sha256")
        if expected:
            expected = str(expected).strip().lower()
            if not _is_sha256(expected):
                raise ToolError("sha256 must have 64 hex characters.")
        else:
            expected = None
        overwrite = info.get("overwrite", True) is not False
        _base, dest, rel = self._resolve("input", info.get("name"))
        async with self._lock(upload_id):
            await self._sync_view()
            await asyncio.to_thread(self._purge_stale)
            if dest.exists() and not dest.is_file():
                raise ToolError(f"{rel} is a folder.")
            if dest.is_file():
                old_hash, _cached = await self._hash("input", rel, dest)
                if expected and old_hash == expected:
                    self._drop_upload(meta_path, part)
                    return 200, {"status": "skipped", "reason": "same sha256", "name": rel,
                                 "size": dest.stat().st_size, "sha256": old_hash}
                if not overwrite:
                    return 409, {"status": "exists", "name": rel, "sha256": old_hash,
                                 "note": "The file has other content."}
            meta = self._read_meta(meta_path)
            if meta and (meta.get("name"), meta.get("size"), meta.get("sha256")) != (rel, size, expected):
                self._drop_upload(meta_path, part)
                meta = None
            if meta is None:
                self.upload_dir.mkdir(parents=True, exist_ok=True)
                part.write_bytes(b"")
                meta = {"name": rel, "size": size, "sha256": expected, "offset": 0}
            offset = self._safe_offset(meta, part)
            if offset < size:
                os.truncate(part, offset)  # remove bytes after the confirmed offset
            meta.update(offset=offset, overwrite=overwrite)
            await asyncio.to_thread(self._write_meta, meta_path, meta)
            if offset >= size:  # an empty file, or all data arrived before a crash
                return await self._finish_upload(upload_id, meta, meta_path, part, dest, rel)
            return 200, {"status": "ready", "offset": offset, "size": size, "chunk_size": UPLOAD_CHUNK}

    async def upload_chunk(self, upload_id: str, offset: int, chunks) -> tuple[int, dict]:
        """PATCH /chunks/...: add the next part of the file at `offset`."""
        meta_path, part = self._upload_paths(upload_id)
        async with self._lock(upload_id):
            meta = self._read_meta(meta_path)
            if meta is None:
                return 404, {"status": "unknown_session",
                             "note": "Start the upload again with POST."}
            size = meta["size"]
            current = self._safe_offset(meta, part)
            if offset != current:
                return 409, {"status": "offset_mismatch", "offset": current}
            _base, dest, rel = self._resolve("input", meta["name"])
            got = 0
            buffer = bytearray()
            handle = open(part, "r+b")
            try:
                handle.seek(offset)
                handle.truncate()
                async for chunk in chunks:
                    if offset + got + len(buffer) + len(chunk) > size:
                        raise ToolError("The chunk is larger than the rest of the file.")
                    buffer += chunk
                    if len(buffer) >= FLUSH:
                        data = bytes(buffer)
                        buffer.clear()
                        await asyncio.to_thread(handle.write, data)
                        got += len(data)
                if buffer:
                    data = bytes(buffer)
                    buffer.clear()
                    await asyncio.to_thread(handle.write, data)
                    got += len(data)
                await asyncio.to_thread(handle.flush)
                handle.close()
            except BaseException:
                # The client is gone or the data is wrong. Go back to the last confirmed offset.
                handle.close()
                try:
                    os.truncate(part, offset)
                except OSError:
                    pass
                raise
            if got == 0:
                return 400, {"status": "empty_chunk"}
            new_offset = offset + got
            meta["offset"] = new_offset
            await asyncio.to_thread(self._write_meta, meta_path, meta)
            if new_offset >= size:
                return await self._finish_upload(upload_id, meta, meta_path, part, dest, rel)
            if new_offset // COMMIT_EVERY != offset // COMMIT_EVERY:
                await self._commit_changes()  # keep the part file if the container stops
            return 200, {"status": "partial", "offset": new_offset}

    async def _finish_upload(self, upload_id, meta, meta_path: Path, part: Path, dest: Path, rel: str):
        digest = await asyncio.to_thread(sha256_file, part)
        expected = meta.get("sha256")
        if expected and digest != expected:
            self._drop_upload(meta_path, part)
            return 422, {"status": "hash_mismatch", "expected": expected, "received": digest,
                         "note": "The server removed the data. Upload the file again."}
        existing = dest.is_file()
        if existing:
            old_hash, _cached = await self._hash("input", rel, dest)
            if old_hash == digest:
                self._drop_upload(meta_path, part)
                return 200, {"status": "skipped", "reason": "same content", "name": rel,
                             "size": meta["size"], "sha256": digest}
            if not meta.get("overwrite", True):
                self._drop_upload(meta_path, part)
                return 409, {"status": "exists", "name": rel, "sha256": old_hash,
                             "note": "The file has other content."}
        await asyncio.to_thread(_move_into_place, part, dest)
        meta_path.unlink(missing_ok=True)
        self._locks.pop(upload_id, None)
        self._remember("input", rel, dest, digest)
        warning = await self._commit_changes()
        body = {"status": "replaced" if existing else "created", "name": rel,
                "size": meta["size"], "sha256": digest}
        if warning:
            body["warning"] = warning
        return (200 if existing else 201), body

    async def upload_abort(self, upload_id: str) -> tuple[int, dict]:
        """DELETE /chunks/...: remove an unfinished upload."""
        meta_path, part = self._upload_paths(upload_id)
        async with self._lock(upload_id):
            self._drop_upload(meta_path, part)
        self._locks.pop(upload_id, None)
        return 200, {"status": "aborted"}

    # ------------------------------------------------------------- MCP tool

    async def call(self, arguments) -> dict:
        try:
            if not isinstance(arguments, dict):
                raise ToolError("Arguments must be an object.")
            result = await self._dispatch(arguments)
            text = json.dumps(result, separators=(",", ":"))
            return {"content": [{"type": "text", "text": text}], "isError": False}
        except ToolError as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        except Exception as exc:  # keep the MCP session alive
            print(f"volume_files: unexpected error: {exc!r}")
            return {"content": [{"type": "text", "text": f"Unexpected error: {exc!r}"}], "isError": True}

    async def _dispatch(self, args: dict):
        action = args.get("action")
        handlers = {
            "list": self._list,
            "hash": self._hash_action,
            "fetch": self._fetch,
            "status": self._status,
            "delete": self._delete,
            "empty_trash": self._empty_trash,
        }
        if action not in handlers:
            raise ToolError(f"action must be one of: {', '.join(handlers)}.")
        return await handlers[action](args)

    async def _list(self, args: dict):
        root = args.get("root") or "input"
        if root not in self.roots:
            raise ToolError('root must be "input" or "output".')
        base = self.roots[root].resolve()
        start = base
        folder = args.get("folder")
        if folder:
            _b, start, _r = self._resolve(root, folder)
        limit = args.get("limit", 50)
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise ToolError("limit must be a positive integer.")
        limit = min(limit, MAX_LIST)
        await self._sync_view()
        if not start.is_dir():
            raise ToolError("That folder does not exist.")
        found = await asyncio.to_thread(_scan_files, start, base, str(args.get("pattern") or ""))
        found.sort(key=lambda item: item[3], reverse=True)
        files = []
        for rel, size, mtime_ns, mtime in found[:limit]:
            entry = {"name": rel, "size": size, "modified": _iso(mtime)}
            digest = self.cache.get(f"{root}/{rel}", size, mtime_ns)
            if digest:
                entry["sha256"] = digest
            files.append(entry)
        return {"root": root, "total_files": len(found),
                "total_bytes": sum(item[1] for item in found), "shown": len(files), "files": files}

    async def _hash_action(self, args: dict):
        root = args.get("root") or "input"
        _base, path, rel = self._resolve(root, args.get("name"))
        await self._sync_view()
        if not path.is_file():
            raise ToolError(f"{rel} does not exist in {root}.")
        digest, cached = await self._hash(root, rel, path)
        return {"root": root, "name": rel, "size": path.stat().st_size,
                "sha256": digest, "from_cache": cached}

    async def _status(self, args: dict):
        job_id = args.get("job_id")
        if job_id:
            job = self.jobs.get(job_id)
            if not job:
                raise ToolError("Unknown job_id. The server forgets jobs when its container restarts.")
            return job
        return {"jobs": list(self.jobs.values())[-5:]}

    async def _delete(self, args: dict):
        root = args.get("root")
        if root not in self.roots:
            raise ToolError('delete needs root: "input" or "output".')
        names = args.get("names")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            raise ToolError("delete needs names: a list of relative file paths.")
        if len(names) > MAX_NAMES:
            raise ToolError(f"At most {MAX_NAMES} names for each call.")
        confirm = args.get("confirm") is True
        await self._sync_view()
        selected, missing, refused = [], [], []
        total = 0
        for name in names:
            try:
                _base, path, rel = self._resolve(root, name)
            except ToolError as exc:
                refused.append({"name": name, "reason": str(exc)})
                continue
            if path.is_dir():
                refused.append({"name": rel, "reason": "It is a folder."})
            elif not path.exists():
                missing.append(rel)
            else:
                size = path.stat().st_size
                total += size
                selected.append((rel, path, size))
        deleted = []
        warning = None
        if confirm:
            for rel, path, size in selected:
                try:
                    path.unlink()
                    self.cache.drop(f"{root}/{rel}")
                    deleted.append({"name": rel, "size": size})
                except OSError as exc:
                    refused.append({"name": rel, "reason": repr(exc)})
            if deleted:
                warning = await self._commit_changes()
        result = {
            "dry_run": not confirm,
            "note": ("Nothing was deleted. Ask the user, then call again with confirm:true."
                     if not confirm else f"Deleted {len(deleted)} file(s) for good."),
            ("deleted" if confirm else "would_delete"):
                deleted if confirm else [{"name": r, "size": s} for r, _p, s in selected],
            "missing": missing,
            "refused": refused,
            "total_bytes": total if not confirm else sum(d["size"] for d in deleted),
        }
        if warning:
            result["warning"] = warning
        return result

    async def _empty_trash(self, args: dict):
        root = args.get("root")
        if root is not None and root not in self.roots:
            raise ToolError('root must be "input" or "output".')
        roots = [root] if root else list(self.roots)
        days = args.get("older_than_days", 0)
        if not isinstance(days, (int, float)) or isinstance(days, bool) or days < 0:
            raise ToolError("older_than_days must be a number that is 0 or more.")
        confirm = args.get("confirm") is True
        await self._sync_view()
        report = []
        removed_bytes = 0
        removed_any = False
        for name in roots:
            trash = self.roots[name].resolve() / TRASH_NAME
            items = await asyncio.to_thread(_scan_trash, trash, days * 86400)
            for item in items:
                path = item.pop("_path")
                item["root"] = name
                if confirm:
                    try:
                        await asyncio.to_thread(shutil.rmtree, path)
                        item["removed"] = True
                        removed_bytes += item["bytes"]
                        removed_any = True
                    except OSError as exc:
                        item["removed"] = False
                        item["error"] = repr(exc)
                report.append(item)
        warning = await self._commit_changes() if removed_any else None
        total = sum(i["bytes"] for i in report)
        result = {
            "dry_run": not confirm,
            "note": ("Nothing was removed. Ask the user, then call again with confirm:true."
                     if not confirm else "The listed trash folders are gone for good."),
            "trash_folders": report,
            "total_bytes": total,
        }
        if confirm:
            result["freed_bytes"] = removed_bytes
        if warning:
            result["warning"] = warning
        return result

    # ----------------------------------------------------------------- fetch

    async def _fetch(self, args: dict):
        url = args.get("url")
        if not isinstance(url, str) or not url:
            raise ToolError("fetch needs url.")
        name = args.get("name")
        if not name:
            name = unquote(Path(urlsplit(url).path).name)
        _base, dest, rel = self._resolve("input", name)
        expected = args.get("sha256")
        if expected is not None:
            expected = str(expected).strip().lower()
            if not _is_sha256(expected):
                raise ToolError("sha256 must have 64 hex characters.")
        overwrite = args.get("overwrite") is True
        await self._check_url(url)
        await self._sync_view()
        if dest.exists() and not dest.is_file():
            raise ToolError(f"{rel} is a folder.")
        if dest.is_file() and expected:
            old_hash, _cached = await self._hash("input", rel, dest)
            if old_hash == expected:
                return {"status": "skipped", "reason": "The file exists and has this sha256. Nothing was downloaded.",
                        "name": rel, "sha256": old_hash}
        job = {"job_id": "j" + uuid.uuid4().hex[:8], "state": "running", "name": rel,
               "url": url, "bytes": 0, "total_bytes": None, "started": _iso(time.time())}
        self.jobs[job["job_id"]] = job
        while len(self.jobs) > MAX_JOBS:
            self.jobs.popitem(last=False)
        task = asyncio.create_task(self._run_fetch(job, url, rel, dest, expected, overwrite))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return {"status": "started", "job_id": job["job_id"], "name": rel,
                "note": "Use action:status with this job_id to see the result."}

    async def _run_fetch(self, job, url, rel, dest: Path, expected, overwrite) -> None:
        temp = None
        try:
            existing = dest.is_file()
            async with self._open_stream(url) as response:
                length = response.headers.get("content-length")
                job["total_bytes"] = int(length) if length and length.isdigit() else None
                if existing and not overwrite and job["total_bytes"] is not None \
                        and job["total_bytes"] != dest.stat().st_size:
                    job.update(state="done", result="kept_existing_different",
                               note="The file exists and the size is different. Nothing was changed. Use overwrite:true to replace it.")
                    return
                temp, digest, size = await self._spool(
                    response.aiter_bytes(CHUNK), lambda n: job.__setitem__("bytes", n))
            if expected and digest != expected:
                temp.unlink(missing_ok=True)
                job.update(state="error", error=f"sha256 mismatch. Expected {expected}, got {digest}.")
                return
            if existing:
                old_hash, _cached = await self._hash("input", rel, dest)
                if old_hash == digest:
                    temp.unlink(missing_ok=True)
                    job.update(state="done", result="skipped", sha256=digest,
                               note="The file already has this content. It was not changed.")
                    return
                if not overwrite:
                    temp.unlink(missing_ok=True)
                    job.update(state="done", result="kept_existing_different", sha256=digest,
                               note="The file exists with other content. Nothing was changed. Use overwrite:true to replace it.")
                    return
            await asyncio.to_thread(_move_into_place, temp, dest)
            temp = None
            self._remember("input", rel, dest, digest)
            warning = await self._commit_changes()
            job.update(state="done", result="replaced" if existing else "created",
                       size=size, sha256=digest)
            if warning:
                job["warning"] = warning
        except ToolError as exc:
            job.update(state="error", error=str(exc))
        except Exception as exc:
            print(f"volume_files: fetch failed: {exc!r}")
            job.update(state="error", error=f"Download failed: {exc!r}")
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
            job["finished"] = _iso(time.time())

    def _http(self):
        if self._client is None:
            import httpx

            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=False)
        return self._client

    def _open_stream(self, url: str):
        return _RedirectStream(self, url)

    async def _check_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ToolError("url must start with http:// or https://.")
        if self.allow_private_urls:
            return
        port = parts.port or (443 if parts.scheme == "https" else 80)
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(
                parts.hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ToolError(f"Can not resolve the host: {exc}") from exc
        # This check runs before the request. A DNS answer could change
        # between the two steps. The server holds no secret that the URL can
        # reach, except the comfyui-mcp port on localhost, which this check blocks.
        for info in infos:
            address = ipaddress.ip_address(info[4][0].split("%")[0])
            if address.version == 6 and address.ipv4_mapped:
                address = address.ipv4_mapped
            if not address.is_global:
                raise ToolError("The URL points to a private or local address. This is not allowed.")


class _RedirectStream:
    """Open a GET stream. Check each redirect target before the request."""

    def __init__(self, files: VolumeFiles, url: str):
        self.files = files
        self.url = url
        self.response = None

    async def __aenter__(self):
        client = self.files._http()
        url = self.url
        for _ in range(MAX_REDIRECTS + 1):
            await self.files._check_url(url)
            response = await client.send(client.build_request("GET", url), stream=True)
            if response.status_code in (301, 302, 303, 307, 308) and response.headers.get("location"):
                await response.aclose()
                url = urljoin(url, response.headers["location"])
                continue
            if response.status_code != 200:
                code = response.status_code
                await response.aclose()
                raise ToolError(f"The download failed. The server answered HTTP {code}.")
            self.response = response
            return response
        raise ToolError("The URL has too many redirects.")

    async def __aexit__(self, *exc_info):
        if self.response is not None:
            await self.response.aclose()


# ------------------------------------------------------ MCP message helpers


def parse_rpc(body: bytes) -> dict | None:
    """Return a single JSON-RPC request as a dict. Batches return None."""
    try:
        message = json.loads(body)
    except ValueError:
        return None
    return message if isinstance(message, dict) else None


def _add_tool(message) -> bool:
    result = message.get("result") if isinstance(message, dict) else None
    tools = result.get("tools") if isinstance(result, dict) else None
    if not isinstance(tools, list) or result.get("nextCursor"):
        return False
    if any(isinstance(t, dict) and t.get("name") == TOOL_NAME for t in tools):
        return False
    tools.append(TOOL_DEFINITION)
    return True


def add_tool_to_tools_list(body: bytes, content_type: str) -> bytes:
    """Add volume_files to a tools/list reply (JSON or server-sent events)."""
    try:
        if "text/event-stream" in content_type:
            events = re.split(r"\r?\n\r?\n", body.decode("utf-8"))
            out = []
            for event in events:
                lines = event.splitlines()
                data = [ln[5:][1:] if ln[5:].startswith(" ") else ln[5:]
                        for ln in lines if ln.startswith("data:")]
                if data:
                    try:
                        message = json.loads("\n".join(data))
                    except ValueError:
                        message = None
                    if message is not None and _add_tool(message):
                        lines = [ln for ln in lines if not ln.startswith("data:")]
                        lines.append("data: " + json.dumps(message))
                        event = "\n".join(lines)
                out.append(event)
            return "\n\n".join(out).encode("utf-8")
        message = json.loads(body)
        return json.dumps(message).encode("utf-8") if _add_tool(message) else body
    except (ValueError, UnicodeDecodeError):
        return body
