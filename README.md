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
4. writes `index.json`, signs it (Ed25519, `index.json.sig`), and asks Coolify to build the website when something
   changed.

The game's checker and the game data it compares against are mounted from the server's disk and are never part of
this repository or its image. The published files are served at `https://projavalanche.com/registry/v1/`; the
website copies what it shows at build time and verifies the signature first.

| Setting | What |
| --- | --- |
| `SIGNING_KEY` | the Ed25519 seed, base64 (`python -m indexer keygen`); the website's `MODS_INDEX_PUBLIC_KEY` is its public half |
| `GITHUB_TOKEN` | optional: a token without permissions raises GitHub's limit from 60 to 5 000 requests an hour |
| `COOLIFY_DEPLOY_URL`, `COOLIFY_TOKEN` | the website's deploy (a Coolify API token with the deploy permission) |
| `INTERVAL` | seconds between runs (1800) |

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
