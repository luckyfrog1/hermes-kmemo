"""kmemo migration tool — prepares format + triage; the user seeds content.

This tool NEVER auto-deletes or auto-decides. It only:
  1. parses existing MEMORY.md / USER.md into candidate entries (split by §)
  2. suggests a layer/disposition for each (meta / user / skill下沉 / route / archive)
  3. emits a triage table (markdown or json) for the user to review
  4. (after the user confirms) seeds confirmed entries into the kmemo SQLite store

The disposition is a SUGGESTION only. The user decides what actually goes in,
what gets dropped, and what sinks to a Skill. (Discipline: the AI never deletes memory on the user's behalf.)

Usage:
  python migrate.py triage --memory PATH --user PATH [--json]
  python migrate.py seed --from triage.json   # after the user edits dispositions
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys


# --- parsing ----------------------------------------------------------------

def parse_memory_file(path: str) -> list[str]:
    """Split a MEMORY.md/USER.md file into candidate entries.

    Files use '§' as the entry separator (Hermes built-in memory convention).
    Falls back to splitting on '## ' headers if no § present.
    """
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        text = f.read()
    if "§" in text:
        chunks = [c.strip() for c in text.split("§")]
    else:
        # split on markdown H2 headers, keep header with body
        parts = re.split(r"(?m)^(?=## )", text)
        chunks = [c.strip() for c in parts]
    return [c for c in chunks if c]


# --- triage heuristics (SUGGESTION ONLY) ------------------------------------

_USER_HINTS = ("用户", "偏好", "他", "她", "设备", "习惯", "I ", "my ", "me ")
_SKILL_HINTS = ("步骤", "命令", "踩过", "陷阱", "操作", "SOP", "流程", "怎么")
_ROUTE_HINTS = ("skill", "load skill", "见 skill", "→", "->", "topic")
_ARCHIVE_HINTS = ("已废弃", "旧路径", "过期", "deprecated", "已删除")


def suggest_disposition(entry: str, source_file: str) -> str:
    """Return a suggested disposition. NEVER authoritative — the user decides."""
    low = entry.lower()
    if any(h.lower() in low for h in _ARCHIVE_HINTS):
        return "archive"
    if any(h in entry for h in _SKILL_HINTS):
        return "skill下沉"      # procedural/single-context -> belongs in a Skill
    if any(h in entry for h in _ROUTE_HINTS):
        return "route?"          # might be a topic->skill routing entry
    if "user" in source_file.lower() or any(h in entry for h in _USER_HINTS):
        return "user"
    return "meta?"               # default guess: cross-project principle (verify ≥3 scopes)


def triage(memory_path: str, user_path: str) -> list[dict]:
    rows: list[dict] = []
    for src in (memory_path, user_path):
        if not src:
            continue
        for i, entry in enumerate(parse_memory_file(src)):
            first_line = entry.splitlines()[0][:60] if entry else ""
            rows.append({
                "source": os.path.basename(src),
                "index": i,
                "title": first_line,
                "suggested": suggest_disposition(entry, src),
                "decided": "",          # user fills: meta/user/agent/skill/route/drop
                "content": entry,
            })
    return rows


# --- output -----------------------------------------------------------------

def emit_markdown(rows: list[dict]) -> str:
    out = ["# kmemo 迁移分诊表\n",
           "> suggested = AI suggestion (advisory only). The decided column is filled by the user:",
           "> meta / user / agent / skill下沉 / route / drop。\n",
           "| # | source | suggested | decided | title |",
           "|---|--------|-----------|---------|-------|"]
    for n, r in enumerate(rows):
        out.append(f"| {n} | {r['source']} | {r['suggested']} | "
                   f"{r['decided'] or '—'} | {r['title']} |")
    return "\n".join(out) + "\n"


def seed(triage_json_path: str, db_path: str | None = None) -> dict:
    """Seed confirmed entries into kmemo store.

    Reads a triage json where the user has filled the 'decided' field.
    Only rows with decided in (meta/user/agent) are written to entries;
    'route' rows are written to routes; everything else (skill下沉/drop/'')
    is skipped — the user handles those manually.
    """
    with open(triage_json_path, encoding="utf-8") as f:
        rows = json.load(f)

    import importlib.util
    store_file = os.path.join(os.path.dirname(__file__), "store.py")
    spec = importlib.util.spec_from_file_location("_kmemo_store_migrate", store_file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    if not db_path:
        from hermes_constants import get_hermes_home
        db_path = str(get_hermes_home()) + "/kmemo.db"
    store = mod.KmemoStore(db_path=db_path)

    written = {"meta": 0, "user": 0, "agent": 0, "route": 0, "skipped": 0}
    for r in rows:
        decided = (r.get("decided") or "").strip().lower()
        content = r.get("content", "")
        if decided in ("meta", "user", "agent") and content:
            store._insert_entry(decided, content,
                                provenance={"migrated_from": r.get("source")})
            written[decided] += 1
        elif decided == "route" and content:
            # caller should normally craft routes by hand; best-effort here
            store.add_route(topic=r.get("title", "")[:30], target=content[:60],
                            note="migrated — verify")
            written["route"] += 1
        else:
            written["skipped"] += 1
    store.close()
    return written


# --- CLI --------------------------------------------------------------------

def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="kmemo migration tool")
    sub = ap.add_subparsers(dest="cmd")

    pt = sub.add_parser("triage", help="Parse + suggest dispositions, emit table")
    pt.add_argument("--memory", default="", help="Path to MEMORY.md")
    pt.add_argument("--user", default="", help="Path to USER.md")
    pt.add_argument("--json", action="store_true", help="Emit json instead of markdown")
    pt.add_argument("--out", default="", help="Write to file instead of stdout")

    ps = sub.add_parser("seed", help="Seed confirmed triage json into kmemo store")
    ps.add_argument("--from", dest="src", required=True, help="Edited triage json")
    ps.add_argument("--db", default="", help="Override db path")

    args = ap.parse_args(argv)

    if args.cmd == "triage":
        rows = triage(args.memory, args.user)
        text = json.dumps(rows, ensure_ascii=False, indent=2) if args.json else emit_markdown(rows)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(text)
            print(f"  Wrote {len(rows)} candidate(s) -> {args.out}")
        else:
            print(text)
    elif args.cmd == "seed":
        result = seed(args.src, args.db or None)
        print(f"  Seeded: {result}")
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
