"""CLI for kmemo — a four-layer, proposal-gated memory harness.

Commands (only active when memory.provider == kmemo in config.yaml):
  hermes kmemo review              list pending proposals
  hermes kmemo review <id>         show one proposal's full diff + rationale
  hermes kmemo approve <id>        apply proposal -> entries (with provenance)
  hermes kmemo reject <id>         archive proposal as rejected
  hermes kmemo list [--layer L]    list active entries
  hermes kmemo routes              list topic->skill routing table
  hermes kmemo status              counts + db path

The待审 UI (块 D2) deliberately stays at the糙 CLI level for v0.1.
"""

from __future__ import annotations

import os


def _get_store():
    """Open the kmemo store using the same config resolution as the provider."""
    import yaml
    from hermes_constants import get_hermes_home

    hermes_home = str(get_hermes_home())
    db_path = hermes_home + "/kmemo.db"
    config_path = get_hermes_home() / "config.yaml"
    if config_path.exists():
        try:
            with open(config_path, encoding="utf-8-sig") as f:
                cfg = yaml.safe_load(f) or {}
            kc = (cfg.get("plugins", {}) or {}).get("kmemo", {}) or {}
            raw = kc.get("db_path", db_path)
            db_path = str(raw).replace("$HERMES_HOME", hermes_home).replace(
                "${HERMES_HOME}", hermes_home)
        except Exception:
            pass

    # Import the store module directly (works whether loaded as bundled or user plugin)
    import importlib.util
    store_file = os.path.join(os.path.dirname(__file__), "store.py")
    spec = importlib.util.spec_from_file_location("_kmemo_store_cli", store_file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.KmemoStore(db_path=db_path), db_path


# ---------------------------------------------------------------------------
# argparse setup
# ---------------------------------------------------------------------------

def register_cli(parser) -> None:
    sub = parser.add_subparsers(dest="kmemo_command")

    p_review = sub.add_parser("review", help="List pending proposals, or show one by id")
    p_review.add_argument("id", nargs="?", type=int, help="Proposal id to inspect")

    p_approve = sub.add_parser("approve", help="Approve a proposal (apply to memory)")
    p_approve.add_argument("id", type=int)

    p_reject = sub.add_parser("reject", help="Reject a proposal (archive)")
    p_reject.add_argument("id", type=int)

    p_list = sub.add_parser("list", help="List active memory entries")
    p_list.add_argument("--layer", choices=["meta", "user", "agent"], default=None)

    sub.add_parser("routes", help="List topic->skill routing table")
    sub.add_parser("status", help="Show counts and db path")

    p_serve = sub.add_parser("serve", help="Launch the local web review panel")
    p_serve.add_argument("--port", type=int, default=8765, help="Port (default 8765)")
    p_serve.add_argument("--no-open", action="store_true",
                         help="Do not auto-open the browser")


# ---------------------------------------------------------------------------
# handler
# ---------------------------------------------------------------------------

def kmemo_command(args) -> None:
    cmd = getattr(args, "kmemo_command", None)
    if not cmd:
        _print_help()
        return

    if cmd == "serve":
        import importlib.util
        serve_file = os.path.join(os.path.dirname(__file__), "serve.py")
        spec = importlib.util.spec_from_file_location("_kmemo_serve", serve_file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.run_server(port=getattr(args, "port", 8765),
                       open_browser=not getattr(args, "no_open", False))
        return

    try:
        store, db_path = _get_store()
    except Exception as e:
        print(f"  kmemo: could not open store: {e}")
        return

    try:
        if cmd == "review":
            _cmd_review(store, getattr(args, "id", None))
        elif cmd == "approve":
            _cmd_approve(store, args.id)
        elif cmd == "reject":
            _cmd_reject(store, args.id)
        elif cmd == "list":
            _cmd_list(store, getattr(args, "layer", None))
        elif cmd == "routes":
            _cmd_routes(store)
        elif cmd == "status":
            _cmd_status(store, db_path)
        else:
            _print_help()
    finally:
        store.close()


def _print_help() -> None:
    print("""
kmemo — memory harness

  hermes kmemo review            list pending proposals
  hermes kmemo review <id>       show one proposal (full diff + rationale)
  hermes kmemo approve <id>      apply proposal to memory
  hermes kmemo reject <id>       reject (archive) proposal
  hermes kmemo list [--layer L]  list active entries
  hermes kmemo routes            topic -> skill routing table
  hermes kmemo status            counts + db path
""")


def _cmd_review(store, proposal_id) -> None:
    if proposal_id is None:
        pending = store.list_proposals(status="pending")
        if not pending:
            print("  No pending proposals. Memory is clean.\n")
            return
        print(f"\n  {len(pending)} pending proposal(s):\n")
        for p in pending:
            summary = (p["proposed_content"] or "")[:50]
            print(f"  #{p['id']:<4} {p['action']:<7} [{p['target_layer']}] {summary}")
        print("\n  Inspect: hermes kmemo review <id>   "
              "Approve: hermes kmemo approve <id>   Reject: hermes kmemo reject <id>\n")
        return

    p = store.get_proposal(proposal_id)
    if not p:
        print(f"  Proposal #{proposal_id} not found.\n")
        return
    print(f"\n  Proposal #{p['id']}  ({p['status']})")
    print(f"  action      : {p['action']}")
    print(f"  layer       : {p['target_layer']}")
    if p["target_id"]:
        print(f"  target_id   : {p['target_id']}")
    print(f"  source      : {p['source']}  session={p['source_session']}")
    print(f"  created_at  : {p['created_at']}")
    print(f"\n  diff:\n    {(p['diff'] or '').replace(chr(10), chr(10) + '    ')}")
    if p["rationale"]:
        print(f"\n  rationale:\n    {p['rationale']}")
    if p["status"] == "pending":
        print(f"\n  -> hermes kmemo approve {p['id']}   |   hermes kmemo reject {p['id']}\n")
    else:
        print()


def _cmd_approve(store, proposal_id) -> None:
    try:
        r = store.approve_proposal(proposal_id)
        print(f"  Approved #{proposal_id}: {r}\n")
    except ValueError as e:
        print(f"  {e}\n")


def _cmd_reject(store, proposal_id) -> None:
    try:
        store.reject_proposal(proposal_id)
        print(f"  Rejected #{proposal_id} (archived).\n")
    except ValueError as e:
        print(f"  {e}\n")


def _cmd_list(store, layer) -> None:
    entries = store.list_entries(layer=layer)
    if not entries:
        print(f"  No active entries{(' in layer ' + layer) if layer else ''}.\n")
        return
    print(f"\n  {len(entries)} active entr{'y' if len(entries)==1 else 'ies'}"
          f"{(' in ' + layer) if layer else ''}:\n")
    for e in entries:
        print(f"  #{e['id']:<4} [{e['layer']}] (trust={e['trust']}) {e['content'][:70]}")
    print()


def _cmd_routes(store) -> None:
    routes = store.list_routes()
    if not routes:
        print("  No routes defined.\n")
        return
    print(f"\n  {len(routes)} route(s):\n")
    for r in routes:
        trg = f" [{r['trigger']}]" if r.get("trigger") else ""
        note = f"  ({r['note']})" if r.get("note") else ""
        print(f"  {r['topic']}{trg} -> {r['target']}{note}")
    print()


def _cmd_status(store, db_path) -> None:
    c = store.counts()
    print(f"""
  kmemo status
    db        : {db_path}
    meta      : {c['meta']} entries
    user      : {c['user']} entries
    agent     : {c['agent']} entries
    routes    : {c['routes']}
    pending   : {c['pending']} proposal(s) awaiting review
""")
