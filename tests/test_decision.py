"""Unit tests for Windows DPAPI secret storage and 2-zone Decision Engine (`lk key`, `lk decide`)."""

import base64
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from local_kit import cli
from local_kit.config import LocalKitConfig
from local_kit.decision import (
    DECISION_PRESETS,
    build_local_decision_schema,
    run_decision,
)
from local_kit.secrets import (
    delete_gemini_key,
    get_gemini_key_status,
    load_gemini_key,
    scrub_secret,
    store_gemini_key,
)


_SAMPLE_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2eoAAAAASUVORK5CYII="
)


class TestDpapiSecrets(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = pathlib.Path(self.tmpdir.name)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_dpapi_roundtrip_ignores_env_and_never_exposes_plaintext(self) -> None:
        fake_key = "AIzaSyDummyKeyForDpapiRoundtrip9988"
        meta = store_gemini_key(fake_key, tier="paid", store_dir=self.store)
        self.assertTrue(meta["ok"])
        self.assertEqual(meta["tier"], "paid")
        self.assertEqual(meta["last4"], "9988")
        self.assertNotIn(fake_key, json.dumps(meta))

        dpapi_bytes = (self.store / "gemini.dpapi").read_bytes()
        self.assertNotIn(fake_key.encode("utf-8"), dpapi_bytes)

        status = get_gemini_key_status(store_dir=self.store)
        self.assertTrue(status["configured"])
        self.assertEqual(status["tier"], "paid")
        self.assertEqual(status["storage"], "windows_dpapi")

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyWrongEnvKeyShouldBeIgnored123"}):
            loaded_key, loaded_meta = load_gemini_key(store_dir=self.store)
        self.assertEqual(loaded_key, fake_key)
        self.assertEqual(loaded_meta["tier"], "paid")

        deleted = delete_gemini_key(store_dir=self.store)
        self.assertTrue(deleted["deleted"])
        self.assertFalse(get_gemini_key_status(store_dir=self.store)["configured"])

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "AIzaSyShouldStillRaiseFileNotFound123"}):
            with self.assertRaises(FileNotFoundError):
                load_gemini_key(store_dir=self.store)

    def test_cli_key_set_requires_tty_and_exposes_no_key_flag(self) -> None:
        parser = cli.build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["key", "set", "gemini", "--tier", "paid", "--key", "secret"])

        with mock.patch.object(cli.sys.stdin, "isatty", return_value=False):
            rc = cli.main(["key", "set", "gemini", "--tier", "paid"])
        self.assertEqual(rc, 1)


class TestDecisionEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmpdir.name)
        self.cfg = LocalKitConfig.load()
        self.cfg.decision.usage_path = self.root / "decision_usage.json"
        self.cfg.decision.daily_limit = 5
        self.store = self.root / "secrets"

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_free_tier_blocks_essay_rubric_and_redact_for_public(self) -> None:
        res_essay = run_decision(
            zone="public",
            preset="essay-rubric",
            text="API latency improved by 40 percent.",
            config=self.cfg,
            key_loader=lambda: ("AIzaSyFreeTierTestKey1234567890abc", {"tier": "free"}),
            public_http_post_fn=lambda *a: self.fail("Should not call public HTTP on free tier essay-rubric"),
        )
        self.assertFalse(res_essay["ok"])
        self.assertEqual(res_essay["error_code"], "ERR_FREE_TIER_BLOCKS_ESSAY_PUBLIC")

        res_redact = run_decision(
            zone="public",
            preset="job-screen",
            text="Backend developer 010-1234-5678",
            redact_for_public=True,
            config=self.cfg,
            key_loader=lambda: ("AIzaSyFreeTierTestKey1234567890abc", {"tier": "free"}),
            public_http_post_fn=lambda *a: self.fail("Should not call public HTTP with redact_for_public on free tier"),
        )
        self.assertFalse(res_redact["ok"])
        self.assertEqual(res_redact["error_code"], "ERR_FREE_TIER_BLOCKS_ESSAY_PUBLIC")

    def test_pii_blocked_without_flag_and_redacted_with_paid_tier(self) -> None:
        raw_text = "지원자 홍길동 010-1234-5678 dev@corp.kr 서울대 프로젝트 경험"
        blocked = run_decision(
            zone="public",
            preset="essay-rubric",
            text=raw_text,
            config=self.cfg,
            key_loader=lambda: ("AIzaSyPaidTierTestKey1234567890abc", {"tier": "paid"}),
            public_http_post_fn=lambda *a: self.fail("Unmasked PII should be blocked"),
        )
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error_code"], "ERR_PII_BLOCKED_FOR_PUBLIC")
        self.assertIn("KR_PHONE", blocked["matched_flags"])
        self.assertNotIn("010-1234-5678", json.dumps(blocked))

        captured = {}

        def fake_public_post(url, payload, headers, timeout):
            captured["url"] = url
            captured["payload"] = payload
            captured["headers"] = headers
            return {
                "answers": {
                    "answers_prompt": {"type": "score", "score": 0.78, "probabilities": {"Strong": 0.7, "Weak": 0.3}, "confidence": 0.85},
                    "quantified_evidence": {"type": "score", "score": 0.65, "confidence": 0.8},
                    "role_keyword_alignment": {"type": "score", "score": 0.82, "confidence": 0.88},
                    "excessive_cliches": {"type": "noul", "noul": 0.15, "confidence": 0.9},
                    "structure_clarity": {"type": "score", "score": 0.75, "confidence": 0.83},
                },
                "usage": {"total_input_tokens": 120, "total_output_tokens": 0},
            }

        ok_res = run_decision(
            zone="public",
            preset="essay-rubric",
            text=raw_text,
            redact_for_public=True,
            redact_terms=["홍길동", "서울대"],
            config=self.cfg,
            key_loader=lambda: ("AIzaSyPaidTierTestKey1234567890abc", {"tier": "paid"}),
            public_http_post_fn=fake_public_post,
        )
        self.assertTrue(ok_res["ok"])
        sent_input = captured["payload"]["input"]
        self.assertNotIn("010-1234-5678", sent_input)
        self.assertNotIn("dev@corp.kr", sent_input)
        self.assertNotIn("홍길동", sent_input)
        self.assertNotIn("서울대", sent_input)
        self.assertIn("[REDACTED:KR_PHONE]", sent_input)
        self.assertIn("[REDACTED:EMAIL_ADDRESS]", sent_input)
        self.assertIn("[REDACTED:TERM]", sent_input)
        self.assertIn("CUSTOM_TERM", ok_res["redacted_flags"])
        self.assertEqual(ok_res["answers"]["excessive_cliches"]["value"], False)
        self.assertEqual(ok_res["answers"]["answers_prompt"]["expected_score"], 0.78)

    def test_permanent_secret_files_always_blocked_even_with_redact_for_public(self) -> None:
        env_file = self.root / ".env"
        env_file.write_text("SECRET=demo\n", encoding="utf-8")
        dpapi_file = self.root / "gemini.dpapi"
        dpapi_file.write_bytes(b"cipher")

        for f in (env_file, dpapi_file):
            res = run_decision(
                zone="public",
                preset="job-screen",
                file_path=str(f),
                redact_for_public=True,
                config=self.cfg,
                key_loader=lambda: ("AIzaSyPaidTierTestKey1234567890abc", {"tier": "paid"}),
                public_http_post_fn=lambda *a: self.fail("Secret file must never reach public API"),
            )
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], "ERR_SECRET_FILE_BLOCKED")

    def test_public_multimodal_limits_and_error_scrubbing(self) -> None:
        img = self.root / "screen.png"
        img.write_bytes(_SAMPLE_PNG)
        captured = {}

        def fake_post(url, payload, headers, timeout):
            captured["payload"] = payload
            captured["headers"] = headers
            return {
                "answers": {
                    "has_validation_error": {"type": "noul", "noul": 0.92, "confidence": 0.95},
                    "is_session_expired": {"type": "noul", "noul": 0.02, "confidence": 0.97},
                    "has_captcha": {"type": "noul", "noul": 0.01, "confidence": 0.99},
                    "is_submitted": {"type": "noul", "noul": 0.01, "confidence": 0.99},
                    "next_action": {"type": "choice", "choice": "fix_errors", "probabilities": {"fix_errors": 0.94}, "confidence": 0.94},
                }
            }

        res = run_decision(
            zone="public",
            preset="form-gate",
            text="Check form error banner",
            image_paths=[str(img)],
            resolution="high",
            config=self.cfg,
            key_loader=lambda: ("AIzaSyPaidTierTestKey1234567890abc", {"tier": "paid"}),
            public_http_post_fn=fake_post,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["answers"]["next_action"]["value"], "fix_errors")
        parts = captured["payload"]["input"]
        self.assertIsInstance(parts, list)
        self.assertEqual(parts[1]["type"], "image")
        self.assertEqual(parts[1]["mime_type"], "image/png")
        self.assertEqual(parts[1]["resolution"], "high")
        self.assertEqual(captured["headers"]["x-goog-api-key"], "AIzaSyPaidTierTestKey1234567890abc")

        # HTTP failure scrubs secret key literals
        self.cfg.decision.daily_limit = 2
        res_err = run_decision(
            zone="public",
            preset="job-screen",
            text="Public backend posting",
            config=self.cfg,
            key_loader=lambda: ("AIzaSyPaidTierTestKey1234567890abc", {"tier": "paid"}),
            public_http_post_fn=lambda *a: (_ for _ in ()).throw(
                RuntimeError("boom with AIzaSyPaidTierTestKey1234567890abc")
            ),
        )
        self.assertFalse(res_err["ok"])
        self.assertNotIn("AIzaSyPaidTierTestKey1234567890abc", res_err["error"])

        # 3rd call hits daily_limit=2 (first 2 calls already incremented usage_path)
        res_cap = run_decision(
            zone="public",
            preset="job-screen",
            text="Another posting",
            config=self.cfg,
            key_loader=lambda: ("AIzaSyPaidTierTestKey1234567890abc", {"tier": "paid"}),
            public_http_post_fn=fake_post,
        )
        self.assertFalse(res_cap["ok"])
        self.assertEqual(res_cap["error_code"], "ERR_DAILY_LIMIT_EXCEEDED")

        # Input char limit check
        self.cfg.decision.max_input_chars = 1000
        res_big = run_decision(
            zone="public",
            preset="job-screen",
            text="x" * 1005,
            config=self.cfg,
        )
        self.assertFalse(res_big["ok"])
        self.assertEqual(res_big["error_code"], "ERR_INPUT_TOO_LARGE")

    def test_local_zone_schema_and_normalized_output_without_input_echo(self) -> None:
        schema = build_local_decision_schema(DECISION_PRESETS["job-screen"])
        self.assertEqual(schema["properties"]["stack_match"]["properties"]["level_index"]["maximum"], 4)
        self.assertIn("backend", schema["properties"]["role_track"]["properties"]["choice"]["enum"])

        captured = {}

        def fake_local_post(url, payload, timeout):
            captured["url"] = url
            captured["payload"] = payload
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "is_eligible": {"probability": 0.9, "confidence": 0.85},
                                    "location_ok": {"probability": 0.8, "confidence": 0.8},
                                    "portfolio_required": {"probability": 0.1, "confidence": 0.9},
                                    "stack_match": {"level_index": 4, "confidence": 0.92},
                                    "role_track": {"choice": "ai_agent", "confidence": 0.95},
                                }
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            }

        secret_phrase = "TOP_SECRET_LOCAL_RESUME_TEXT_DO_NOT_ECHO"
        res = run_decision(
            zone="local",
            preset="job-screen",
            text=secret_phrase,
            config=self.cfg,
            local_http_post_fn=fake_local_post,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["zone"], "local")
        self.assertEqual(res["provider"], "basalt")
        self.assertEqual(captured["payload"]["response_format"]["type"], "json_schema")
        self.assertEqual(res["answers"]["stack_match"]["expected_score"], 1.0)
        self.assertEqual(res["answers"]["stack_match"]["best_level"], "Exact core stack match")
        self.assertEqual(res["answers"]["role_track"]["value"], "ai_agent")
        self.assertNotIn(secret_phrase, json.dumps(res))

    def test_scrub_secret_utility(self) -> None:
        s = scrub_secret("err AIzaSyCustomSecretToken1234567890", "CustomSecretToken1234567890")
        self.assertNotIn("CustomSecretToken", s)


if __name__ == "__main__":
    unittest.main()
