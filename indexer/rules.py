"""The rules the index must meet: the website's reader (Project-Avalanche-Website src/data/mods/read.ts) refuses an
index that breaks one and fails its build, so creator text is cleaned to them here, and every project is checked
against them before it is published. Also the listing file's rules (projavalanche.com/mods/publish/)."""
from __future__ import annotations

import re
import tomllib
from datetime import datetime, timezone

# Control characters, bidirectional overrides and isolates, zero-width characters, line separators and the BOM.
HOSTILE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f؜​-‏ -‮⁠-⁩﻿]")
HOSTILE_LINE = re.compile("[\x00-\x1f\x7f-\x9f؜​-‏ -‮⁠-⁩﻿]")

NAME = re.compile(r"^[a-z0-9_.-]{1,64}$")
DEVICE = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$")
RESERVED = {"maps", "gamemodes", "scripts", "libraries", "check", "publish", "page", "v1", "media", "ssx", "ava"}
SEMVER = re.compile(r"^(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})$")
TAG = re.compile(r"^v?((0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8}))$")
REPO = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
BRANCH = re.compile(r"^[A-Za-z0-9._/-]{1,255}$")
SPDX = re.compile(r"^[A-Za-z0-9.+-]{1,64}$")
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")

TYPES = ["mod", "map", "gamemode", "script", "library"]
CATEGORIES = ["cosmetic", "overhaul", "quality-of-life", "realism", "fun", "competitive", "soundtrack", "translation",
              "accessibility", "utility"]
CONTAINS = ["riders", "boards", "gear", "textures", "props", "animations", "tricks", "maps", "gamemodes", "events",
            "tuning", "skies", "postfx", "particles", "sounds", "music", "movies", "menus", "fonts", "translations",
            "markers", "scripts"]
NEEDS = ["client-scripts", "shader-code", "actionscript"]

# A content id's kind (Content-IDs-and-Kinds) and what the browser calls it.
KIND_CONTAINS = {
    "texture": "textures", "material": "textures", "model": "props", "object": "props", "character": "riders",
    "gear": "gear", "board": "boards", "anim": "animations", "trick": "tricks", "drop": "events", "event": "events",
    "map": "maps", "gamemode": "gamemodes", "lighting": "skies", "sky": "skies", "postfx": "postfx",
    "particles": "particles", "sound": "sounds", "music": "music", "movie": "movies", "ui": "menus", "font": "fonts",
    "string": "translations", "tuning": "tuning", "scoring": "tuning", "marker": "markers",
}
# The kinds a `presentation` server switches off (Client-Mods-on-Servers).
RIDE_KINDS = {"tuning", "scoring", "event", "drop", "lighting", "object", "model", "character", "gear", "board",
              "anim", "trick"}

LIMITS = {"readme": 200_000, "notes": 40_000, "description": 4_096, "versions": 500, "gallery": 12, "reasons": 64}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def iso(s: str) -> str:
    """GitHub's dates as the website reads them: UTC, whole seconds."""
    d = datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def nbytes(s: str) -> int:
    return len(s.encode("utf-8"))


def cut(s: str, limit: int) -> str:
    """At most `limit` bytes of UTF-8, cut at a character."""
    b = s.encode("utf-8")
    return s if len(b) <= limit else b[:limit].decode("utf-8", "ignore")


def text(s: object, limit: int) -> str:
    """Text that may hold line breaks: CRs turned into line breaks, hostile characters dropped."""
    s = str(s or "").replace("\r\n", "\n").replace("\r", "\n")
    return cut(HOSTILE.sub("", s), limit)


def line(s: object, limit: int) -> str:
    """One line: control and hostile characters become spaces, runs of spaces one."""
    s = re.sub(r" {2,}", " ", HOSTILE_LINE.sub(" ", str(s or ""))).strip()
    return cut(s, limit).strip()


def package_name_problem(name: str) -> str | None:
    if not NAME.match(name) or DEVICE.match(name) or name in (".", ".."):
        return f"\"{name}\" is not a package name (a-z 0-9 _ . -, at most 64)"
    if name in RESERVED:
        return f"\"{name}\" is reserved: it is a page of the mod browser or the game's own namespace"
    return None


def semver_key(v: str) -> tuple[int, int, int]:
    a, b, c = v.split(".")
    return int(a), int(b), int(c)


# ------------------------------------------------------------------ the listing file
LINK_KEYS = ["issues", "discord", "donate", "wiki"]


def _line_of(src: str, key: str) -> int | None:
    m = re.search(rf'^\s*"?{re.escape(key)}"?\s*=', src, re.M)
    return src.count("\n", 0, m.start()) + 1 if m else None


def read_listing(raw: bytes) -> tuple[dict | None, list[str]]:
    """avalanche-mod.toml as {summary, categories, icon, images, links}, or the reasons it is not valid."""
    reasons: list[str] = []

    def err(msg: str, key: str | None = None) -> None:
        ln = _line_of(src, key) if key else None
        reasons.append(f"avalanche-mod.toml{f':{ln}' if ln else ''}: {msg}")

    if len(raw) > 64 * 1024:
        return None, ["avalanche-mod.toml: larger than 64 KiB"]
    try:
        src = raw.decode("utf-8")
        doc = tomllib.loads(src)
    except UnicodeDecodeError:
        return None, ["avalanche-mod.toml: not UTF-8"]
    except tomllib.TOMLDecodeError as e:
        return None, [f"avalanche-mod.toml: not valid TOML: {e}"]
    for key in doc:
        if key not in ("format", "summary", "categories", "gallery", "links"):
            err(f"unknown key `{key}`, expected format, summary, categories, gallery or links", key)
    if doc.get("format") != 1:
        err("`format = 1` is missing", "format")
    summary = doc.get("summary")
    if not isinstance(summary, str) or not summary.strip() or "\n" in summary or len(summary) > 120 or HOSTILE.search(summary):
        err("`summary` must be one line of 1 to 120 characters", "summary")
    cats = doc.get("categories")
    if not isinstance(cats, list) or not 1 <= len(cats) <= 3 or len(set(map(str, cats))) != len(cats):
        err("`categories` must list 1 to 3 different categories", "categories")
        cats = []
    for c in cats:
        if c not in CATEGORIES:
            err(f"unknown category \"{c}\", expected one of {', '.join(CATEGORIES)}", "categories")
    gallery = doc.get("gallery", {})
    if not isinstance(gallery, dict) or set(gallery) - {"icon", "images"}:
        err("[gallery] may hold `icon` and `images` only", "gallery")
        gallery = {}

    def path_ok(p: object) -> bool:
        return isinstance(p, str) and 0 < len(p) <= 256 and not p.startswith("/") and ".." not in p.split("/") \
            and "\\" not in p and re.fullmatch(r"[A-Za-z0-9_.+/ -]+", p) is not None

    icon = gallery.get("icon")
    if icon is not None and not path_ok(icon):
        err("`icon` must be a path in the repository, like media/icon.png", "icon")
        icon = None
    images = gallery.get("images", [])
    out_images = []
    if not isinstance(images, list) or len(images) > 12:
        err("`images` must list at most 12 pictures", "images")
        images = []
    for i, img in enumerate(images):
        if not isinstance(img, dict) or set(img) - {"file", "caption"} or not path_ok(img.get("file")):
            err(f"images[{i}] must be {{ file = \"media/….jpg\", caption = \"…\" }}", "images")
            continue
        cap = img.get("caption", "")
        if not isinstance(cap, str) or "\n" in cap or len(cap) > 200 or HOSTILE.search(cap):
            err(f"images[{i}]: the caption must be one line of at most 200 characters", "images")
            continue
        out_images.append({"file": img["file"], "caption": cap})
    links = doc.get("links", {})
    out_links = {}
    if not isinstance(links, dict):
        err("[links] must be a table", "links")
        links = {}
    for key, url in links.items():
        if key not in LINK_KEYS:
            err(f"unknown link `{key}`, expected one of {', '.join(LINK_KEYS)}", key)
        elif not isinstance(url, str) or not https_ok(url):
            err(f"`{key}` must be a plain https:// address", key)
        elif key == "discord" and not https_ok(url, ["discord.gg", "discord.com"]):
            err("`discord` must be a discord.gg or discord.com invite", key)
        else:
            out_links[key] = url
    if reasons:
        return None, reasons
    return {"summary": summary.strip(), "categories": cats, "icon": icon, "images": out_images, "links": out_links}, []


def https_ok(url: str, hosts: list[str] | None = None) -> bool:
    """A plain https URL, as the website's reader takes it: no credentials, no port, no spaces."""
    m = re.fullmatch(r"https://([A-Za-z0-9.-]+)(/[^\s]*)?", url)
    if not m or len(url) > 2048 or HOSTILE_LINE.search(url):
        return False
    host = m.group(1).lower()
    return hosts is None or any(host == h or host.endswith("." + h) for h in hosts)


# ------------------------------------------------------------------ the package's facts
# The revision of what facts() reads: a pass read with an older one is read again (run.py).
FACTS = 2


def replaces_game_text(folder) -> bool:
    """Whether the package's string tables (strings/<lang>.toml, found by the game by their folder, not through the
    manifest) replace the game's own texts: a TXT_ key, any case. Other keys only add strings, such as the names of
    a package's new tricks."""
    for f in sorted((folder / "strings").glob("*.toml"))[:16]:
        try:
            if f.stat().st_size > 4 * 1024 * 1024:
                continue
            table = tomllib.loads(f.read_text("utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        if any(str(k).upper().startswith("TXT_") for k in table):
            return True
    return False


def facts(manifest: dict, folder=None) -> dict:
    """What the browser shows about a version, from its resource.toml and, for its string tables, the installed
    package's folder (both already accepted by the game's check)."""
    res = manifest.get("resource", {})
    kinds = set()
    for table in ("add", "override", "patch"):
        for cid in (manifest.get(table) or {}):
            kind = str(cid).split(":", 1)[-1].split("/", 1)[0]
            kinds.add(kind)
    if folder is not None and replaces_game_text(folder):
        kinds.add("string")
    contains = {KIND_CONTAINS[k] for k in kinds if k in KIND_CONTAINS}
    scripts = manifest.get("scripts") or {}
    if any(scripts.get(k) for k in ("client", "server", "shared")):
        contains.add("scripts")
    needs = []
    if scripts.get("client") or scripts.get("shared"):
        needs.append("client-scripts")
    if (manifest.get("shaders") or {}).get("files"):
        needs.append("shader-code")
    if (manifest.get("actionscript") or {}).get("files"):
        needs.append("actionscript")
    requires = []
    for r in (manifest.get("dependencies") or {}).get("require", []) or []:
        m = re.match(r"^\s*([a-z0-9_.-]{1,64})\s*(.*?)\s*$", str(r))
        if m and package_name_problem(m.group(1)) is None:
            requires.append({"name": m.group(1), "range": line(m.group(2), 128)})
    return {
        "name": str(res.get("name", "")),
        "version": str(res.get("version", "")),
        "title": line(res.get("title") or res.get("name", ""), 256),
        "authors": [a for a in (line(x, 256) for x in (res.get("authors") or [])[:1024]) if a],
        "description": text(res.get("description", ""), LIMITS["description"]),
        "api": int(res.get("api", 1)),
        "type": res.get("type", "mod") if res.get("type", "mod") in TYPES else "mod",
        "contains": [c for c in CONTAINS if c in contains],
        "online": "ride" if kinds & RIDE_KINDS else "looks",
        "needs": needs,
        "requires": requires,
        "changes": {"replaces": len(manifest.get("override") or {}), "adds": len(manifest.get("add") or {}),
                    "patches": len(manifest.get("patch") or {})},
    }


# ------------------------------------------------------------------ the website's reader, for each project
class Invalid(Exception):
    pass


def _check(cond: bool, path: str, msg: str) -> None:
    if not cond:
        raise Invalid(f"{path}: {msg}")


def _line_ok(v: object, maxb: int, minlen: int = 1) -> bool:
    return isinstance(v, str) and not HOSTILE_LINE.search(v) and nbytes(v) <= maxb and len(v.strip()) >= minlen


def _media_ok(m: object) -> bool:
    return isinstance(m, dict) and set(m) == {"file", "width", "height"} and re.fullmatch(r"[0-9a-f]{64}\.webp", str(m["file"])) \
        is not None and all(isinstance(m[k], int) and 16 <= m[k] <= 4096 for k in ("width", "height"))


def validate_project(p: dict) -> None:
    """The website's reader (read.ts `project()`), key for key: raises Invalid with the first problem."""
    path = f"projects.{p.get('name')}"
    _check(package_name_problem(str(p.get("name"))) is None, path, "name")
    _check(p["type"] in TYPES, path, "type")
    _check(_line_ok(p["title"], 256), path, "title")
    _check(_line_ok(p["summary"], 480), path, "summary")
    _check(isinstance(p["description"], str) and not HOSTILE.search(p["description"]) and nbytes(p["description"]) <= 4096, path, "description")
    _check(all(_line_ok(a, 256) for a in p["authors"]) and len(p["authors"]) <= 1024, path, "authors")
    full = p["repo"]["full_name"]
    _check(REPO.match(full) is not None, path, "repo.full_name")
    _check(BRANCH.match(p["repo"]["default_branch"]) is not None and ".." not in p["repo"]["default_branch"], path, "default_branch")
    _check(p["owner"]["login"].lower() == full.split("/")[0].lower(), path, "owner")
    _check(1 <= len(p["categories"]) <= 3 and all(c in CATEGORIES for c in p["categories"]), path, "categories")
    _check(p["licence"] is None or SPDX.match(p["licence"]) is not None, path, "licence")
    for k, v in p["links"].items():
        _check(k in LINK_KEYS and https_ok(v, ["discord.gg", "discord.com"] if k == "discord" else None), path, f"links.{k}")
    _check(ISO.match(p["published"]) is not None and ISO.match(p["updated"]) is not None, path, "dates")
    _check(p["icon"] is None or _media_ok(p["icon"]), path, "icon")
    _check(len(p["gallery"]) <= 12, path, "gallery")
    for g in p["gallery"]:
        _check(_media_ok(g["image"]) and _media_ok(g["thumb"]) and _line_ok(g["caption"], 200, 0), path, "gallery")
    vs = p["versions"]
    _check(0 < len(vs) <= 500, path, "versions")
    _check(len({v["version"] for v in vs}) == len(vs), path, "a version twice")
    for i, v in enumerate(vs):
        vp = f"{path}.versions[{i}]"
        _check(i == 0 or vs[i - 1]["date"] >= v["date"], vp, "not newest first")
        _check(SEMVER.match(v["version"]) is not None and v["channel"] in ("release", "beta"), vp, "version")
        _check(1 <= v["api"] <= 1000 and ISO.match(v["date"]) is not None, vp, "api or date")
        _check(v["asset"]["url"].startswith(f"https://github.com/{full}/releases/download/") and https_ok(v["asset"]["url"], ["github.com"]), vp, "asset.url")
        _check(22 <= v["asset"]["size"] <= 2 ** 31 and HEX64.match(v["asset"]["sha256"]) is not None, vp, "asset")
        _check(all(c in CONTAINS for c in v["contains"]) and v["online"] in ("looks", "ride"), vp, "contains")
        _check(all(n in NEEDS for n in v["needs"]), vp, "needs")
        _check(all(package_name_problem(r["name"]) is None and _line_ok(r["range"], 128, 0) for r in v["requires"]), vp, "requires")
        _check(all(0 <= v["changes"][k] <= 16_384 for k in ("replaces", "adds", "patches")), vp, "changes")
        _check(SEMVER.match(v["checked"]["with"]) is not None, vp, "checked")
