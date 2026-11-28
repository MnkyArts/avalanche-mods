# avalanche-mods

The indexer behind the mod browser at [projavalanche.com/mods](https://projavalanche.com/mods/). Mods are not
submitted here: a creator's own GitHub repository is listed when it has the topic `project-avalanche-mod`, a listing
file, a licence and a release that passes the game's check. [Publish a mod](https://projavalanche.com/mods/publish/)
has the rules, and [the mod template](https://github.com/MnkyArts/avalanche-mod-template) does the releases.

## Removing a mod

The one job done by hand. Add an entry to [`removed.toml`](removed.toml) (editing it on GitHub is fine):

```toml
[[remove]]
name = "some-mod"
reason = "it holds the game's own files"
```

The mod leaves the browser within about 10 minutes. `[[ban]]` with `owner = "github-login"` removes every project of
an account and ignores its new ones. Copies players already installed keep working until the master server's
blocklist names their files.

## How it runs

On the project's server, as a Coolify application from this repository (`docker-compose.yaml`). Every 30 minutes,
and within minutes after a change to `removed.toml`, it:

1. finds the repositories with the topic (GitHub's search) and applies the gates: a licence GitHub recognises, an
   account at least 7 days old, at most 10 projects an account, a name no other repository holds, not removed or
   banned, a valid `avalanche-mod.toml`;
2. checks every new release's zip with the game's own tools: `ssx-assets mod install` (the launcher's zip reader)
   into a throwaway folder, then `ssx-assets mod check` (every file decoded, ids against the base game, no game
   bytes) and the master server's blocklist. A version is checked once; its verdict is kept by the asset's digest;
3. re-encodes the icon and the gallery pictures as WebP, named by their SHA-256;
4. writes `index.json`, signs it (Ed25519, `index.json.sig`), and asks for a website build when something changed.

The game's checker and the game data it compares against are mounted from the server's disk and are never part of
this repository or its image: `/srv/avalanche-mods/checker` (`ssx-assets` and its helpers `ssx-script-check`,
`ssx-map-check`, `ssx-shader-check`, built from the game's source for the server), `/srv/avalanche-mods/game-data`
(`content.tsv` and `big/`) and, for the shader check, the engine's shader sources it composes a hook with
(`/srv/avalanche-mods/checker-src/ssx-bevy-src`, the `ssx-bevy/src` folder of the same source). A shader hook's check
composes it with every variant of its family and takes about 20 minutes on the server; a run spends at most
`CHECK_BUDGET` on checks and leaves further new releases to the next one, their earlier versions listed meanwhile. The published files are served at `https://projavalanche.com/registry/v1/`; the
website copies what it shows at build time and verifies the signature first.

| Setting | What |
| --- | --- |
| `SIGNING_KEY` | the Ed25519 seed, base64 (`python -m indexer keygen`); the website's `MODS_INDEX_PUBLIC_KEY` is its public half |
| `GITHUB_TOKEN` | optional: a token without permissions raises GitHub's limit from 60 to 5 000 requests an hour |
| `INTERVAL` | seconds between runs (1800) |
| `CHECK_TIMEOUT`, `CHECK_BUDGET` | one check's limit (3600 s) and the checking time a run spends (900 s) |

The website is built when its list changes (within minutes for a removal, at most every 15 minutes otherwise, and
every 6 hours for the download counts alone). The indexer has no Coolify token and no route to Coolify: it writes
`deploy-wanted` into its state volume, and a timer on the server ([`host/`](host)) asks Coolify's API for the build.
Installed once:

```sh
sudo install -m 0755 host/avalanche-mods-deploy /usr/local/sbin/
sudo install -m 0644 host/avalanche-mods-deploy.service host/avalanche-mods-deploy.timer /etc/systemd/system/
sudo install -d -m 0700 /etc/avalanche-mods   # deploy.env and the token file, see the script's header
sudo systemctl enable --now avalanche-mods-deploy.timer
```

`docker exec <container> touch /state/run-now` starts a run at once. `/registry/v1/status.json` says when the last
one ran and how it went.

## Locally

```sh
pip install -r requirements.txt
python -m indexer keygen > key.env
set -a; . ./key.env; set +a
STATE_DIR=./state CHECKER=path/to/ssx-assets GAME_DATA=path/to/Game-Data/Extracted \
  python -m indexer once --repo owner/some-mod
```
