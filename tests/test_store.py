"""End-to-end tests for the kmemo store + proposal-gated write path.

These exercise the real invariants, not mocks:
  - the proposal queue is the ONLY write path into entries
  - approve(add) inserts; approve(update) supersedes + archives; approve(remove) archives
  - rejected proposals never touch entries
  - counts() reflects only active entries
  - LIKE recall is CJK-safe

Run:  python -m unittest discover -s tests -v
The store module is loaded by path so the test works without installing the
plugin or importing the Hermes agent package.
"""

import importlib.util
import os
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_STORE = os.path.join(_HERE, "..", "kmemo", "store.py")


def _load_store():
    spec = importlib.util.spec_from_file_location("_kmemo_store_test", _STORE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class KmemoStoreTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load_store()
        self.tmp = tempfile.mkdtemp(prefix="kmemo_test_")
        self.db = os.path.join(self.tmp, "kmemo.db")
        self.store = self.mod.KmemoStore(db_path=self.db)

    def tearDown(self):
        self.store.close()

    # -- the write path -----------------------------------------------------

    def test_proposal_is_only_write_path(self):
        """Enqueuing a proposal must NOT create an entry until approved."""
        pid = self.store.enqueue_proposal(
            action="add", target_layer="meta",
            proposed_content="always prefer the simplest correct solution",
            rationale="cross-project principle",
        )
        # nothing in entries yet
        self.assertEqual(self.store.list_entries(layer="meta"), [])
        self.assertEqual(self.store.counts()["pending"], 1)

        # approve -> now it lands
        res = self.store.approve_proposal(pid)
        entries = self.store.list_entries(layer="meta")
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["id"], res["entry_id"])
        self.assertEqual(self.store.counts()["pending"], 0)
        self.assertEqual(self.store.counts()["meta"], 1)

    def test_reject_never_writes(self):
        pid = self.store.enqueue_proposal(
            action="add", target_layer="user", proposed_content="user likes terse replies")
        self.store.reject_proposal(pid)
        self.assertEqual(self.store.list_entries(layer="user"), [])
        self.assertEqual(self.store.counts()["pending"], 0)

    def test_update_supersedes_and_archives(self):
        pid = self.store.enqueue_proposal(
            action="add", target_layer="user", proposed_content="v1")
        old_id = self.store.approve_proposal(pid)["entry_id"]

        pid2 = self.store.enqueue_proposal(
            action="update", target_layer="user", proposed_content="v2", target_id=old_id)
        res = self.store.approve_proposal(pid2)

        active = self.store.list_entries(layer="user")
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["content"], "v2")
        self.assertEqual(res["superseded"], old_id)
        # old row is archived, not deleted — history is kept
        archived = self.store.list_entries(layer="user", status="archived")
        self.assertEqual([e["id"] for e in archived], [old_id])
        new = active[0]
        self.assertEqual(new["supersedes"], old_id)

    def test_remove_archives(self):
        pid = self.store.enqueue_proposal(
            action="add", target_layer="meta", proposed_content="to be removed")
        eid = self.store.approve_proposal(pid)["entry_id"]
        pid2 = self.store.enqueue_proposal(
            action="remove", target_layer="meta", target_id=eid)
        self.store.approve_proposal(pid2)
        self.assertEqual(self.store.list_entries(layer="meta"), [])
        self.assertEqual(self.store.counts()["meta"], 0)

    # -- guard rails --------------------------------------------------------

    def test_double_approve_rejected(self):
        pid = self.store.enqueue_proposal(
            action="add", target_layer="meta", proposed_content="x")
        self.store.approve_proposal(pid)
        with self.assertRaises(ValueError):
            self.store.approve_proposal(pid)

    def test_invalid_layer_rejected(self):
        with self.assertRaises(ValueError):
            self.store._insert_entry("not_a_layer", "x")

    def test_invalid_action_rejected(self):
        with self.assertRaises(ValueError):
            self.store.enqueue_proposal(action="frobnicate", target_layer="meta")

    # -- routes -------------------------------------------------------------

    def test_routes_roundtrip(self):
        self.store.add_route(topic="deploy", target="server-deploy-skill",
                             trigger="部署", note="tar + pm2")
        routes = self.store.list_routes()
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["topic"], "deploy")
        self.assertEqual(routes[0]["target"], "server-deploy-skill")

    # -- recall -------------------------------------------------------------

    def test_like_recall_is_cjk_safe(self):
        for c in ("用户偏好简洁回复", "always verify before claiming done"):
            pid = self.store.enqueue_proposal(
                action="add", target_layer="user", proposed_content=c)
            self.store.approve_proposal(pid)
        hits = self.store.search_entries("简洁")
        self.assertEqual(len(hits), 1)
        self.assertIn("简洁", hits[0]["content"])
        hits2 = self.store.search_entries("verify")
        self.assertEqual(len(hits2), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
