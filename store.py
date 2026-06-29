"""kmemo storage layer — local SQLite for the four-layer memory model.

Schema (see 具体设计-v0.1.md §2):
  entries       — content layers: agent / user / meta  (route lives in `routes`)
  routes        — topic -> skills/pipeline routing table (the 4th layer)
  review_queue  — proposal queue: the ONLY write path into entries
  entries_fts   — FTS5 virtual table over entries.content for prefetch recall

Design invariants:
  - First-class `layer` is both content partition and permission unit.
  - replace never hard-deletes: new row + supersedes pointer + old row archived.
  - Nothing writes to `entries` except approved proposals (or migration seeding).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

VALID_LAYERS = ("agent", "user", "meta")          # content layers in `entries`
VALID_ACTIONS = ("add", "update", "remove")
VALID_PROPOSAL_STATUS = ("pending", "approved", "rejected")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())


class KmemoStore:
    """SQLite-backed store for kmemo's four layers + routes + proposal queue."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.Error:
            pass  # WAL unavailable (e.g. network fs) — fall back to default
        self._init_schema()

    # -- schema --------------------------------------------------------------

    def _init_schema(self) -> None:
        c = self._conn
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS entries (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                layer       TEXT NOT NULL,
                key         TEXT DEFAULT '',
                content     TEXT NOT NULL,
                tags        TEXT DEFAULT '[]',
                scope       TEXT DEFAULT 'global',
                trust       INTEGER DEFAULT 5,
                status      TEXT DEFAULT 'active',
                supersedes  INTEGER,
                provenance  TEXT DEFAULT '{}',
                created_at  TEXT NOT NULL,
                updated_at  TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS routes (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                topic       TEXT NOT NULL,
                trigger     TEXT DEFAULT '',
                target      TEXT NOT NULL,
                note        TEXT DEFAULT '',
                created_at  TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS review_queue (
                id               INTEGER PRIMARY KEY AUTOINCREMENT,
                action           TEXT NOT NULL,
                target_layer     TEXT NOT NULL,
                target_id        INTEGER,
                proposed_content TEXT DEFAULT '',
                diff             TEXT DEFAULT '',
                rationale        TEXT DEFAULT '',
                source           TEXT DEFAULT 'online',
                source_session   TEXT DEFAULT '',
                status           TEXT DEFAULT 'pending',
                created_at       TEXT NOT NULL,
                decided_at       TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_entries_layer  ON entries(layer, status);
            CREATE INDEX IF NOT EXISTS idx_entries_scope  ON entries(scope, status);
            CREATE INDEX IF NOT EXISTS idx_queue_status   ON review_queue(status);
            CREATE INDEX IF NOT EXISTS idx_routes_topic   ON routes(topic);
            """
        )
        c.commit()

        # NOTE: FTS5's default unicode61 tokenizer does not segment CJK text
        # (no whitespace -> whole content becomes one token -> substring MATCH
        # fails for Chinese). kmemo's entry volume is tiny (理念三: 量级不值得检索),
        # so recall uses deterministic LIKE substring matching (Grep-style) which
        # is correct for both Chinese and Latin. No FTS5.

    # -- entries (read + privileged write) -----------------------------------

    def list_entries(
        self,
        layer: Optional[str] = None,
        scope: Optional[str] = None,
        status: str = "active",
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        q = "SELECT * FROM entries WHERE 1=1"
        params: List[Any] = []
        if status:
            q += " AND status = ?"
            params.append(status)
        if layer:
            q += " AND layer = ?"
            params.append(layer)
        if scope:
            q += " AND scope = ?"
            params.append(scope)
        q += " ORDER BY trust DESC, id ASC LIMIT ?"
        params.append(limit)
        return [dict(r) for r in self._conn.execute(q, params).fetchall()]

    def search_entries(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Deterministic LIKE substring recall (Grep-style; CJK-safe)."""
        if not query:
            return []
        rows = self._conn.execute(
            "SELECT * FROM entries WHERE status='active' AND content LIKE ? "
            "ORDER BY trust DESC LIMIT ?",
            (f"%{query}%", limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def _insert_entry(
        self,
        layer: str,
        content: str,
        key: str = "",
        tags: Optional[List[str]] = None,
        scope: str = "global",
        supersedes: Optional[int] = None,
        provenance: Optional[Dict[str, Any]] = None,
    ) -> int:
        if layer not in VALID_LAYERS:
            raise ValueError(f"invalid layer: {layer}")
        now = _now()
        cur = self._conn.execute(
            "INSERT INTO entries (layer, key, content, tags, scope, supersedes, "
            "provenance, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                layer,
                key,
                content,
                json.dumps(tags or [], ensure_ascii=False),
                scope,
                supersedes,
                json.dumps(provenance or {}, ensure_ascii=False),
                now,
                now,
            ),
        )
        self._conn.commit()
        return cur.lastrowid

    def _archive_entry(self, entry_id: int) -> None:
        self._conn.execute(
            "UPDATE entries SET status='archived', updated_at=? WHERE id=?",
            (_now(), entry_id),
        )
        self._conn.commit()

    # -- routes --------------------------------------------------------------

    def list_routes(self, topic: Optional[str] = None) -> List[Dict[str, Any]]:
        if topic:
            rows = self._conn.execute(
                "SELECT * FROM routes WHERE topic=? ORDER BY id", (topic,)
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM routes ORDER BY topic, id").fetchall()
        return [dict(r) for r in rows]

    def add_route(self, topic: str, target: str, trigger: str = "", note: str = "") -> int:
        cur = self._conn.execute(
            "INSERT INTO routes (topic, trigger, target, note, created_at) VALUES (?,?,?,?,?)",
            (topic, trigger, target, note, _now()),
        )
        self._conn.commit()
        return cur.lastrowid

    # -- review_queue (the only write path into entries) ---------------------

    def enqueue_proposal(
        self,
        action: str,
        target_layer: str,
        proposed_content: str = "",
        target_id: Optional[int] = None,
        diff: str = "",
        rationale: str = "",
        source: str = "online",
        source_session: str = "",
    ) -> int:
        if action not in VALID_ACTIONS:
            raise ValueError(f"invalid action: {action}")
        cur = self._conn.execute(
            "INSERT INTO review_queue (action, target_layer, target_id, "
            "proposed_content, diff, rationale, source, source_session, "
            "status, created_at) VALUES (?,?,?,?,?,?,?,?,'pending',?)",
            (action, target_layer, target_id, proposed_content, diff,
             rationale, source, source_session, _now()),
        )
        self._conn.commit()
        return cur.lastrowid

    def list_proposals(self, status: str = "pending") -> List[Dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM review_queue WHERE status=? ORDER BY id", (status,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_proposal(self, proposal_id: int) -> Optional[Dict[str, Any]]:
        row = self._conn.execute(
            "SELECT * FROM review_queue WHERE id=?", (proposal_id,)
        ).fetchone()
        return dict(row) if row else None

    def approve_proposal(self, proposal_id: int) -> Dict[str, Any]:
        """Apply an approved proposal to entries, with full provenance/history.

        add    -> insert new entry
        update -> insert new entry with supersedes=old; archive old
        remove -> archive target entry
        Returns a result dict; raises on invalid state.
        """
        p = self.get_proposal(proposal_id)
        if not p:
            raise ValueError(f"proposal {proposal_id} not found")
        if p["status"] != "pending":
            raise ValueError(f"proposal {proposal_id} already {p['status']}")

        prov = {"from_proposal": proposal_id, "source": p["source"],
                "source_session": p["source_session"]}
        result: Dict[str, Any] = {"proposal_id": proposal_id, "action": p["action"]}

        if p["action"] == "add":
            new_id = self._insert_entry(
                p["target_layer"], p["proposed_content"], provenance=prov
            )
            result["entry_id"] = new_id
        elif p["action"] == "update":
            old_id = p["target_id"]
            new_id = self._insert_entry(
                p["target_layer"], p["proposed_content"],
                supersedes=old_id, provenance=prov,
            )
            if old_id:
                self._archive_entry(old_id)
            result["entry_id"] = new_id
            result["superseded"] = old_id
        elif p["action"] == "remove":
            if p["target_id"]:
                self._archive_entry(p["target_id"])
            result["archived"] = p["target_id"]

        self._conn.execute(
            "UPDATE review_queue SET status='approved', decided_at=? WHERE id=?",
            (_now(), proposal_id),
        )
        self._conn.commit()
        return result

    def reject_proposal(self, proposal_id: int) -> Dict[str, Any]:
        p = self.get_proposal(proposal_id)
        if not p:
            raise ValueError(f"proposal {proposal_id} not found")
        if p["status"] != "pending":
            raise ValueError(f"proposal {proposal_id} already {p['status']}")
        self._conn.execute(
            "UPDATE review_queue SET status='rejected', decided_at=? WHERE id=?",
            (_now(), proposal_id),
        )
        self._conn.commit()
        return {"proposal_id": proposal_id, "status": "rejected"}

    # -- counts (for system_prompt_block status line) ------------------------

    def counts(self) -> Dict[str, int]:
        def _n(sql: str, *params) -> int:
            try:
                return int(self._conn.execute(sql, params).fetchone()[0])
            except sqlite3.Error:
                return 0
        return {
            "meta": _n("SELECT COUNT(*) FROM entries WHERE layer='meta' AND status='active'"),
            "user": _n("SELECT COUNT(*) FROM entries WHERE layer='user' AND status='active'"),
            "agent": _n("SELECT COUNT(*) FROM entries WHERE layer='agent' AND status='active'"),
            "routes": _n("SELECT COUNT(*) FROM routes"),
            "pending": _n("SELECT COUNT(*) FROM review_queue WHERE status='pending'"),
        }

    def close(self) -> None:
        try:
            self._conn.close()
        except sqlite3.Error:
            pass
