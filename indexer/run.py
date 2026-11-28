"""One indexing run: every repository with the topic, through the gates and the game's check, into the index.

Nothing is reviewed by a person. A version is checked once (its verdict is kept by the asset's id and digest); the
repository's listing file, README and pictures are read again when its default branch moved. What GitHub's rate
limit leaves unread keeps its last result until the next run."""
from __future__ import annotations

import hashlib
import shutil
import time
import tomllib
import traceback
from datetime import datetime
from pathlib import Path

from . import media, package, rules
from .github import GitHub, GitHubError, OutOfBudget, TooLarge

MiB = 1024 * 1024
DAY = 86_400


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} {msg}", flush=True)


def ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def sha(b: bytes | str) -> str:
    return hashlib.sha256(b.encode() if isinstance(b, str) else b).hexdigest()


# ---------------------------------------------------------------- removals
def read_removed(raw: bytes) -> dict:
    """removed.toml: [[remove]] name, reason, free_name; [[ban]] owner, reason. Strict: an unknown key is an error."""
    doc = tomllib.loads(raw.decode("utf-8"))
    for k in doc:
        if k not in ("format", "remove", "ban"):
            raise ValueError(f"unknown key `{k}`")
    out = {"remove": {}, "ban": {}}
    for e in doc.get("remove", []):
        if set(e) - {"name", "reason", "free_name", "date"} or not isinstance(e.get("name"), str):
            raise ValueError(f"[[remove]] {e}: expected name, reason, free_name, date")
        out["remove"][e["name"]] = {"reason": rules.line(e.get("reason", ""), 300), "free_name": bool(e.get("free_name", False))}
    for e in doc.get("ban", []):
        if set(e) - {"owner", "reason", "date"} or not isinstance(e.get("owner"), str):
            raise ValueError(f"[[ban]] {e}: expected owner, reason, date")
        out["ban"][e["owner"].lower()] = rules.line(e.get("reason", ""), 300)
    return out


class Run:
    def __init__(self, cfg, state: dict, gh: GitHub, checker: str, only: list[str] | None = None):
        self.cfg, self.state, self.gh, self.checker, self.only = cfg, state, gh, checker, only
        self.toolset = package.toolset(cfg.checker)
        self.check_seconds = 0.0
        self.now = time.time()
        self.now_iso = rules.now_iso()
        self.work = cfg.state / "work"
        self.media_dir = cfg.state / "public" / "v1" / "media"
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.removed = state.get("removed", {"remove": {}, "ban": {}})
        self.blocked = set(state.get("blocklist", []))
        self.checked = 0

    # -------------------------------------------------------------- inputs
    def load_blocklist(self) -> None:
        try:
            import json
            doc = json.loads(self.gh.get(self.cfg.blocklist_url, 16 * MiB))
            hashes = [h for h in doc.get("resources", []) if isinstance(h, str) and rules.HEX64.match(h)]
            self.blocked = set(hashes)
            self.state["blocklist"] = sorted(self.blocked)
        except Exception as e:  # the master unreachable: the list read last stays
            log(f"blocklist: {e}; keeping the {len(self.blocked)} entries read before")

    def repositories(self) -> list[dict]:
        if self.only:
            return [r for r in (self.gh.api(f"/repos/{full}") for full in self.only) if r]
        items: list[dict] = []
        for page in range(1, 11):
            r = self.gh.api(f"/search/repositories?q=topic:{self.cfg.topic}&per_page=100&page={page}", resource="search")
            if r.get("incomplete_results"):
                raise GitHubError("GitHub's search answered incompletely: the run stops, the index stays as it was")
            items += r["items"]
            if len(r["items"]) < 100:
                break
        return items

    # -------------------------------------------------------------- gates
    def banned(self, owner: dict) -> str | None:
        ids = self.state.setdefault("banned_ids", {})
        login = owner["login"].lower()
        if login in self.removed["ban"]:
            ids[str(owner["id"])] = self.removed["ban"][login]  # a renamed account stays banned
        return ids.get(str(owner["id"])) if str(owner["id"]) in ids else None

    def account_problem(self, owner: dict) -> str | None:
        owners = self.state.setdefault("owners", {})
        o = owners.get(str(owner["id"]))
        if not o:
            u = self.gh.api(f"/users/{owner['login']}")
            if not u:
                return f"the account {owner['login']} cannot be read"
            o = owners[str(owner["id"])] = {"login": owner["login"], "created_at": u["created_at"]}
        listed_from = ts(o["created_at"]) + self.cfg.min_account_days * DAY
        if self.now < listed_from:
            day = time.strftime("%Y-%m-%d", time.gmtime(listed_from))
            return f"the GitHub account {owner['login']} is younger than {self.cfg.min_account_days} days: its projects are listed from {day}"
        return None

    # -------------------------------------------------------------- the repository's files
    def refresh_listing(self, r: dict, it: dict) -> None:
        pushed = it.get("pushed_at") or ""
        if r.get("listing_at") == pushed and self.now - r.get("listing_read", 0) < 6 * 3600:
            return
        full, ref = it["full_name"], it["default_branch"]
        reasons: list[str] = []
        listing = None
        raw = self.gh.raw(full, ref, "avalanche-mod.toml", 64 * 1024)
        if raw is None:
            reasons.append("avalanche-mod.toml is missing: projavalanche.com/mods/publish/ shows what it holds")
        else:
            listing, reasons = rules.read_listing(raw)
        try:
            readme_raw = self.gh.raw(full, ref, "README.md", 1 * MiB)
        except TooLarge:
            readme_raw = None
            reasons.append("README.md is larger than 1 MiB")
        readme = rules.text(readme_raw.decode("utf-8", "replace"), rules.LIMITS["readme"]) if readme_raw else None
        icon, gallery = None, []
        cache = self.state.setdefault("media", {})
        if listing:
            def made(path: str, limit: int, kind: str):
                try:
                    data = self.gh.raw(full, ref, path, limit)
                except TooLarge:
                    reasons.append(f"{path}: larger than {limit // MiB} MiB")
                    return None
                if data is None:
                    reasons.append(f"avalanche-mod.toml: {path} is not in the repository")
                    return None
                key = f"{kind}:{sha(data)}"
                hit = cache.get(key)
                if hit and all((self.media_dir / m["file"]).exists() for m in (hit if isinstance(hit, list) else [hit])):
                    return hit
                try:
                    out = media.icon(data, self.media_dir) if kind == "icon" else list(media.picture(data, self.media_dir))
                except media.MediaError as e:
                    reasons.append(f"{path}: {e}")
                    return None
                cache[key] = out
                return out
            if listing["icon"]:
                icon = made(listing["icon"], MiB, "icon")
            for img in listing["images"]:
                pics = made(img["file"], 8 * MiB, "picture")
                if pics:
                    gallery.append({"image": pics[0], "thumb": pics[1], "caption": rules.line(img["caption"], 200)})
        r.update(listing=listing if not reasons else None, listing_reasons=reasons, readme=readme, icon=icon,
                 gallery=gallery, listing_read=self.now)
        # raw.githubusercontent.com may serve a file up to 5 minutes old: read soon after a push, read again next run.
        r["listing_at"] = pushed if pushed and self.now - ts(pushed) > 600 else None

    # -------------------------------------------------------------- versions
    def verdict(self, r: dict, rel: dict, a: dict) -> dict:
        """The kept verdict on a release asset, or a new one from the game's tools."""
        key = str(a["id"])
        old = r["versions"].get(key)
        same = old and old.get("updated_at") == a.get("updated_at") and old.get("size") == a.get("size") \
            and old.get("digest") == a.get("digest")
        # A refusal is tried again when it may depend on other packages (they may be listed by now) or when the
        # checker's tools changed. A pass stays: a new checker does not unlist a version that worked. A pass whose
        # facts were read by an older facts() is checked once more for them, and stays a pass whatever that finds.
        reread = bool(same and old["verdict"]["ok"] and old.get("facts", 1) < rules.FACTS)
        if same and not reread and (old["verdict"]["ok"]
                                    or (not old["verdict"].get("requires") and old.get("toolset") == self.toolset)):
            return old
        if self.check_seconds >= self.cfg.check_budget:
            # This run has checked enough: the next one goes on (a version kept as listed stays so meanwhile).
            if reread:
                return old
            return {"verdict": package.Verdict(False, ["waiting to be checked: the indexer checks it in one of its "
                                                       "next runs (every 30 minutes)"]).to_json(), "hashes": []}
        started = time.monotonic()
        self.work.mkdir(parents=True, exist_ok=True)
        dl = self.work / f"{a['id']}.zip"
        digest = None
        try:
            _, digest = self.gh.download(a["browser_download_url"], dl, 2048 * MiB)
            if a.get("digest") and a["digest"] != f"sha256:{digest}":
                verdict = package.Verdict(False, ["the downloaded zip is not the file GitHub lists (its SHA-256 differs)"])
            else:
                verdict = self.check(dl)
        except TooLarge as e:
            verdict = package.Verdict(False, [str(e)])
        self.check_seconds += time.monotonic() - started
        if reread and not verdict.ok:
            dl.unlink(missing_ok=True)
            old["facts"] = rules.FACTS
            log(f"  {r['full_name']} {rel['tag_name']}: kept as listed (reading its facts again failed: "
                + "; ".join(verdict.reasons[:2]) + ")")
            return old
        v = {"tag": rel["tag_name"], "release": rel["id"], "size": a.get("size"), "updated_at": a.get("updated_at"),
             "digest": a.get("digest"), "sha256": digest, "hashes": verdict.hashes, "verdict": verdict.to_json(),
             "checked_with": self.checker, "toolset": self.toolset, "facts": rules.FACTS, "checked_at": self.now_iso}
        r["versions"][key] = v
        self.checked += 1
        if verdict.ok:
            zips = self.cfg.state / "zips"
            zips.mkdir(exist_ok=True)
            shutil.copyfile(dl, zips / f"{digest}.zip")
        dl.unlink(missing_ok=True)
        log(f"  {r['full_name']} {rel['tag_name']}: " + ("passes" if verdict.ok else "refused: " + "; ".join(verdict.reasons[:3])))
        return v

    def check(self, zip_path: Path) -> package.Verdict:
        work = self.work / "check"
        verdict = package.install_and_check(self.cfg, zip_path, work, [], self.blocked)
        if not verdict.ok and verdict.requires:
            deps = [p for p in (self.dependency_zip(n) for n in verdict.requires) if p]
            if deps:
                verdict = package.install_and_check(self.cfg, zip_path, work, deps, self.blocked)
        shutil.rmtree(work, ignore_errors=True)
        return verdict

    def dependency_zip(self, name: str) -> Path | None:
        """The newest listed zip of the package `name`, for a package that requires it."""
        rid = self.state.get("names", {}).get(name)
        r = self.state["repos"].get(str(rid)) if rid else None
        if not r:
            return None
        best = None
        for v in r["versions"].values():
            if v["verdict"]["ok"] and v.get("sha256") and (self.cfg.state / "zips" / f"{v['sha256']}.zip").exists():
                if best is None or rules.semver_key(v["verdict"]["facts"]["version"]) > rules.semver_key(best["verdict"]["facts"]["version"]):
                    best = v
        return self.cfg.state / "zips" / f"{best['sha256']}.zip" if best else None

    # -------------------------------------------------------------- one repository
    def repo(self, it: dict) -> tuple[dict | None, dict | None, list[str]]:
        """(project, its website text, reasons it is not listed)."""
        rid, full = str(it["id"]), it["full_name"]
        r = self.state["repos"].setdefault(rid, {"versions": {}})
        r.update(full_name=full, owner={"login": it["owner"]["login"], "id": it["owner"]["id"]},
                 default_branch=it["default_branch"], seen=self.now_iso)
        if (ban := self.banned(it["owner"])) is not None:
            return None, None, ["removed from the mod browser: the account is banned" + (f" ({ban})" if ban else "")]
        if it.get("fork"):
            return None, None, ["a fork: only the original repository is listed"]
        if it.get("private") or it.get("visibility", "public") != "public":
            return None, None, ["the repository is not public"]
        reasons: list[str] = []
        branch = it["default_branch"]
        if not rules.REPO.match(full):
            reasons.append("the repository's name has characters the mod browser does not take")
        if not rules.BRANCH.match(branch) or ".." in branch:
            reasons.append(f"the default branch's name \"{rules.line(branch, 100)}\" has characters the mod browser does not take")
        licence = (it.get("license") or {}).get("spdx_id")
        if not licence or licence == "NOASSERTION" or not rules.SPDX.match(licence):
            reasons.append("no licence GitHub recognises: add a LICENSE file (MIT, for example)")
            licence = None
        if p := self.account_problem(it["owner"]):
            reasons.append(p)
        self.refresh_listing(r, it)
        reasons += r["listing_reasons"]

        releases = self.gh.api(f"/repos/{full}/releases?per_page=100") or []
        cands, release_reasons = [], []  # (the release's date, why it is not listed)
        when = lambda rel: rel.get("published_at") or rel.get("created_at") or ""  # noqa: E731
        for rel in releases:
            if rel.get("draft"):
                continue
            tag = rules.line(rel.get("tag_name", ""), 100)
            m = rules.TAG.match(rel.get("tag_name") or "")
            if not m:
                release_reasons.append((when(rel), f"release {tag}: the tag is not a version like v1.2.0"))
                continue
            ver = m.group(1)
            zips = [a for a in rel.get("assets", []) if a.get("state", "uploaded") == "uploaded"
                    and rules.NAME.match(a["name"].removesuffix(f"-{ver}.zip")) and a["name"].endswith(f"-{ver}.zip")]
            if len(zips) != 1:
                release_reasons.append((when(rel), f"release {tag}: " + ("no asset" if not zips else "more than one asset") + f" named <name>-{ver}.zip"))
                continue
            cands.append((rel, zips[0], ver))
        date = lambda c: when(c[0])  # noqa: E731
        cands = sorted(cands, key=date, reverse=True)[:50]

        held = next((n for n, i in self.state.get("names", {}).items() if str(i) == rid), None)
        name, best, accepted = held, None, []
        for rel, a, ver in sorted(cands, key=date):
            v = self.verdict(r, rel, a)
            verdict = package.Verdict.from_json(v["verdict"])
            tag = rel["tag_name"]
            if verdict.ok and self.blocked & set(v.get("hashes", [])):
                verdict = package.Verdict(False, ["a file the Project Avalanche blocklist names"])
            if not verdict.ok:
                release_reasons += [(when(rel), f"release {tag}: {x}") for x in verdict.reasons[:10]]
                continue
            f = verdict.facts
            if f["version"] != ver:
                release_reasons.append((when(rel), f"release {tag}: the tag says {ver}, resource.toml says {f['version']}"))
                continue
            if name is None:
                problem = rules.package_name_problem(f["name"])
                other = self.state.get("names", {}).get(f["name"])
                if problem:
                    reasons.append(problem)
                    break
                if other is not None and str(other) != rid:
                    owner = self.state["repos"].get(str(other), {}).get("full_name", "another repository")
                    reasons.append(f"the name \"{f['name']}\" belongs to {owner}")
                    break
                name = f["name"]
            elif f["name"] != name:
                release_reasons.append((when(rel), f"release {tag}: the package's name is \"{f['name']}\"; this project is \"{name}\", and a name never changes"))
                continue
            if best and rules.semver_key(ver) <= rules.semver_key(best):
                release_reasons.append((when(rel), f"release {tag}: {ver} is not above {best}, released before it"))
                continue
            best = ver
            accepted.append((rel, a, v, f))

        if name and name in self.removed["remove"]:
            why = self.removed["remove"][name]["reason"]
            return None, None, ["removed from the mod browser" + (f": {why}" if why else "")]
        if not accepted:
            reasons += [t for _, t in release_reasons[-10:]] or ["no release with a zip yet: the Release workflow of the template makes one"]
        if reasons:
            return None, None, reasons
        # Listed; what a newer release than the listed ones was refused for still reaches the check page.
        newest = max(when(x[0]) for x in accepted)
        later = [t for d, t in release_reasons if d > newest][-10:]

        accepted.reverse()  # newest first
        release = next((x for x in accepted if not x[0].get("prerelease")), accepted[0])
        f = release[3]
        versions = []
        for rel, a, v, vf in accepted:
            versions.append({
                "version": vf["version"], "channel": "beta" if rel.get("prerelease") else "release", "api": vf["api"],
                "date": rules.iso(rel.get("published_at") or rel["created_at"]),
                "asset": {"url": a["browser_download_url"], "size": a["size"], "sha256": v["sha256"]},
                "contains": vf["contains"], "online": vf["online"], "needs": vf["needs"], "requires": vf["requires"],
                "changes": vf["changes"], "checked": {"with": v["checked_with"], "warnings": v["verdict"]["warnings"]},
                "downloads": a.get("download_count", 0),
            })
        listing = r["listing"]
        project = {
            "name": name, "type": f["type"], "title": f["title"] or name, "summary": rules.line(listing["summary"], 480),
            "description": f["description"], "authors": f["authors"],
            "repo": {"id": it["id"], "full_name": full, "default_branch": branch},
            "owner": {"login": it["owner"]["login"], "id": it["owner"]["id"]},
            "categories": listing["categories"], "licence": licence,
            "downloads": sum(v["downloads"] for v in versions),
            "published": min(v["date"] for v in versions), "updated": max(v["date"] for v in versions),
            "icon": r["icon"], "gallery": r["gallery"], "links": listing["links"], "versions": versions,
        }
        site = {"readme": r["readme"],
                "notes": {vf["version"]: rules.text(rel.get("body") or "", rules.LIMITS["notes"])
                          for rel, _, _, vf in accepted if (rel.get("body") or "").strip()}}
        return project, site, later

    # -------------------------------------------------------------- the run
    def run(self) -> tuple[dict, dict, dict]:
        self.load_blocklist()
        found = self.repositories()
        log(f"run: {len(found)} repositories with the topic; GitHub's core limit: {self.gh.remaining.get('core', '?')} left")
        projects, refused = [], []
        outcomes = self.state.setdefault("outcomes", {})
        for it in sorted(found, key=lambda x: x["full_name"].lower()):
            rid = str(it["id"])
            try:
                project, site, reasons = self.repo(it)
                outcomes[rid] = {"project": project, "site": site, "reasons": reasons}
            except OutOfBudget as e:
                log(f"  {it['full_name']}: {e}; its last result stays")
                o = outcomes.get(rid) or {"project": None, "site": None, "reasons": ["not read yet: try again later"]}
                project, site, reasons = o["project"], o["site"], o["reasons"]
            except Exception as e:  # one repository's problem never stops the others
                log(f"  {it['full_name']}: {type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")
                o = outcomes.get(rid) or {"project": None, "site": None, "reasons": ["the indexer could not read it this time"]}
                project, site, reasons = o["project"], o["site"], o["reasons"]
            if project:
                try:
                    rules.validate_project(project)
                except rules.Invalid as e:
                    log(f"  {it['full_name']}: not publishable: {e}")
                    project, reasons = None, [f"the mod browser cannot show it ({e})"]
            if project:
                projects.append((it, project, site))
            if reasons:
                refused.append({"repo": it["full_name"], "reasons": reasons})

        projects, more_refused = self.limits(projects)
        refused += more_refused
        names = self.state.setdefault("names", {})
        first = self.state.setdefault("first_listed", {})
        for it, p, _ in projects:
            names[p["name"]] = it["id"]
            first.setdefault(p["name"], self.now_iso)
        for name, e in self.removed["remove"].items():
            if e["free_name"]:
                names.pop(name, None)
        index = {"format": 1, "generated": self.now_iso, "checker": self.checker,
                 "projects": sorted((p for _, p, _ in projects), key=lambda p: p["name"])}
        site = {"format": 1, "projects": {p["name"]: s for _, p, s in projects}}
        since = self.state.setdefault("refused_since", {})
        merged: dict[str, dict] = {}
        for e in refused:
            m = merged.setdefault(e["repo"], {"repo": e["repo"], "reasons": []})
            m["reasons"] += [x for x in e["reasons"] if x not in m["reasons"]]
        out = []
        for e in sorted(merged.values(), key=lambda e: e["repo"].lower()):
            reasons = [x for x in (rules.line(x, 600) for x in e["reasons"]) if x][:rules.LIMITS["reasons"]] or ["not listed"]
            key = sha("\n".join(reasons))
            if since.get(e["repo"], {}).get("key") != key:
                since[e["repo"]] = {"key": key, "checked": self.now_iso}
            out.append({"repo": e["repo"], "checked": since[e["repo"]]["checked"], "reasons": reasons})
        log(f"run: {len(index['projects'])} listed, {len(out)} not listed, {self.checked} versions checked, "
            f"{self.gh.calls} API requests, {self.gh.remaining.get('core', '?')} left")
        return index, site, {"format": 1, "refused": out}

    def limits(self, projects: list) -> tuple[list, list]:
        """At most `max_per_owner` listed projects an account (the first listed keep their place), and the wave:
        more than `wave_limit` new projects in 24 hours pause new ones (updates go on)."""
        first = self.state.get("first_listed", {})
        order = sorted(projects, key=lambda x: (first.get(x[1]["name"], "9999"), x[1]["name"]))
        per_owner: dict[int, int] = {}
        recent = sum(1 for t in first.values() if self.now - ts(t) < DAY)
        kept, refused = [], []
        for it, p, s in order:
            oid = p["owner"]["id"]
            if per_owner.get(oid, 0) >= self.cfg.max_per_owner:
                refused.append({"repo": it["full_name"], "reasons": [f"more than {self.cfg.max_per_owner} projects of one account"]})
                continue
            if p["name"] not in first:
                if recent >= self.cfg.wave_limit:
                    log(f"WAVE: more than {self.cfg.wave_limit} new projects in 24 hours; {p['name']} waits")
                    refused.append({"repo": it["full_name"], "reasons": ["new projects are paused for a few hours (many arrived at once); it is listed after that, nothing to do"]})
                    continue
                recent += 1
            per_owner[oid] = per_owner.get(oid, 0) + 1
            kept.append((it, p, s))
        return kept, refused
