"""kmemo — a four-layer, proposal-gated memory harness for Hermes Agent.

Four-layer memory model (设计理念 v0.1):
  agent  — Agent's own prompt / soul   (v0.1: placeholder, no real content)
  user   — User Context
  meta   — 元规则 Context (cross-project principles; ≥3-task admission)
  route  — topic -> skills/pipeline routing table (lives in `routes`)

Core invariants (整体规划 v0.1):
  - Proposal queue is the ONLY write path. No tool writes entries directly;
    everything becomes a pending proposal until the user approves (kmemo review).
  - Zero source-code changes: install under $HERMES_HOME/plugins/kmemo/,
    set memory.provider=kmemo and disable the two built-in memory switches so
    kmemo owns the system-prompt memory block. git pull never touches it.

Config ($HERMES_HOME/config.yaml):
  memory:
    provider: kmemo
    enabled: false
    user_profile_enabled: false
  plugins:
    kmemo:
      db_path: $HERMES_HOME/kmemo.db
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List

from agent.memory_provider import MemoryProvider

logger = logging.getLogger(__name__)


def _tool_error(msg: str) -> str:
    """Local tool-error shim (avoid hard dependency on tools.registry)."""
    return json.dumps({"error": msg}, ensure_ascii=False)


# ---------------------------------------------------------------------------
# Tool schemas — the ONLY write path is kmemo_propose (always enqueues)
# ---------------------------------------------------------------------------

KMEMO_PROPOSE_SCHEMA = {
    "name": "kmemo_propose",
    "description": (
        "Propose a memory write. NEVER writes directly — every proposal goes to "
        "a pending review queue until you approve it via `hermes kmemo review`.\n"
        "Use when you've learned something durable that belongs in long-term memory:\n"
        "  • meta  — cross-project principle/meta-rule (must apply to ≥3 unrelated tasks)\n"
        "  • user  — a fact about who the user is (preferences, role, habits)\n"
        "  • agent — the agent's own identity/soul (v0.1: reserved, usually skip)\n"
        "Single-task or single-topic experience does NOT belong here — that goes to a Skill.\n"
        "actions: add (new) / update (supersede an existing entry by id) / remove (archive by id)."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["add", "update", "remove"]},
            "target_layer": {"type": "string", "enum": ["meta", "user", "agent"]},
            "content": {"type": "string", "description": "Proposed content (for add/update)."},
            "target_id": {"type": "integer", "description": "Existing entry id (for update/remove)."},
            "rationale": {"type": "string", "description": "Why this should be remembered/changed."},
        },
        "required": ["action", "target_layer"],
    },
}

KMEMO_QUERY_SCHEMA = {
    "name": "kmemo_query",
    "description": (
        "Read kmemo memory (read-only). Use to recall stored principles, user facts, "
        "or routing entries before answering questions about the user or their projects.\n"
        "  • search — substring recall across active entries\n"
        "  • list   — list entries in a layer\n"
        "  • routes — list topic->skill routing table"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["search", "list", "routes"]},
            "query": {"type": "string", "description": "Search query (for 'search')."},
            "layer": {"type": "string", "enum": ["meta", "user", "agent"]},
            "topic": {"type": "string", "description": "Topic filter (for 'routes')."},
            "limit": {"type": "integer", "description": "Max results (default 10)."},
        },
        "required": ["action"],
    },
}


# ---------------------------------------------------------------------------
# Config loader
# ---------------------------------------------------------------------------

def _load_plugin_config() -> dict:
    try:
        from hermes_constants import get_hermes_home
        import yaml
        config_path = get_hermes_home() / "config.yaml"
        if not config_path.exists():
            return {}
        with open(config_path, encoding="utf-8-sig") as f:
            all_config = yaml.safe_load(f) or {}
        plugins = all_config.get("plugins", {}) or {}
        return plugins.get("kmemo", {}) or {}
    except Exception:
        return {}


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------

class KmemoProvider(MemoryProvider):
    """Local SQLite four-layer memory with proposal-queue-only writes."""

    def __init__(self, config: dict | None = None):
        self._config = config or _load_plugin_config()
        self._store = None
        self._session_id = ""
        self._agent_context = "primary"

    @property
    def name(self) -> str:
        return "kmemo"

    def is_available(self) -> bool:
        return True  # SQLite always available

    # -- lifecycle -----------------------------------------------------------

    def initialize(self, session_id: str, **kwargs) -> None:
        from hermes_constants import get_hermes_home
        from .store import KmemoStore

        hermes_home = str(kwargs.get("hermes_home") or get_hermes_home())
        db_path = self._config.get("db_path", hermes_home + "/kmemo.db")
        if isinstance(db_path, str):
            db_path = db_path.replace("$HERMES_HOME", hermes_home)
            db_path = db_path.replace("${HERMES_HOME}", hermes_home)
        self._store = KmemoStore(db_path=db_path)
        self._session_id = session_id
        self._agent_context = kwargs.get("agent_context", "primary")

    def shutdown(self) -> None:
        if self._store:
            self._store.close()
        self._store = None

    # -- injection -----------------------------------------------------------

    def system_prompt_block(self) -> str:
        """Resident base layers (meta + user) + routing table. Every turn."""
        if not self._store:
            return ""
        try:
            counts = self._store.counts()
            meta = self._store.list_entries(layer="meta")
            user = self._store.list_entries(layer="user")
            routes = self._store.list_routes()
        except Exception as e:
            logger.debug("kmemo system_prompt_block failed: %s", e)
            return ""

        if not (meta or user or routes):
            return (
                "# kmemo (memory harness)\n"
                "Active. Empty store. Use kmemo_propose to suggest durable memory "
                "(meta=cross-project principle / user=facts about the user). All writes "
                "go to a review queue until you approve via `hermes kmemo review`."
            )

        parts: List[str] = [
            f"# kmemo (memory harness) — {counts['pending']} proposal(s) pending review",
        ]
        if meta:
            parts.append("\n## 元规则 (meta — cross-project principles)")
            for e in meta:
                parts.append(f"- {e['content']}")
        if user:
            parts.append("\n## User Context")
            for e in user:
                parts.append(f"- {e['content']}")
        if routes:
            parts.append("\n## 路由表 (topic -> skills; load the skill for usage)")
            for r in routes:
                trg = f" [{r['trigger']}]" if r.get("trigger") else ""
                parts.append(f"- {r['topic']}{trg} -> {r['target']}")
        parts.append(
            "\nWrites only via kmemo_propose (-> review queue). "
            "Single-task experience -> Skill, not memory."
        )
        return "\n".join(parts)

    def prefetch(self, query: str, *, session_id: str = "") -> str:
        """On-demand recall: pull topic-scoped entries matching the turn."""
        if not self._store or not query:
            return ""
        try:
            results = self._store.search_entries(query, limit=5)
            # only surface scoped (non-global) hits here; global meta/user already resident
            scoped = [r for r in results if r.get("scope") and r["scope"] != "global"]
            if not scoped:
                return ""
            lines = ["## kmemo recall (topic-relevant)"]
            for r in scoped:
                lines.append(f"- [{r['scope']}] {r['content']}")
            return "\n".join(lines)
        except Exception as e:
            logger.debug("kmemo prefetch failed: %s", e)
            return ""

    def sync_turn(self, user_content: str, assistant_content: str, *,
                  session_id: str = "", messages=None) -> None:
        # v0.1: no auto-extraction. All writes go through explicit kmemo_propose.
        # (避免噪音; 自动抽取提案是 v0.2)
        return

    # -- tools ---------------------------------------------------------------

    def get_tool_schemas(self) -> List[Dict[str, Any]]:
        return [KMEMO_PROPOSE_SCHEMA, KMEMO_QUERY_SCHEMA]

    def handle_tool_call(self, tool_name: str, args: Dict[str, Any], **kwargs) -> str:
        if not self._store:
            return _tool_error("kmemo store not initialized")
        if tool_name == "kmemo_propose":
            return self._handle_propose(args)
        if tool_name == "kmemo_query":
            return self._handle_query(args)
        return _tool_error(f"unknown tool: {tool_name}")

    def _handle_propose(self, args: dict) -> str:
        try:
            action = args["action"]
            layer = args["target_layer"]
            content = args.get("content", "")
            target_id = args.get("target_id")
            rationale = args.get("rationale", "")

            if action in ("add", "update") and not content:
                return _tool_error(f"action '{action}' requires content")
            if action in ("update", "remove") and not target_id:
                return _tool_error(f"action '{action}' requires target_id")

            diff = self._render_diff(action, layer, content, target_id)
            pid = self._store.enqueue_proposal(
                action=action, target_layer=layer, proposed_content=content,
                target_id=target_id, diff=diff, rationale=rationale,
                source="online", source_session=self._session_id,
            )
            return json.dumps({
                "status": "queued",
                "proposal_id": pid,
                "note": "Pending review. Run `hermes kmemo review` to approve/reject.",
            }, ensure_ascii=False)
        except KeyError as e:
            return _tool_error(f"missing argument: {e}")
        except Exception as e:
            return _tool_error(str(e))

    def _render_diff(self, action: str, layer: str, content: str, target_id) -> str:
        if action == "add":
            return f"[{layer}] + {content}"
        if action == "remove":
            old = self._store.list_entries(status="active")
            cur = next((e["content"] for e in old if e["id"] == target_id), "?")
            return f"[{layer}] - {cur}"
        if action == "update":
            old = self._store.list_entries(status="active")
            cur = next((e["content"] for e in old if e["id"] == target_id), "?")
            return f"[{layer}] ~ {cur}\n          -> {content}"
        return ""

    def _handle_query(self, args: dict) -> str:
        try:
            action = args["action"]
            limit = int(args.get("limit", 10))
            if action == "search":
                rows = self._store.search_entries(args.get("query", ""), limit=limit)
                return json.dumps({"results": rows, "count": len(rows)}, ensure_ascii=False)
            if action == "list":
                rows = self._store.list_entries(layer=args.get("layer"), limit=limit)
                return json.dumps({"results": rows, "count": len(rows)}, ensure_ascii=False)
            if action == "routes":
                rows = self._store.list_routes(topic=args.get("topic"))
                return json.dumps({"routes": rows, "count": len(rows)}, ensure_ascii=False)
            return _tool_error(f"unknown action: {action}")
        except Exception as e:
            return _tool_error(str(e))

    # -- config (for `hermes memory setup`) ----------------------------------

    def get_config_schema(self) -> List[Dict[str, Any]]:
        from hermes_constants import display_hermes_home
        return [
            {"key": "db_path", "description": "SQLite database path",
             "default": f"{display_hermes_home()}/kmemo.db"},
        ]

    def save_config(self, values: Dict[str, Any], hermes_home: str) -> None:
        from pathlib import Path
        import yaml
        config_path = Path(hermes_home) / "config.yaml"
        try:
            existing = {}
            if config_path.exists():
                with open(config_path, encoding="utf-8-sig") as f:
                    existing = yaml.safe_load(f) or {}
            existing.setdefault("plugins", {})
            existing["plugins"]["kmemo"] = values
            with open(config_path, "w", encoding="utf-8") as f:
                yaml.dump(existing, f, default_flow_style=False, allow_unicode=True)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Plugin entry point
# ---------------------------------------------------------------------------

def register(ctx) -> None:
    """Register kmemo with the plugin system."""
    ctx.register_memory_provider(KmemoProvider(config=_load_plugin_config()))
