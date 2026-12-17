"""Unit tests for Wave A1: CPU web context store, Basalt trim, stateless vision, CLI parsers."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest

from local_kit import cli
from local_kit.config import LocalKitConfig
from local_kit.llm import (
    maybe_auto_trim_basalt,
    stateless_vision_extract,
    trim_basalt_working_set,
)
from local_kit.web_context import (
    SESSION_ID_RE,
    VALID_ZONES,
    WebContextStore,
    canonicalize_aria,
    semantic_aria_diff,
)


class TestWebContextIsolationAndSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmpdir.name)
        self.cfg = LocalKitConfig.load()
        self.cfg.cpu_rag.db_path = self.root / "rag_index.sqlite"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_cloud_and_local_use_physically_separate_sqlite_dbs(self) -> None:
        cloud = WebContextStore("cloud", self.cfg, db_dir=self.root)
        local = WebContextStore("local", self.cfg, db_dir=self.root)
        self.assertEqual(cloud.db_path.name, "web_ctx_cloud.db")
        self.assertEqual(local.db_path.name, "web_ctx_local.db")
        self.assertNotEqual(cloud.db_path, local.db_path)
        self.assertTrue(cloud.db_path.exists())
        self.assertTrue(local.db_path.exists())

        cloud.ingest("sess-shared", "https://example.com/a", '- button "OnlyCloud"\n', max_epoch_turns=50)
        self.assertEqual(cloud.stats()["snapshots"], 1)
        self.assertEqual(local.stats()["snapshots"], 0)
        self.assertEqual(local.query("sess-shared", "OnlyCloud")["hit_count"], 0)
        self.assertEqual(cloud.query("sess-shared", "OnlyCloud")["hit_count"], 1)

        # Default db_dir derives from config.cpu_rag.db_path.parent
        self.cfg.cpu_rag.db_path = self.root / "state" / "rag_index.sqlite"
        default_store = WebContextStore("local", self.cfg)
        self.assertEqual(default_store.db_path, self.root / "state" / "web_ctx_local.db")

    def test_zone_and_session_id_validation(self) -> None:
        self.assertEqual(VALID_ZONES, ("cloud", "local"))
        with self.assertRaises(ValueError):
            WebContextStore("remote", self.cfg, db_dir=self.root)
        store = WebContextStore("local", self.cfg, db_dir=self.root)
        for bad in ("", "has space", "bad/slash", "x" * 129, "semi;colon", "../escape"):
            self.assertFalse(bool(SESSION_ID_RE.match(bad)))
            with self.assertRaises(ValueError):
                store.ingest(bad, "https://example.com", '- button "X"')
            with self.assertRaises(ValueError):
                store.query(bad, "X")
            with self.assertRaises(ValueError):
                store.purge(bad)
        ok = store.ingest("valid_1:abc.-2", "https://example.com", '- button "X"')
        self.assertTrue(ok["ok"])

    def test_cloud_zone_redacts_url_aria_receipt_delta_query_checkpoint(self) -> None:
        secret = "sk-proj-1234567890abcdefghijklmnop"
        email = "person@example.com"
        phone = "010-9876-5432"
        cloud = WebContextStore("cloud", self.cfg, db_dir=self.root)
        res = cloud.ingest(
            "redact-sess",
            f"https://example.com/u?email={email}&key={secret}",
            f'- textbox "Email {email}": {secret}\n- button "Send {phone}"\n',
            action_receipt={"url": f"https://example.com/{secret}", "toast_text": f"Sent to {email}"},
        )
        self.assertTrue(res["ok"])
        self.assertNotIn(secret, json.dumps(res))
        self.assertNotIn(email, json.dumps(res))
        self.assertNotIn(phone, json.dumps(res))
        self.assertIn("[REDACTED:OPENAI_KEY]", json.dumps(res))

        q = cloud.query("redact-sess", "Email Send")
        self.assertTrue(q["ok"])
        self.assertNotIn(secret, json.dumps(q))
        self.assertNotIn(email, json.dumps(q))

        cp = cloud.checkpoint("redact-sess")
        self.assertTrue(cp["ok"])
        self.assertNotIn(secret, json.dumps(cp))
        self.assertNotIn(email, json.dumps(cp))

        # Local zone keeps raw data (separate physical DB)
        local = WebContextStore("local", self.cfg, db_dir=self.root)
        lres = local.ingest("raw-sess", f"https://example.com/{secret}", f'- textbox "Key": {secret}')
        self.assertIn(secret, lres["delta"])

    def test_canonicalize_and_semantic_diff(self) -> None:
        raw = (
            '<script>alert("12345678")</script>\n'
            "2026-12-17 10:20:30 - button \"Submit\" [ref=e12]\n"
            "  - textbox \"Email\" 550e8400-e29b-41d4-a716-446655440000: dev@example.com\n"
            "  - link \"Home\" deadbeef1234\n"
            "<svg><path d='M0'/></svg>\n"
        )
        pruned, nodes, interactive = canonicalize_aria(raw, max_bytes=2048)
        self.assertEqual(interactive, 3)
        self.assertEqual(nodes[0]["role"], "button")
        self.assertEqual(nodes[0]["name"], "Submit")
        self.assertNotIn("alert", pruned)
        self.assertNotIn("2026-12-17", pruned)
        self.assertNotIn("550e8400", pruned)
        self.assertNotIn("deadbeef1234", pruned)
        self.assertTrue(all({"role", "name", "container", "value", "line"} <= set(n) for n in nodes))

        small_pruned, _, _ = canonicalize_aria(raw, max_bytes=32)
        self.assertLessEqual(len(small_pruned.encode("utf-8")), 32)

        prev = [
            {"role": "button", "name": "Save", "container": "", "value": "", "line": "button Save"},
            {"role": "textbox", "name": "A", "container": "", "value": "old", "line": "textbox A"},
        ]
        nxt = [
            {"role": "button", "name": "Save", "container": "", "value": "", "line": "button Save"},
            {"role": "textbox", "name": "A", "container": "", "value": "new", "line": "textbox A new"},
            {"role": "link", "name": "Help", "container": "", "value": "", "line": "link Help"},
        ]
        diff = semantic_aria_diff(prev, nxt)
        self.assertIn("+ ADDED", diff)
        self.assertIn("~ CHANGED", diff)
        self.assertIn("Help", diff)
        # no removed in this pair
        prev2 = prev + [{"role": "link", "name": "Gone", "container": "", "value": "", "line": "link Gone"}]
        diff2 = semantic_aria_diff(prev2, nxt)
        self.assertIn("- REMOVED", diff2)
        self.assertIn("Gone", diff2)
        self.assertLessEqual(len(semantic_aria_diff(prev, nxt, max_bytes=20).encode("utf-8")), 20)

    def test_15_turn_url_changing_flow_preserves_epoch_until_12_then_checkpoints(self) -> None:
        store = WebContextStore("local", self.cfg, db_dir=self.root)
        resets = []
        last = None
        for turn in range(1, 16):
            aria = f'- button "Page {turn}"\n- textbox "Query": value-{turn}\n' + ("lorem ipsum " * 40)
            last = store.ingest(
                "flow-sess",
                f"https://example.com/page/{turn}",
                aria,
                action_receipt={"turn": turn, "url": f"https://example.com/page/{turn}"},
            )
            self.assertTrue(last["ok"])
            if last["epoch_reset"]:
                resets.append(turn)
            if turn <= 12:
                self.assertEqual(last["epoch"], 1)
                self.assertEqual(last["turn_count"], turn)
                self.assertFalse(last["epoch_reset"])
            elif turn > 13:
                self.assertFalse(last["epoch_reset"])
                self.assertEqual(last["epoch"], 2)
        self.assertEqual(resets, [13])
        self.assertEqual(last["epoch"], 2)
        self.assertEqual(last["turn_count"], 3)
        # capture the boundary result explicitly: rerun a fresh session through turn 13
        boundary = None
        for turn in range(1, 14):
            boundary = store.ingest(
                "boundary-sess",
                f"https://example.org/p/{turn}",
                f'- button "Next {turn}"\n- textbox "Field": val-{turn}',
            )
            if turn < 13:
                self.assertFalse(boundary["epoch_reset"])
        self.assertTrue(boundary["epoch_reset"])
        self.assertEqual(boundary["epoch"], 2)
        self.assertEqual(boundary["turn_count"], 1)
        self.assertIn("checkpoint", boundary)
        cp = boundary["checkpoint"]
        self.assertLessEqual(len(cp.encode("utf-8")), 1800)
        self.assertLessEqual((len(cp) + 3) // 4, 500)
        self.assertIn("CHECKPOINT", cp)

        # Deterministic standalone checkpoint does not reset epoch
        cp1 = store.checkpoint("boundary-sess")
        cp2 = store.checkpoint("boundary-sess")
        self.assertEqual(cp1["checkpoint"], cp2["checkpoint"])
        self.assertEqual(cp1["epoch"], 2)
        self.assertEqual(store.checkpoint("boundary-sess")["epoch"], 2)
        self.assertLessEqual(len(cp1["checkpoint"].encode("utf-8")), 1800)

    def test_token_boundary_with_small_max_tokens(self) -> None:
        store = WebContextStore("local", self.cfg, db_dir=self.root)
        big = "x" * 2000
        r1 = store.ingest("tok-sess", "https://example.com/1", f'- button "{big}"', max_epoch_tokens=400)
        self.assertFalse(r1["epoch_reset"])
        r2 = store.ingest("tok-sess", "https://example.com/2", f'- button "{big}2"', max_epoch_tokens=400)
        self.assertTrue(r2["epoch_reset"])
        self.assertIn("checkpoint", r2)

    def test_suggest_vision_flag(self) -> None:
        store = WebContextStore("local", self.cfg, db_dir=self.root)
        no_inter = store.ingest("vis", "https://example.com", "- heading \"Hello\"\n- text: plain content")
        self.assertTrue(no_inter["suggest_vision"])
        self.assertEqual(no_inter["interactive_count"], 0)
        with_inter = store.ingest("vis", "https://example.com", '- link "Home"\n- button "OK"')
        self.assertFalse(with_inter["suggest_vision"])
        self.assertEqual(with_inter["interactive_count"], 2)

    def test_500_row_table_offcontext_query_returns_at_most_5(self) -> None:
        store = WebContextStore("local", self.cfg, db_dir=self.root)
        for i in range(500):
            extra = " unique_needle_row" if i in (10, 200, 499) else ""
            store.ingest(
                "table-sess",
                f"https://example.com/rows/{i}",
                f'- cell "rowtoken{i}{extra}"\n',
                max_epoch_turns=1000,
                max_epoch_tokens=10_000_000,
            )
        self.assertEqual(store.stats()["snapshots"], 500)
        q = store.query("table-sess", "unique_needle_row", limit=5)
        self.assertTrue(q["ok"])
        self.assertLessEqual(q["hit_count"], 5)
        self.assertEqual(q["hit_count"], 3)
        q_one = store.query("table-sess", "rowtoken250", limit=5)
        self.assertGreaterEqual(q_one["hit_count"], 1)
        self.assertLessEqual(q_one["hit_count"], 5)
        self.assertIn("rowtoken250", json.dumps(q_one["hits"]))
        # LIKE fallback path (punctuation-only FTS query yields no tokens)
        q_like = store.query("table-sess", "rowtoken401", limit=2)
        self.assertLessEqual(q_like["hit_count"], 2)

        purged = store.purge("table-sess")
        self.assertTrue(purged["ok"])
        self.assertEqual(store.stats()["snapshots"], 0)
        self.assertEqual(store.query("table-sess", "unique_needle_row")["hit_count"], 0)


class TestBasaltTrimAndStatelessVision(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmpdir.name)
        self.cfg = LocalKitConfig.load()
        self.cfg.cpu_rag.db_path = self.root / "rag_index.sqlite"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_maybe_auto_trim_basalt_threshold_3072_mock(self) -> None:
        calls = []

        def fake_trim(cfg, reason="manual"):
            calls.append(reason)
            return {"ok": True, "supported": True, "reason": reason, "url": "http://127.0.0.1:18080/v1/trim"}

        res_high = maybe_auto_trim_basalt(
            self.cfg, threshold_mib=3072, free_ram_fn=lambda: 3072, trim_fn=fake_trim
        )
        self.assertIsNone(res_high)
        self.assertEqual(calls, [])

        res_low = maybe_auto_trim_basalt(
            self.cfg, threshold_mib=3072, free_ram_fn=lambda: 3071, trim_fn=fake_trim
        )
        self.assertIsNotNone(res_low)
        self.assertTrue(res_low["ok"])
        self.assertEqual(len(calls), 1)

        res_none = maybe_auto_trim_basalt(
            self.cfg, threshold_mib=3072, free_ram_fn=lambda: None, trim_fn=fake_trim
        )
        self.assertIsNone(res_none)

    def test_trim_basalt_404_fallback_and_409_busy(self) -> None:
        seen = []

        def post_404_primary(url, payload, timeout):
            seen.append((url, payload))
            if url.endswith("/v1/trim"):
                raise _FakeHttpError(404)
            return {"trimmed": True}

        res = trim_basalt_working_set(self.cfg, reason="unit", http_post_fn=post_404_primary)
        self.assertTrue(res["ok"])
        self.assertTrue(res["supported"])
        self.assertEqual([u for u, _ in seen], ["http://127.0.0.1:18080/v1/trim", "http://127.0.0.1:18080/trim"])
        self.assertTrue(all(p == {} for _, p in seen))
        self.assertEqual(res["url"], "http://127.0.0.1:18080/trim")
        for key in ("ok", "supported", "reason", "url", "free_ram_before_mib", "free_ram_after_mib", "basalt_response"):
            self.assertIn(key, res)

        def post_404_both(url, payload, timeout):
            raise _FakeHttpError(404)

        unsupported = trim_basalt_working_set(self.cfg, http_post_fn=post_404_both)
        self.assertTrue(unsupported["ok"])
        self.assertFalse(unsupported["supported"])

        def post_409(url, payload, timeout):
            raise _FakeHttpError(409)

        busy = trim_basalt_working_set(self.cfg, http_post_fn=post_409)
        self.assertTrue(busy["ok"])
        self.assertTrue(busy["supported"])
        self.assertTrue(busy.get("busy"))

    def test_stateless_vision_extract_think_false_concise_json_stateless(self) -> None:
        img = self.root / "shot.jpg"
        img.write_bytes(b"\xff\xd8\xff\xd9fakeimage")
        captured = []

        def fake_post(url, payload, timeout):
            captured.append((url, payload))
            return {
                "choices": [{"message": {"content": '```json\n{"summary": "Login button visible"}\n```'}}],
                "usage": {"prompt_tokens": 55, "completion_tokens": 8},
                "timings": {"prompt_per_second": 1000.0, "predicted_per_second": 80.0},
            }

        before_files = sorted(p.name for p in self.root.iterdir())
        res = stateless_vision_extract(
            str(img), "Describe the page briefly", config=self.cfg, http_post_fn=fake_post
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["stateless"])
        self.assertTrue(res["json_valid"])
        self.assertLessEqual(len(res["response"]), 800)
        parsed = json.loads(res["response"])
        self.assertEqual(parsed["summary"], "Login button visible")
        self.assertFalse(captured[0][1]["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(captured[0][1]["response_format"], {"type": "json_object"})
        user_content = captured[0][1]["messages"][-1]["content"]
        self.assertTrue(any(part.get("type") == "image_url" for part in user_content))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), before_files)

        def fake_post_long(url, payload, timeout):
            big = json.dumps({"summary": "ok", "details": "A" * 2000})
            return {"choices": [{"message": {"content": big}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

        long_res = stateless_vision_extract(
            str(img), "Describe", config=self.cfg, http_post_fn=fake_post_long
        )
        self.assertTrue(long_res["ok"])
        self.assertLessEqual(len(long_res["response"]), 800)
        self.assertTrue(long_res["json_valid"])
        json.loads(long_res["response"])


class _FakeHttpError(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"HTTP Error {code}")
        self.code = code


class TestCliParsersWaveA1(unittest.TestCase):
    def test_web_ctx_and_trim_parser(self) -> None:
        parser = cli.build_parser()
        a_stats = parser.parse_args(["web-ctx", "stats"])
        self.assertEqual(a_stats.command, "web-ctx")
        self.assertEqual(a_stats.web_ctx_cmd, "stats")
        self.assertEqual(a_stats.zone, "cloud")

        a_ing = parser.parse_args(
            [
                "web-ctx",
                "--zone",
                "local",
                "ingest",
                "sess-1",
                "--url",
                "https://example.com",
                "--aria",
                '- button "OK"',
                "--receipt-json",
                '{"clicked": 1}',
            ]
        )
        self.assertEqual(a_ing.zone, "local")
        self.assertEqual(a_ing.session_id, "sess-1")
        self.assertEqual(a_ing.url, "https://example.com")
        self.assertEqual(a_ing.max_epoch_turns, 12)
        self.assertEqual(a_ing.max_epoch_tokens, 24000)

        a_ing2 = parser.parse_args(
            ["web-ctx", "ingest", "sess-2", "--url", "https://example.com", "--zone", "local"]
        )
        self.assertEqual(a_ing2.zone, "local")

        a_q = parser.parse_args(["web-ctx", "query", "sess-1", "hello", "--limit", "3"])
        self.assertEqual(a_q.web_ctx_cmd, "query")
        self.assertEqual(a_q.limit, 3)

        a_cp = parser.parse_args(["web-ctx", "checkpoint", "sess-1"])
        self.assertEqual(a_cp.web_ctx_cmd, "checkpoint")

        a_p = parser.parse_args(["web-ctx", "purge", "sess-1"])
        self.assertEqual(a_p.web_ctx_cmd, "purge")

        a_trim = parser.parse_args(["trim", "--reason", "auto_low_ram"])
        self.assertEqual(a_trim.command, "trim")
        self.assertEqual(a_trim.reason, "auto_low_ram")

        a_trim_def = parser.parse_args(["trim"])
        self.assertEqual(a_trim_def.reason, "manual")


if __name__ == "__main__":
    unittest.main()
