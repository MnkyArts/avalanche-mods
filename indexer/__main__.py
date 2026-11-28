"""The mod browser's indexer.

  python -m indexer serve                 the service: a run every INTERVAL seconds, removals within minutes, the
                                          published files on PORT
  python -m indexer once [--repo O/N]...  one run (with --repo: those repositories, topic or not), then exit
  python -m indexer keygen                a new signing key: SIGNING_KEY and the website's MODS_INDEX_PUBLIC_KEY
"""
from __future__ import annotations

import argparse
import ctypes
import json
import signal
import sys
import threading
import time
import traceback

from . import config, package, publish, server
from .github import GitHub
from .run import Run, log, read_removed


def load_state(cfg) -> dict:
    f = cfg.state / "state.json"
    return json.loads(f.read_text("utf-8")) if f.exists() else {"format": 1, "repos": {}}


def save_state(cfg, state: dict) -> None:
    f = cfg.state / "state.json"
    tmp = f.with_name("state.json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), "utf-8")
    tmp.replace(f)


def status(cfg, state: dict, **run) -> None:
    s = state.setdefault("status", {})
    s.update(run)
    s["published"] = state.get("published", {}).get("generated")
    s["deployed"] = state.get("deploy", {}).get("last")
    publish._write(cfg.state / "public" / "v1" / "status.json", publish.dumps(s))


def refresh_removed(cfg, state: dict, gh: GitHub) -> bool:
    """removed.toml from the registry repository; True when it changed. A file that does not read keeps the last."""
    try:
        raw = gh.get(cfg.removed_url, 1024 * 1024)
        removed = read_removed(raw)
    except Exception as e:
        log(f"removed.toml: {e}; the removals read before stay")
        return False
    if removed == state.get("removed"):
        return False
    state["removed"] = removed
    log(f"removed.toml: {len(removed['remove'])} removals, {len(removed['ban'])} bans")
    return True


def one_run(cfg, state: dict, gh: GitHub, checker: str, only=None) -> None:
    started = time.time()
    try:
        index, site, refused = Run(cfg, state, gh, checker, only).run()
        publish.publish(cfg, state, index, site, refused)
        status(cfg, state, last_run={"started": started, "finished": time.time(), "ok": True, "error": None,
                                     "listed": len(index["projects"]), "refused": len(refused["refused"]),
                                     "api_left": gh.remaining.get("core")})
    except Exception as e:
        log(f"run failed: {type(e).__name__}: {e}\n{traceback.format_exc(limit=5)}")
        status(cfg, state, last_run={"started": started, "finished": time.time(), "ok": False,
                                     "error": f"{type(e).__name__}: {e}"[:500]})
    finally:
        save_state(cfg, state)


def no_dump() -> None:
    """The process's memory and environment (the signing key) unreadable by the checker it starts, same user or not."""
    try:
        ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE = 4
    except (OSError, AttributeError):
        pass


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    once = sub.add_parser("once")
    once.add_argument("--repo", action="append")
    sub.add_parser("keygen")
    a = ap.parse_args()

    if a.cmd == "keygen":
        seed, public = publish.keygen()
        print(f"SIGNING_KEY={seed}\nMODS_INDEX_PUBLIC_KEY={public}")
        return 0

    cfg = config.load()
    if not cfg.signing_key:
        print("SIGNING_KEY is not set (python -m indexer keygen makes one)", file=sys.stderr)
        return 2
    publish.private_key(cfg.signing_key)
    no_dump()
    (cfg.state / "public" / "v1" / "media").mkdir(parents=True, exist_ok=True)
    state = load_state(cfg)
    gh = GitHub(cfg.github_token, state.setdefault("etags", {}))
    checker = package.checker_version(cfg.checker)
    log(f"indexer: checker {checker}, game data {cfg.game_data}, GitHub token {'set' if cfg.github_token else 'not set'}")

    if a.cmd == "once":
        refresh_removed(cfg, state, gh)
        one_run(cfg, state, gh, checker, a.repo)
        return 0 if state["status"]["last_run"]["ok"] else 1

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    httpd = server.serve(cfg.state / "public", cfg.port)
    log(f"serving the index on :{cfg.port}")
    next_run = next_removed = 0.0
    trigger = cfg.state / "run-now"
    while not stop.is_set():
        now = time.time()
        changed = False
        if now >= next_removed:
            changed = refresh_removed(cfg, state, gh)
            next_removed = now + cfg.removed_interval
        if changed or trigger.exists() or now >= next_run:
            trigger.unlink(missing_ok=True)
            gh.calls = 0
            one_run(cfg, state, gh, checker)
            next_run = time.time() + cfg.interval
        try:
            publish.maybe_deploy(cfg, state)
            save_state(cfg, state)
        except Exception as e:
            log(f"deploy: {type(e).__name__}: {e}")
        stop.wait(30)
    httpd.shutdown()
    save_state(cfg, state)
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
