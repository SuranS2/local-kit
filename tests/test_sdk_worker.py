"""Unit tests for Stage 3 (Track D): google-antigravity SDK local Basalt worker."""

from __future__ import annotations

import json
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from local_kit import cli, sdk_worker
from local_kit.config import LocalKitConfig


class TestBuildLocalSdkConfig(unittest.TestCase):
    def test_non_loopback_track_url_raises_value_error_fail_closed(self) -> None:
        cfg = SimpleNamespace(
            current_track=lambda override=None: SimpleNamespace(
                name="remote-track",
                model="some-model",
                base_url="https://remote.example.com/v1",
            )
        )
        with self.assertRaises(ValueError):
            sdk_worker.build_local_sdk_config(cfg, workspace=pathlib.Path.cwd())

    def test_policies_workspace_and_basalt_track(self) -> None:
        if not sdk_worker.SDK_AVAILABLE:
            self.skipTest(f"SDK unavailable: {sdk_worker.SDK_IMPORT_ERROR}")
        cfg = LocalKitConfig.load()
        workspace = pathlib.Path.cwd()
        sdk_cfg = sdk_worker.build_local_sdk_config(
            cfg,
            workspace=workspace,
            track_override=None,
        )
        tr = cfg.current_track("basalt-2.65")
        self.assertEqual(sdk_cfg.model, tr.model)
        self.assertEqual(sdk_cfg.base_url, tr.base_url)
        self.assertEqual(sdk_cfg.workspaces, [str(workspace.resolve())])
        policies = list(sdk_cfg.policies)
        self.assertTrue(
            any(
                getattr(p, "tool", None) == "run_command"
                and str(getattr(getattr(p, "decision", None), "value", p.decision)).upper() == "DENY"
                for p in policies
            )
        )
        self.assertTrue(
            any(
                getattr(p, "tool", None) == "view_file"
                and str(getattr(getattr(p, "decision", None), "value", p.decision)).upper() == "APPROVE"
                for p in policies
            )
        )


class TestRedactObj(unittest.TestCase):
    def test_redacts_nested_structures_and_reports_types(self) -> None:
        raw = {
            "outer": [
                {"key": "sk-proj-1234567890abcdefghijklmnop"},
                "rrn=900101-1234567",
                ("phone=010-9876-5432", {"email": "person@example.com"}),
            ]
        }
        safe, types = sdk_worker.redact_obj(raw)
        dumped = json.dumps(safe, ensure_ascii=False)
        for secret in (
            "sk-proj-1234567890abcdefghijklmnop",
            "900101-1234567",
            "010-9876-5432",
            "person@example.com",
        ):
            self.assertNotIn(secret, dumped)
        self.assertIn("OPENAI_KEY", types)
        self.assertIn("KR_RRN", types)
        self.assertIn("KR_PHONE", types)
        self.assertIn("EMAIL_ADDRESS", types)
        self.assertEqual(types, sorted(set(types)))


class TestSdkExtractFallback(unittest.TestCase):
    def test_fallback_json_parsing_when_structured_output_is_none(self) -> None:
        if not sdk_worker.SDK_AVAILABLE:
            self.skipTest(f"SDK unavailable: {sdk_worker.SDK_IMPORT_ERROR}")
        fenced = (
            "```json\n"
            + json.dumps(
                {
                    "title": "Test Doc",
                    "key_points": ["Point A"],
                    "action_items": ["Do B"],
                    "sensitive_flags": [],
                },
                ensure_ascii=False,
            )
            + "\n```"
        )

        class FakeResponse:
            def __init__(self, text: str) -> None:
                self._text = text

            async def __aiter__(self):
                for tok in (self._text[:12], self._text[12:]):
                    yield tok

            async def structured_output(self):
                return None

        class FakeAgent:
            def __init__(self, config) -> None:
                self.config = config

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def chat(self, prompt: str):
                self.prompt = prompt
                return FakeResponse(fenced)

        cfg = LocalKitConfig.load()
        with mock.patch.object(sdk_worker, "Agent", FakeAgent):
            out = sdk_worker.run_sdk_extract("Summarize", [], schema_name="doc_summary", cfg=cfg)
        self.assertTrue(out["ok"])
        self.assertEqual(out["schema"], "doc_summary")
        self.assertEqual(out["track"], "basalt-2.65")
        self.assertEqual(out["data"]["title"], "Test Doc")
        self.assertEqual(out["data"]["key_points"], ["Point A"])


class TestScanWatchDir(unittest.TestCase):
    def test_detects_banned_chars_and_pii_without_leaking_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            watch_dir = root / "watch"
            watch_dir.mkdir()
            secret_key = "sk-proj-1234567890abcdefghijklmnop"
            rrn = "900101-1234567"
            phone = "010-9876-5432"
            email = "secret.person@example.com"
            korean_file = watch_dir / "지원서_test.md"
            korean_file.write_text(
                "Line 1: skills • Python · Rust\n"
                f"Line 2: key={secret_key} rrn={rrn}\n"
                f"Line 3: phone={phone} email={email}\n"
                "Line 4: ◦ ▪ — – ㆍ\n",
                encoding="utf-8",
            )
            (watch_dir / ".git").mkdir()
            (watch_dir / ".git" / "ignored.md").write_text("• secret\n", encoding="utf-8")

            cfg = LocalKitConfig.load()
            cfg.config_path = root / "config.json"
            report = root / "watch_report.json"
            indexed_calls = []

            class FakeRagStore:
                def index_path(self, target_path: str):
                    indexed_calls.append(target_path)
                    return {"ok": True, "indexed_files": 1}

            result = sdk_worker.scan_watch_dir(
                str(watch_dir),
                cfg=cfg,
                report_path=str(report),
                index_rag=True,
                rag_store=FakeRagStore(),
            )

            self.assertTrue(result["ok"])
            self.assertEqual(result["files_scanned"], 1)
            self.assertEqual(result["rag_indexed"], 1)
            self.assertEqual(indexed_calls, [str(watch_dir.resolve())])
            self.assertEqual(result["report_path"], str(report.resolve()))
            self.assertTrue(report.exists())

            report_text = report.read_text(encoding="utf-8")
            for raw_secret in (secret_key, rrn, phone, email):
                self.assertNotIn(raw_secret, report_text)
            report_obj = json.loads(report_text)
            kinds = {w["kind"] for w in report_obj["warnings"]}
            self.assertIn("banned_character", kinds)
            self.assertIn("sensitive_pattern", kinds)
            banned = next(w for w in report_obj["warnings"] if w["kind"] == "banned_character")
            for ch in "•·ㆍ◦▪—–":
                self.assertIn(ch, banned["characters"])
            self.assertIn(1, banned["line_numbers"])
            self.assertIn(4, banned["line_numbers"])
            sensitive = next(w for w in report_obj["warnings"] if w["kind"] == "sensitive_pattern")
            self.assertIn("OPENAI_KEY", sensitive["redacted_types"])
            self.assertIn("EMAIL_ADDRESS", sensitive["redacted_types"])


class TestExtractInputCap(unittest.TestCase):
    def test_extract_caps_each_file_at_60000_chars(self) -> None:
        self.assertEqual(sdk_worker._MAX_EXTRACT_CHARS_PER_FILE, 60000)
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "long.txt"
            path.write_text("X" * 70000, encoding="utf-8")
            text = sdk_worker.read_local_extract_inputs([str(path)])
        self.assertEqual(text.count("X"), 60000)


class TestCliParsers(unittest.TestCase):
    def test_build_parser_accepts_sdk_extract_and_sdk_watch_once(self) -> None:
        parser = cli.build_parser()
        args_extract = parser.parse_args(
            ["sdk-extract", "Summarize this", "--file", "a.md", "--file", "b.txt", "--schema", "profile"]
        )
        self.assertEqual(args_extract.command, "sdk-extract")
        self.assertEqual(args_extract.prompt, "Summarize this")
        self.assertEqual(args_extract.files, ["a.md", "b.txt"])
        self.assertEqual(args_extract.schema, "profile")

        args_default = parser.parse_args(["sdk-extract", "Hello"])
        self.assertEqual(args_default.files, [])
        self.assertEqual(args_default.schema, "doc_summary")

        args_watch = parser.parse_args(["sdk-watch", "./docs", "--once", "--report", "r.json"])
        self.assertEqual(args_watch.command, "sdk-watch")
        self.assertEqual(args_watch.dir, "./docs")
        self.assertTrue(args_watch.once)
        self.assertEqual(args_watch.report, "r.json")


if __name__ == "__main__":
    unittest.main()
