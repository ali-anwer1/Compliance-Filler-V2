"""Tests for credentials, OpenAI/Ollama providers, cache incomplete handling, and Verifier."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

try:
    import openai
except ImportError:
    openai = None
import requests

from compliance_agent.config import ClientConfig, ProfileConfig, RedactConfig, Settings, VerifyConfig
from compliance_agent.domain import Attribute
from compliance_agent.llm import credentials, providers
from compliance_agent.llm.cache import Caller
from compliance_agent.llm.verify import Verifier
from compliance_agent.paths import DataPaths
from compliance_agent.validate.specs import ValidatedSpecRow, SpecValidationResult


def _profile(
    name: str,
    provider: str,
    model: str = "test-model",
    pdf_mode: str = "text",
) -> ProfileConfig:
    return ProfileConfig(
        name=name,
        provider=provider,
        model=model,
        host="http://localhost:11434",
        api_key_env="TEST_OPENAI_KEY",
        pdf_mode=pdf_mode,
        num_ctx=4096,
        price_input_per_m=1.0,
        price_cached_per_m=0.1,
        price_output_per_m=2.0,
        price_web_per_call=0.05,
    )


class TestCredentialsAndProviders(unittest.TestCase):
    def test_memory_store_save_get_remove_masked_and_priority(self) -> None:
        mem = credentials.MemoryStore()
        fake_saved = "sk-" + "savedkey1234567890"
        fake_env = "sk-" + "envkey000000000000"
        with patch.object(credentials, "STORE", mem):
            with self.assertRaises(credentials.CredentialError):
                credentials.save("TEST_OPENAI_KEY", "")
            with self.assertRaises(credentials.CredentialError):
                credentials.save("TEST_OPENAI_KEY", "sk-has space")

            credentials.save("TEST_OPENAI_KEY", fake_saved)
            self.assertEqual(credentials.get("TEST_OPENAI_KEY"), fake_saved)
            self.assertEqual(credentials.masked(fake_saved), "sk-…7890")

            prof = _profile("openai", "openai")
            with patch.dict(os.environ, {"TEST_OPENAI_KEY": fake_env}):
                # Saved credential takes priority over env var (D56).
                self.assertEqual(providers.api_key(prof), fake_saved)
                self.assertEqual(providers.key_source(prof), "saved")

                self.assertTrue(credentials.remove("TEST_OPENAI_KEY"))
                self.assertFalse(credentials.remove("TEST_OPENAI_KEY"))
                self.assertEqual(providers.api_key(prof), fake_env)
                self.assertEqual(providers.key_source(prof), "environment")

    @unittest.skipIf(openai is None, "openai package not installed")
    def test_openai_provider_file_text_web_errors_and_incomplete(self) -> None:
        captured_kwargs: list[dict] = []

        class FakeResponses:
            def __init__(self, mode: str = "ok") -> None:
                self.mode = mode

            def create(self, **kwargs):
                captured_kwargs.append(kwargs)
                if self.mode == "auth":
                    req = requests.Request("POST", "https://api.example.invalid").prepare()
                    resp = requests.Response()
                    resp.status_code = 401
                    resp.request = req
                    raise openai.AuthenticationError("bad key", response=resp, body=None)
                status = "incomplete" if self.mode == "incomplete" else "completed"
                return SimpleNamespace(
                    output_text='{"model":"M1","brand":"B","configuration":"","rows":[]}',
                    status=status,
                    output=[SimpleNamespace(type="web_search_call")],
                    usage=SimpleNamespace(
                        input_tokens=1000,
                        output_tokens=200,
                        input_tokens_details=SimpleNamespace(cached_tokens=200),
                    ),
                )

        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "SecretClientName.pdf"
            pdf.write_bytes(b"%PDF-1.4 dummy")
            prof = _profile("openai", "openai", model="gpt-test", pdf_mode="file")

            fake_client = SimpleNamespace(
                responses=FakeResponses("ok"),
                models=SimpleNamespace(retrieve=lambda m: SimpleNamespace(id=m)),
            )
            prov = providers.OpenAIResponsesProvider(prof, client=fake_client)

            # File mode sends fixed SENT_NAME = "document.pdf", never the real filename.
            rep = prov.call("Extract", {"type": "object"}, providers.Doc(pdf=pdf, text=None), web=True)
            content = captured_kwargs[-1]["input"][0]["content"]
            self.assertEqual(content[0]["type"], "input_file")
            self.assertEqual(content[0]["filename"], "document.pdf")
            self.assertIn("tools", captured_kwargs[-1])
            self.assertGreater(rep.cost_usd, 0.0)
            self.assertFalse(rep.incomplete)

            # check_key succeeds via mocked client.models.retrieve.
            self.assertIn("gpt-test", providers.check_key(prof, client=fake_client))

            # Incomplete response is flagged so Caller will not cache it.
            inc_prov = providers.OpenAIResponsesProvider(
                prof, client=SimpleNamespace(responses=FakeResponses("incomplete"))
            )
            inc_rep = inc_prov.call("Extract", {"type": "object"}, providers.Doc(pdf=pdf, text="hello"))
            self.assertTrue(inc_rep.incomplete)

            # Auth error is fatal.
            auth_prov = providers.OpenAIResponsesProvider(
                prof, client=SimpleNamespace(responses=FakeResponses("auth"))
            )
            with self.assertRaises(providers.ProviderError) as ctx:
                auth_prov.call("Extract", {"type": "object"}, providers.Doc(pdf=pdf, text="hello"))
            self.assertTrue(ctx.exception.fatal)

    def test_ollama_provider_think_retry_incomplete_and_models(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "sheet.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            prof = _profile("local", "ollama", model="qwen3:8b", pdf_mode="text")
            prov = providers.OllamaProvider(prof)

            with self.assertRaises(providers.ProviderError):
                prov.call("p", {}, providers.Doc(pdf=pdf, text=None))
            with self.assertRaises(providers.ProviderError):
                prov.call("p", {}, providers.Doc(pdf=pdf, text="txt"), web=True)

            calls: list[dict] = []

            def fake_post(url, json=None, timeout=None):
                calls.append(dict(json or {}))
                r = requests.Response()
                if len(calls) == 1:
                    r.status_code = 400
                    r._content = b'{"error":"think parameter not supported"}'
                    return r
                r.status_code = 200
                r._content = (
                    b'{"message":{"content":"{\\"rows\\":[]}"},'
                    b'"prompt_eval_count":4050,"eval_count":100,"done_reason":"length",'
                    b'"load_duration":1000000000,"prompt_eval_duration":2000000000,"eval_duration":4000000000}'
                )
                return r

            with patch("compliance_agent.llm.providers.requests.post", side_effect=fake_post):
                rep = prov.call("prompt", {}, providers.Doc(pdf=pdf, text="doc text"))
            self.assertEqual(len(calls), 2)
            self.assertIn("think", calls[0])
            self.assertNotIn("think", calls[1])
            self.assertTrue(rep.incomplete)
            self.assertEqual(rep.timing, {"load": 1.0, "read": 2.0, "write": 4.0})
            self.assertIn("read 2 s", providers.timing_text(rep.timing, 100, 40))

            # Caller must not cache incomplete replies.
            paths = DataPaths(root=Path(tmp) / "data")
            caller = Caller(paths, prof, "specs")
            caller._provider = SimpleNamespace(call=lambda *a, **kw: rep)
            got_rep, from_cache, cf = caller.get(pdf, "prompt", {}, providers.Doc(pdf=pdf, text="doc text"))
            self.assertFalse(from_cache)
            self.assertTrue(got_rep.incomplete)
            self.assertFalse(cf.exists())

            # ollama_models parses /api/tags and flags embedding models.
            def fake_get(url, timeout=None):
                r = requests.Response()
                r.status_code = 200
                r._content = (
                    b'{"models":[{"name":"qwen3:8b","size":5000000000,"details":{"parameter_size":"8B","quantization_level":"Q4","family":"qwen"}},'
                    b'{"name":"nomic-embed-text","size":300000000,"details":{"family":"bert"}}]}'
                )
                return r

            with patch("compliance_agent.llm.providers.requests.get", side_effect=fake_get):
                models, err = providers.ollama_models(prof)
            self.assertEqual(err, "")
            self.assertEqual([m.name for m in models], ["nomic-embed-text", "qwen3:8b"])
            self.assertTrue(models[0].embedding)
            self.assertFalse(models[1].embedding)

    def test_verifier_flags_mismatch_and_handles_missing_reply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = DataPaths(root=root / "data")
            mock_dir = root / "mock"
            mock_dir.mkdir(parents=True)
            pdf = root / "Alpha.pdf"
            pdf.write_bytes(b"Alpha")
            mock_prof = _profile("mock", "mock", model="")
            settings = Settings(
                default_profile="mock",
                client=ClientConfig(),
                verify=VerifyConfig(always=True, profile="mock"),
                redact=RedactConfig(),
                profiles={"mock": mock_prof},
            )
            lib = [
                Attribute(1, 1, "SB-A01", "A", "Screen size", "inch", "MIN", "Important", "Size", "", "", "", 10, 1, None, "", "", "", ""),
                Attribute(2, 1, "SB-C02", "C", "Mic pickup", "m", "MIN", "Important", "Mic range", "", "", "", 20, 1, None, "", "", "", ""),
            ]
            res = SpecValidationResult(
                model="Alpha",
                rows=[
                    ValidatedSpecRow("Alpha", "SB-A01", 75, "75", 75.0, None, None, 1, "p.1", 1, "Screen: 75 inch", "", "auto"),
                    ValidatedSpecRow("Alpha", "SB-C02", 10, "10", 10.0, None, None, 1, "p.1", 1, "Wireless range: 10 m", "", "auto"),
                ],
            )
            (mock_dir / "Alpha.verify_specs.json").write_text(
                '{"rows":['
                '{"id":"SB-A01","verdict":"match","reason":""},'
                '{"id":"SB-C02","verdict":"mismatch","reason":"wireless range, not mic"}'
                ']}',
                encoding="utf-8",
            )
            ver = Verifier(settings, paths, mock_prof, mock_dir=mock_dir)
            flagged, warn = ver.check_specs(res, lib, pdf)
            self.assertEqual((flagged, warn), (1, ""))
            self.assertEqual(res.rows[0].review, "auto")
            self.assertEqual(res.rows[1].review, "pending")
            self.assertTrue(any("verifier: mismatch" in msg for msg in res.rows[1].reasons))

    def test_ollama_timeout_and_request_error_are_non_fatal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "sheet.pdf"
            pdf.write_bytes(b"%PDF-1.4")
            prof = _profile("local", "ollama", model="qwen3:8b", pdf_mode="text")
            prov = providers.OllamaProvider(prof)

            with patch(
                "compliance_agent.llm.providers.requests.post",
                side_effect=requests.ReadTimeout("timed out waiting for Ollama"),
            ):
                with self.assertRaises(providers.ProviderError) as ctx:
                    prov.call("prompt", {}, providers.Doc(pdf=pdf, text="doc text"))
            self.assertFalse(ctx.exception.fatal)
            self.assertIn("timed out", str(ctx.exception))

            with patch(
                "compliance_agent.llm.providers.requests.post",
                side_effect=requests.ConnectTimeout("connect timed out"),
            ):
                with self.assertRaises(providers.ProviderError) as ctx2:
                    prov.call("prompt", {}, providers.Doc(pdf=pdf, text="doc text"))
            self.assertFalse(ctx2.exception.fatal)

            with patch(
                "compliance_agent.llm.providers.requests.post",
                side_effect=requests.ConnectionError("connection refused"),
            ):
                with self.assertRaises(providers.ProviderError) as ctx3:
                    prov.call("prompt", {}, providers.Doc(pdf=pdf, text="doc text"))
            self.assertTrue(ctx3.exception.fatal)


if __name__ == "__main__":
    unittest.main()
