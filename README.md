# kmemo

[![ci](https://github.com/luckyfrog1/hermes-kmemo/actions/workflows/ci.yml/badge.svg)](https://github.com/luckyfrog1/hermes-kmemo/actions/workflows/ci.yml)

A four-layer, proposal-gated **memory harness** for [Hermes Agent](https://hermes-agent.nousresearch.com), packaged as a drop-in `MemoryProvider` plugin.

It replaces the built-in "inject everything, every turn, and let the agent write whatever it wants" memory model with something disciplined:

- **Proposal-gated writes** — the agent can *propose* memory changes but can **never write directly**. Every add/update/remove lands in a review queue and stays there until *you* approve it from the CLI or a local web panel.
- **Admission discipline** — only genuine cross-project principles live in the resident `meta` layer; facts about you live in `user`; single-task, procedural know-how is pushed out to Skills instead of bloating memory.
- **Layered loading** — base layers (`meta` + `user`) stay resident in the system prompt; a `routes` table points topics at the right Skills so they load on demand instead of all at once.
- **Zero source-code changes** — installs under `$HERMES_HOME/plugins/kmemo/`, activated by config only. `git pull` upgrades to Hermes never touch it.

## Why

Hermes' built-in `MEMORY.md` / `USER.md` are injected in full on every turn and the agent can auto-write to them. In practice that means the memory block grows until it eats most of your prompt budget, and low-signal entries accumulate because nothing gates what gets written.

kmemo fixes both problems: a hard admission bar for what's even eligible to be remembered, and a human approval step on the only write path.

## The four layers

| layer   | meaning                                              | resident? |
|---------|------------------------------------------------------|-----------|
| `meta`  | cross-project principles (must apply to ≥3 unrelated tasks) | yes |
| `user`  | facts about who the user is (preferences, role, habits)     | yes |
| `agent` | the agent's own identity / soul                      | reserved (v0.1: empty) |
| route   | topic → skill/pipeline routing (`routes` table)      | yes, thin |

Entries also carry a `scope`. Global entries are resident; topic-scoped entries are surfaced on demand via `prefetch()` when the turn matches.

## How writes work

```
agent calls kmemo_propose(...)   ->  row in review_queue (status=pending)
                                     NOTHING is written to entries yet
you run `hermes kmemo review`    ->  inspect the diff + rationale
you run `hermes kmemo approve N` ->  proposal applied to entries (with provenance)
        `hermes kmemo reject N`  ->  proposal archived as rejected
```

`update` never hard-deletes: it inserts a new row with a `supersedes` pointer and archives the old one, so you keep full history.

## Install

1. Copy the `kmemo/` directory from this repo into your Hermes plugins folder, so it lands at:

   ```
   $HERMES_HOME/plugins/kmemo/
   ```

   (The repo root holds only project metadata — `README`, `LICENSE`, `.gitignore`. The actual plugin is the `kmemo/` package, which is what Hermes loads.)

2. Activate it in `$HERMES_HOME/config.yaml`:

   ```yaml
   memory:
     provider: kmemo
     memory_enabled: false        # turn off built-in MEMORY.md injection
     user_profile_enabled: false  # turn off built-in USER.md injection
   plugins:
     kmemo:
       db_path: $HERMES_HOME/kmemo.db
   ```

   Disabling the two built-in switches makes the built-in memory store `None`, so the built-in background-review writer never spawns — kmemo owns the memory block alone.

3. Restart your agent. The kmemo memory block now appears in the system prompt, and the agent gets two tools: `kmemo_propose` and `kmemo_query`.

## Agent tools

- `kmemo_propose(action, target_layer, content, target_id?, rationale)` — enqueue a proposal (`add` / `update` / `remove`). **Never writes directly.**
- `kmemo_query(action, query?, layer?, topic?)` — read-only recall (`search` / `list` / `routes`).

## CLI

```
hermes kmemo review            list pending proposals
hermes kmemo review <id>       show one proposal (full diff + rationale)
hermes kmemo approve <id>      apply proposal -> entries (with provenance)
hermes kmemo reject <id>       archive proposal as rejected
hermes kmemo list [--layer L]  list active entries
hermes kmemo routes            topic -> skill routing table
hermes kmemo status            counts + db path
hermes kmemo serve [--port N]  launch the local web review panel
```

## Web review panel

```
hermes kmemo serve            # opens http://127.0.0.1:8765/
```

A single-page, dependency-free panel (Python stdlib `http.server` only — runs fully offline) that shows the full memory panorama (all four layers, plus shelved/dropped entries) and lets you approve/reject pending proposals with a click. It reads the same SQLite db as the CLI, so the two always agree.

To keep the panel always-on, run `serve_daemon.py` detached at login (a Startup shortcut on Windows, or a systemd user service / launchd agent on Linux/macOS). It honors these environment variables:

- `HERMES_HOME` — Hermes home directory (where `kmemo.db` lives).
- `HERMES_AGENT_ROOT` — path to the hermes-agent source tree (so `hermes_constants` is importable), if it isn't already on `PYTHONPATH`.
- `KMEMO_PANEL_PORT` — panel port (default `8765`).

## Migrating from built-in MEMORY.md / USER.md

`migrate.py` only *prepares*; it never auto-deletes or auto-decides.

```bash
# 1. Parse your existing files and emit a triage table with SUGGESTED dispositions
python migrate.py triage --memory MEMORY.md --user USER.md --json --out triage.json

# 2. Edit the 'decided' field in triage.json yourself (meta / user / agent / route / skill / drop)

# 3. Seed only the rows you confirmed
python migrate.py seed --from triage.json
```

Only rows with `decided` in (`meta` / `user` / `agent`) are written to entries; `route` rows go to the routes table; everything else is skipped for you to handle manually.

## Files

```
hermes-kmemo/
├── README.md
├── LICENSE
├── .gitignore
└── kmemo/              # the plugin package — copy this into $HERMES_HOME/plugins/
    ├── __init__.py     # MemoryProvider implementation + register(ctx) + tool schemas
    ├── plugin.yaml     # plugin discovery metadata
    ├── store.py        # SQLite: entries (4 layers) + routes + review_queue
    ├── cli.py          # hermes kmemo review/approve/reject/list/routes/status/serve
    ├── serve.py        # local web review panel (stdlib http.server, embedded single page)
    ├── serve_daemon.py # detached panel launcher (env-driven, cross-platform)
    └── migrate.py      # triage + seed from built-in MEMORY.md / USER.md
```

## A note on CJK recall

FTS5's default `unicode61` tokenizer doesn't segment CJK text (no whitespace → the whole entry becomes one token → substring `MATCH` fails for Chinese). Since kmemo's entry volume is intentionally tiny, recall uses deterministic `LIKE` substring matching, which is correct for both CJK and Latin scripts. No FTS5.

## Status

v0.1. Storage / provider / loading / write-path / review CLI / web panel / migration are all implemented. The `agent` layer is reserved and currently empty. Auto-extraction of proposals from conversation (v0.2) is intentionally not implemented yet — in v0.1 every write goes through an explicit `kmemo_propose` call.

## License

MIT — see [LICENSE](LICENSE).
