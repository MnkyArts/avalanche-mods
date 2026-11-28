"""Writes the index, signs it, and asks Coolify to build the website when something changed.

Published under v1/: index.json and index.json.sig (Ed25519 over index.json's bytes, base64), site-<sha>.json and
refused-<sha>.json (named by their content; the signed index names them with their SHA-256), media/<sha>.webp."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .run import log


def dumps(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def private_key(b64: str) -> Ed25519PrivateKey:
    raw = base64.b64decode(b64.strip())
    if len(raw) != 32:
        raise ValueError("SIGNING_KEY must be the base64 of a 32-byte Ed25519 seed (python -m indexer keygen)")
    return Ed25519PrivateKey.from_private_bytes(raw)


def public_key_b64(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()


def keygen() -> tuple[str, str]:
    seed = os.urandom(32)
    return base64.b64encode(seed).decode(), public_key_b64(Ed25519PrivateKey.from_private_bytes(seed))


def _write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


def _stable(index: dict, site: dict, refused: dict) -> tuple[str, str]:
    """(everything but the date, everything but the date and the download counts): what decides a deploy."""
    plain = {**index, "generated": None}
    quiet = json.loads(json.dumps(plain))
    for p in quiet["projects"]:
        p["downloads"] = 0
        for v in p["versions"]:
            v["downloads"] = 0
    return sha(dumps([plain, site, refused])), sha(dumps([quiet, site, refused]))


def publish(cfg, state: dict, index: dict, site: dict, refused: dict) -> bool:
    """Writes a new generation when anything changed; False when it is the one published already."""
    out = cfg.state / "public" / "v1"
    out.mkdir(parents=True, exist_ok=True)
    pub = state.setdefault("published", {})
    every, significant = _stable(index, site, refused)
    if every == pub.get("every") and (out / "index.json").exists():
        return False
    site_bytes, refused_bytes = dumps(site), dumps(refused)
    extras = {}
    for kind, data in (("site", site_bytes), ("refused", refused_bytes)):
        h = sha(data)
        name = f"{kind}-{h[:12]}.json"
        if not (out / name).exists():
            _write(out / name, data)
        extras[kind] = {"file": name, "sha256": h}
    index = {**index, "extras": extras}
    index_bytes = dumps(index)
    sig = base64.b64encode(private_key(cfg.signing_key).sign(index_bytes)) + b"\n"
    # The signature first, then the index: a reader between the two renames gets a pair that does not verify and
    # fails safe (the website keeps its last build).
    _write(out / "index.json.sig", sig)
    _write(out / "index.json", index_bytes)
    was = set(pub.get("names", []))
    now = {p["name"] for p in index["projects"]}
    versions = {f"{p['name']}@{v['version']}" for p in index["projects"] for v in p["versions"]}
    # A project or a version gone (a removal, a failed re-check, a deleted release) deploys at once.
    urgent = bool(was - now) or bool(set(pub.get("versions", [])) - versions)
    pub.update(every=every, significant=significant, generated=index["generated"], names=sorted(now),
               versions=sorted(versions), urgent=pub.get("urgent", False) or urgent,
               files=[extras["site"]["file"], extras["refused"]["file"]] + pub.get("files", [])[:2])
    prune(cfg, state, index)
    log(f"published: {len(index['projects'])} projects, index {len(index_bytes)} bytes" + (", urgent" if urgent else ""))
    return True


def prune(cfg, state: dict, index: dict) -> None:
    """Media and text files no generation still names, a day after they were last written."""
    out = cfg.state / "public" / "v1"
    keep = set(state["published"].get("files", []))
    for r in state.get("repos", {}).values():
        for m in [r.get("icon")] + [x for g in r.get("gallery") or [] for x in (g["image"], g["thumb"])]:
            if m:
                keep.add(m["file"])
    for p in index["projects"]:
        for m in [p["icon"]] + [x for g in p["gallery"] for x in (g["image"], g["thumb"])]:
            if m:
                keep.add(m["file"])
    old = time.time() - 86_400
    for f in list(out.glob("site-*.json")) + list(out.glob("refused-*.json")) + list((out / "media").glob("*.webp")):
        if f.name not in keep and f.stat().st_mtime < old:
            f.unlink(missing_ok=True)
    zips = cfg.state / "zips"
    listed = {v["asset"]["sha256"] for p in index["projects"] for v in p["versions"][:1]}
    for z in zips.glob("*.zip") if zips.exists() else []:
        if z.stem not in listed and z.stat().st_mtime < old:
            z.unlink(missing_ok=True)


def maybe_deploy(cfg, state: dict) -> None:
    """Coolify builds the website: soon after a change that matters (at once for a removal), and for the download
    counts alone at most every few hours. With COOLIFY_DEPLOY_URL the indexer asks Coolify itself; without it, it
    writes /state/deploy-wanted and the server's timer (host/) asks, so no Coolify token or route is in here."""
    pub, d = state.get("published", {}), state.setdefault("deploy", {})
    if not pub.get("every") or pub["every"] == d.get("every"):
        return
    since = time.time() - d.get("last", 0)
    changed = pub["significant"] != d.get("significant")
    due = (changed and (since >= cfg.deploy_min_gap or (pub.get("urgent") and since >= 120))) \
        or since >= cfg.deploy_downloads_gap
    if not due:
        return
    if not (cfg.deploy_url and cfg.deploy_token):
        _write(cfg.state / "deploy-wanted", f"{int(time.time())}\n".encode())
        d.update(every=pub["every"], significant=pub["significant"], last=time.time())
        pub["urgent"] = False
        log("deploy: asked the server for a website build (deploy-wanted)")
        return
    req = urllib.request.Request(cfg.deploy_url, headers={"Authorization": f"Bearer {cfg.deploy_token}", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            body = res.read(4096).decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as e:
        log(f"deploy: {e}; tried again in a minute")
        d["last"] = time.time() - max(0, cfg.deploy_min_gap - 60)
        return
    d.update(every=pub["every"], significant=pub["significant"], last=time.time())
    pub["urgent"] = False
    log(f"deploy: the website is building ({body[:200]})")
