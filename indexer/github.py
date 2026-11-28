"""GitHub, read only: the REST API (conditional requests, so a quiet run costs little), the repositories' raw files
and the release downloads. Works without a token at a small scale (60 API requests an hour); GITHUB_TOKEN raises
that to 5 000."""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

API = "https://api.github.com"
UA = "avalanche-mods-indexer (+https://projavalanche.com/mods/)"
MAX_API_BYTES = 32 * 1024 * 1024


class GitHubError(Exception):
    pass


class OutOfBudget(GitHubError):
    """The rate limit is (nearly) spent: what is cached stays as it is until the next run."""


class TooLarge(GitHubError):
    pass


def _status(res) -> int:
    """The HTTP status (a file:// answer, used in tests, has none: 200)."""
    return getattr(res, "status", None) or getattr(res, "code", None) or 200


def _open(req: urllib.request.Request, timeout: float):
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        return e


class GitHub:
    def __init__(self, token: str | None, cache: dict):
        self.token = token
        self.cache = cache  # url -> [etag, body]
        self.remaining: dict[str, int] = {}
        self.reset: dict[str, int] = {}
        self.calls = 0
        self.reserve = 3

    def _limit(self, resource: str) -> None:
        left = self.remaining.get(resource)
        if left is not None and left <= self.reserve and time.time() < self.reset.get(resource, 0):
            until = time.strftime("%H:%M", time.gmtime(self.reset[resource]))
            raise OutOfBudget(f"GitHub's {resource} rate limit is spent until {until} UTC")

    def api(self, path: str, resource: str = "core"):
        """GET a JSON resource; None on 404. A 304 answer returns the cached body."""
        url = path if path.startswith("https://") else API + path
        self._limit(resource)
        req = urllib.request.Request(url, headers={
            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": UA})
        if self.token:
            req.add_unredirected_header("Authorization", f"Bearer {self.token}")
        cached = self.cache.get(url)
        if cached:
            req.add_header("If-None-Match", cached[0])
        res = _open(req, 30)
        with res:
            status = _status(res)
            body = res.read(MAX_API_BYTES + 1)
            h = res.headers
        self.calls += 1
        if h.get("X-RateLimit-Remaining") is not None:
            kind = h.get("X-RateLimit-Resource", resource)
            self.remaining[kind] = int(h["X-RateLimit-Remaining"])
            self.reset[kind] = int(h.get("X-RateLimit-Reset", "0"))
        if status == 304 and cached:
            return json.loads(cached[1])
        if status in (403, 429) and (h.get("X-RateLimit-Remaining") == "0" or h.get("Retry-After")):
            raise OutOfBudget(f"{url}: GitHub's rate limit (HTTP {status})")
        if status == 404:
            return None
        if status >= 400:
            raise GitHubError(f"{url}: HTTP {status}")
        if len(body) > MAX_API_BYTES:
            raise TooLarge(f"{url}: larger than {MAX_API_BYTES} bytes")
        text = body.decode("utf-8")
        if etag := h.get("ETag"):
            self.cache[url] = [etag, text]
        return json.loads(text)

    def raw(self, full_name: str, ref: str, path: str, limit: int) -> bytes | None:
        """A file of the repository at `ref`; None when it is not there. Not counted against the API's limit."""
        url = f"https://raw.githubusercontent.com/{full_name}/{quote(ref, safe='/')}/{quote(path, safe='/')}"
        res = _open(urllib.request.Request(url, headers={"User-Agent": UA}), 30)
        with res:
            status = _status(res)
            if status == 404:
                return None
            if status >= 400:
                raise GitHubError(f"{url}: HTTP {status}")
            data = res.read(limit + 1)
        if len(data) > limit:
            raise TooLarge(f"{path} is larger than {limit // 1024} KiB")
        return data

    def download(self, url: str, dest: Path, limit: int) -> tuple[int, str]:
        """A release asset into `dest`: its size and SHA-256."""
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/octet-stream"})
        h = hashlib.sha256()
        n = 0
        res = _open(req, 60)
        with res, open(dest, "wb") as f:
            status = _status(res)
            if status >= 400:
                raise GitHubError(f"{url}: HTTP {status}")
            while chunk := res.read(1 << 20):
                n += len(chunk)
                if n > limit:
                    raise TooLarge(f"the zip is larger than {limit // (1 << 20)} MiB")
                h.update(chunk)
                f.write(chunk)
        return n, h.hexdigest()

    def get(self, url: str, limit: int, timeout: float = 20) -> bytes:
        """Any other https resource (the master's blocklist, the removals file)."""
        res = _open(urllib.request.Request(url, headers={"User-Agent": UA}), timeout)
        with res:
            status = _status(res)
            if status >= 400:
                raise GitHubError(f"{url}: HTTP {status}")
            data = res.read(limit + 1)
        if len(data) > limit:
            raise TooLarge(f"{url}: larger than {limit} bytes")
        return data
