"""Unit tests for local-kit: security guards, CPU RAG, Agent Memory, Track A/B adapters, browser daemon."""

import pathlib
import tempfile
import unittest

from local_kit.config import CpuRagConfig, LocalKitConfig, TrackConfig, redact_text, validate_loopback_url
from local_kit.cpu_rag import CpuRagStore
from local_kit.llm import apply_single_frame_sliding_window, chat_local
from local_kit.memory import AgentMemoryStore
from local_kit.tools import manage_browser_daemon


class TestConfigAndSecurity(unittest.TestCase):
    def test_loopback_url_and_cpu_rag_zero_gpu_enforced(self) -> None:
        self.assertEqual(validate_loopback_url("http://127.0.0.1:11434"), "http://127.0.0.1:11434")
        with self.assertRaises(ValueError):
            validate_loopback_url("https://remote.example.com/v1")
        with self.assertRaises(ValueError):
            TrackConfig(name="bad", backend="ollama", base_url="http://10.0.0.5:11434", model="qwen4b-agent")
        with self.assertRaises(ValueError):
            CpuRagConfig(num_gpu=1)

    def test_redactor_strips_secrets_and_kr_pii(self) -> None:
        raw = "key=sk-proj-1234567890abcdefghijklmnop phone=010-1234-5678 email=dev@corp.kr"
        redacted, rules = redact_text(raw)
        self.assertNotIn("sk-proj-1234567890", redacted)
        self.assertNotIn("010-1234-5678", redacted)
        self.assertNotIn("dev@corp.kr", redacted)
        self.assertIn("OPENAI_KEY", rules)
        self.assertIn("KR_PHONE", rules)
        self.assertIn("EMAIL_ADDRESS", rules)


class TestCpuRag(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmpdir.name)
        self.cfg = LocalKitConfig.load()
        self.cfg.cpu_rag.db_path = self.root / "rag.sqlite"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_cpu_rag_enforces_num_gpu_zero_and_redacts_sensitive(self) -> None:
        (self.root / "notes.md").write_text(
            "Line 1: RTX 4060 has 8GB VRAM.\nLine 2: Hybrid RAG runs embeddings on 8845HS CPU.\n",
            encoding="utf-8",
        )
        (self.root / ".env.local").write_text(
            "OPENAI_API_KEY=sk-proj-1234567890abcdefghijklmnop\nDB_HOST=127.0.0.1\n",
            encoding="utf-8",
        )
        seen_payloads = []

        def fake_embed(url, payload, timeout):
            seen_payloads.append((url, payload))
            vecs = [[1.0, 0.0] if "8845HS" in t else [0.2, 0.8] for t in payload["input"]]
            return {"embeddings": vecs}

        store = CpuRagStore(self.cfg, embed_post_fn=fake_embed)
        res = store.index_path(str(self.root), include_sensitive=True)
        self.assertTrue(res["ok"])
        self.assertEqual(res["indexed_files"], 2)
        self.assertEqual(res["embedding_mode"], "cpu-hybrid(bm25+vector,num_gpu=0)")
        self.assertTrue(all(p["options"]["num_gpu"] == 0 for _, p in seen_payloads))

        q = store.query("8845HS CPU embeddings", top_k=3)
        self.assertTrue(q["ok"])
        self.assertGreaterEqual(q["hit_count"], 1)
        self.assertIn("notes.md:L1-L2", q["hits"][0]["citation"])

        q_env = store.query("DB_HOST", top_k=3)
        self.assertTrue(q_env["contains_sensitive"])
        self.assertNotIn("sk-proj-1234567890", q_env["hits"][0]["excerpt"])
        self.assertIn("[REDACTED:OPENAI_KEY]", q_env["hits"][0]["excerpt"])

    def test_cpu_rag_falls_back_to_bm25_when_embed_offline(self) -> None:
        (self.root / "alpha.py").write_text("def compute_delta_score(x):\n    return x * 2\n", encoding="utf-8")

        def failing_embed(url, payload, timeout):
            raise ConnectionError("offline")

        store = CpuRagStore(self.cfg, embed_post_fn=failing_embed)
        idx = store.index_path(str(self.root))
        self.assertEqual(idx["embedding_mode"], "cpu-bm25-only")
        q = store.query("compute_delta_score", top_k=2)
        self.assertEqual(q["retrieval_mode"], "cpu-bm25")
        self.assertEqual(q["hit_count"], 1)


class TestAgentMemoryAndBrowserDaemon(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmpdir.name)
        self.cfg = LocalKitConfig.load()
        self.cfg.cpu_rag.db_path = self.root / "rag.sqlite"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_memory_save_recall_redaction_and_export(self) -> None:
        seen = []

        def fake_embed(url, payload, timeout):
            seen.append(payload)
            return {"embeddings": [[0.9, 0.1]]}

        mstore = AgentMemoryStore(self.cfg, db_path=self.root / "memory.sqlite", embed_post_fn=fake_embed)
        saved = mstore.save(
            "site-login-playbook",
            "Click role:button:Close then login; never store sk-proj-1234567890abcdefghijklmnop",
            category="playbook",
            domain="example.com",
            tags=["browser", "aria"],
            source_agent="carbon",
        )
        self.assertTrue(saved["ok"])
        self.assertTrue(saved["embedded_on_cpu"])
        self.assertIn("OPENAI_KEY", saved["redacted_rules"])
        self.assertTrue(all(p["options"]["num_gpu"] == 0 for p in seen))

        recalled = mstore.recall("role button Close", category="playbook", domain="example.com")
        self.assertTrue(recalled["ok"])
        self.assertEqual(recalled["hit_count"], 1)
        self.assertNotIn("sk-proj-1234567890", recalled["hits"][0]["content"])
        self.assertIn("[REDACTED:OPENAI_KEY]", recalled["hits"][0]["content"])

        md_out = self.root / "MEMORY.md"
        exp = mstore.export_markdown(md_out)
        self.assertTrue(exp["ok"])
        md_text = md_out.read_text(encoding="utf-8")
        self.assertIn("site-login-playbook", md_text)
        self.assertNotIn("sk-proj-1234567890", md_text)

    def test_browser_daemon_port_guard_and_safe_stop_without_pid(self) -> None:
        with self.assertRaises(ValueError):
            manage_browser_daemon("status", port=80, config=self.cfg)
        st = manage_browser_daemon("status", port=19222, config=self.cfg)
        self.assertTrue(st["ok"])
        self.assertFalse(st["running"])
        stopped = manage_browser_daemon("stop", port=19222, config=self.cfg)
        self.assertTrue(stopped["ok"])
        self.assertFalse(stopped["stopped"])


class TestTrackABAndVisionWindow(unittest.TestCase):
    def test_sliding_window_retains_only_latest_image(self) -> None:
        msgs = [
            {"role": "user", "content": "Turn 1", "images": ["img1_b64"]},
            {"role": "assistant", "content": "Clicked #1"},
            {"role": "user", "content": "Turn 2", "images": ["img2_b64"]},
        ]
        pruned = apply_single_frame_sliding_window(msgs, max_images=1)
        self.assertNotIn("images", pruned[0])
        self.assertIn("Earlier screenshot omitted", pruned[0]["content"])
        self.assertEqual(pruned[2]["images"], ["img2_b64"])

    def test_track_a_ollama_and_track_b_bonsai_payloads_and_fail_closed(self) -> None:
        cfg = LocalKitConfig.load()
        captured = []

        def fake_post(url, payload, timeout):
            captured.append((url, payload))
            if url.endswith("/api/chat"):
                return {
                    "message": {"content": "Summary ok; secret=sk-proj-1234567890abcdefghijklmnop"},
                    "prompt_eval_count": 100,
                    "prompt_eval_duration": 100_000_000,
                    "eval_count": 20,
                    "eval_duration": 400_000_000,
                }
            return {
                "choices": [{"message": {"content": "Bonsai response ok"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30},
                "timings": {"prompt_per_second": 2400.0, "predicted_per_second": 75.0},
            }

        res_a = chat_local("Summarize", config=cfg, track_override="a", http_post_fn=fake_post)
        self.assertTrue(res_a["ok"])
        self.assertEqual(res_a["backend"], "ollama")
        self.assertEqual(res_a["metrics"]["decode_tok_s"], 50.0)
        self.assertFalse(res_a["think"])
        self.assertNotIn("sk-proj-1234567890", res_a["response"])
        self.assertEqual(captured[0][1]["options"]["num_ctx"], 32768)

        res_b = chat_local("Debug code", config=cfg, track_override="b", think=True, http_post_fn=fake_post)
        self.assertTrue(res_b["ok"])
        self.assertEqual(res_b["backend"], "llama_server")
        self.assertEqual(res_b["metrics"]["decode_tok_s"], 75.0)
        self.assertTrue(captured[1][1]["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(captured[1][1]["min_p"], 0.0)

        def offline_post(url, payload, timeout):
            raise ConnectionError("connection refused")

        res_fail = chat_local("Secret", config=cfg, track_override="a", http_post_fn=offline_post)
        self.assertFalse(res_fail["ok"])
        self.assertEqual(res_fail["error_code"], "ERR_LOCAL_PROVIDER_UNAVAILABLE")


if __name__ == "__main__":
    unittest.main()
