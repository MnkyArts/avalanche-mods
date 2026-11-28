"""One version's zip through the game's own tools: `mod install` (the launcher's zip reader and installer) into a
throwaway app folder, then `mod check` (the full package check, every file decoded, ids against the base game) on
what it installed. The facts the browser shows are read from the installed resource.toml afterwards."""
from __future__ import annotations

import hashlib
import os
import re
import resource
import shutil
import signal
import subprocess
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import blake3

from . import rules

FINDING = re.compile(r"^(?P<file>[^\n]*?)(?::(?P<line>\d+):(?P<col>\d+))?: (?P<sev>error|warning|note): (?P<msg>.*)$")
SUMMARY = re.compile(r"^check: (\d+) errors, (\d+) warnings")
INSTALLED = re.compile(r"^installed (\S+) (\S+) into ")


@dataclass
class Verdict:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    warnings: int = 0
    facts: dict | None = None
    requires: list[str] = field(default_factory=list)
    hashes: list[str] = field(default_factory=list)  # BLAKE3 of every file of a passing package (kept apart)

    def to_json(self) -> dict:
        return {"ok": self.ok, "reasons": self.reasons, "warnings": self.warnings, "facts": self.facts,
                "requires": self.requires}

    @staticmethod
    def from_json(d: dict) -> "Verdict":
        return Verdict(d["ok"], d.get("reasons", []), d.get("warnings", 0), d.get("facts"), d.get("requires", []))


def _limits() -> None:
    os.nice(10)  # the server's other services come first
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (3 << 30, 3 << 30))


def tool(checker: Path, args: list[str], home: Path, cwd: Path, timeout: int) -> tuple[int, str]:
    """Runs the game's tool with nothing of ours in its environment (no tokens, no keys); the whole process group is
    stopped at the timeout (its helpers too)."""
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "PROJECT_AVALANCHE_HOME": str(home),
           "LANG": "C.UTF-8", "TMPDIR": str(home)}
    p = subprocess.Popen([str(checker), *args], cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True, preexec_fn=_limits)
    try:
        out, _ = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        return 124, f"the check took longer than {timeout} s"
    return p.returncode, out[-256 * 1024:].decode("utf-8", "replace")


def _findings(out: str, prefix: str) -> tuple[list[str], int, int]:
    """The check's error lines as reasons ("resource.toml:17:1: …"), its error and warning counts."""
    reasons, errors, warnings = [], 0, 0
    for ln in out.splitlines():
        if m := SUMMARY.match(ln):
            errors, warnings = int(m.group(1)), int(m.group(2))
            continue
        m = FINDING.match(ln)
        if not m or m.group("sev") != "error":
            continue
        f = m.group("file")
        f = f[len(prefix):] if f.startswith(prefix) else ("" if f == prefix.rstrip("/") else f)
        where = f + (f":{m.group('line')}:{m.group('col')}" if m.group("line") else "")
        reasons.append(rules.line(f"{where}: {m.group('msg')}" if where else m.group("msg"), 600))
    return reasons, errors, warnings


def install_and_check(cfg, zip_path: Path, work: Path, dependencies: list[Path], blocked: set[str]) -> Verdict:
    """The verdict on one zip. `dependencies` are zips of listed packages installed first, for its [dependencies]."""
    shutil.rmtree(work, ignore_errors=True)
    home = work / "home"
    (home / "Mods").mkdir(parents=True)
    for dep in dependencies:
        tool(cfg.checker, ["mod", "install", str(dep)], home, work, 300)
    code, out = tool(cfg.checker, ["mod", "install", str(zip_path)], home, work, 300)
    m = next((INSTALLED.match(x) for x in out.splitlines() if INSTALLED.match(x)), None)
    if code != 0 or not m:
        lines = [x.removeprefix("Error: ").strip() for x in out.splitlines() if x.strip()]
        return Verdict(False, [rules.line(f"the zip does not install: {x}", 600) for x in lines[:8]] or ["the zip does not install"])
    name = m.group(1)
    folder = home / "Mods" / name
    if not (folder / "resource.toml").is_file():
        return Verdict(False, [f"the zip does not install as the package \"{name}\""])
    try:
        manifest = tomllib.loads((folder / "resource.toml").read_text("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        return Verdict(False, [rules.line(f"resource.toml: {e}", 600)])
    facts = rules.facts(manifest, folder)
    requires = [r["name"] for r in facts["requires"]]

    code, out = tool(cfg.checker, ["mod", "check", name, "--data", str(cfg.game_data)], home, home / "Mods",
                     cfg.check_timeout)
    reasons, errors, warnings = _findings(out, name + "/")
    if code != 0 and not reasons:
        reasons = [rules.line(x, 600) for x in out.splitlines()[-5:] if x.strip()] or [f"the check failed ({code})"]
    hashes: set[str] = set()
    if code == 0 and errors == 0 and not reasons:
        for p in sorted(folder.rglob("*")):
            if p.is_file():
                h = blake3.blake3(p.read_bytes()).hexdigest()
                hashes.add(h)
                if h in blocked:
                    reasons.append(f"{p.relative_to(folder).as_posix()}: a file the Project Avalanche blocklist names")
    ok = code == 0 and errors == 0 and not reasons
    return Verdict(ok, reasons[:rules.LIMITS["reasons"]], warnings, facts, requires, sorted(hashes) if ok else [])


TOOLS = ("ssx-assets", "ssx-script-check", "ssx-map-check", "ssx-shader-check")


def toolset(checker: Path) -> str:
    """The checker's folder as it is (each tool's SHA-256, or its absence): a refusal made with other tools, such as
    a script mod checked before ssx-script-check was installed, is checked again."""
    h = hashlib.sha256()
    for name in TOOLS:
        f = checker.parent / name
        h.update(name.encode() + b"=" + (hashlib.sha256(f.read_bytes()).digest() if f.is_file() else b"missing") + b";")
    return h.hexdigest()[:16]


def checker_version(checker: Path) -> str:
    """The game release the checker comes from ("ssx-assets 0.4.2")."""
    out = subprocess.run([str(checker), "--version"], capture_output=True, text=True, timeout=30).stdout
    m = re.search(r"(\d+\.\d+\.\d+)", out)
    if not m:
        raise RuntimeError(f"{checker} --version: {out.strip()!r}")
    return m.group(1)
