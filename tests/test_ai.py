"""Tests for the ai column type. No network: the client factory is patched."""

from __future__ import annotations

import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx
import openai

from listmason.columns import ai
from listmason.columns.base import EMPTY, ERROR, OK, SKIPPED, Context

KEY = "sk-ant-test-SECRET-1234567890"
PRICING = {
    "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125,
                         "long_context_threshold": 100000, "long_input": 0.50, "long_output": 2.50},
    "claude-sonnet-4-6": {"input": 3.0, "output": 15.0},
    "claude-sonnet-5-5": {"input": 2.0, "output": 10.0},
    "claude-opus-5-5": {"input": 4.0, "output": 20.0},
    "claude-opus-5-6": {"input": 4.0, "output": 20.0},
    "claude-sonnet-5-6": {"input": 2.0, "output": 10.0},
    "claude-haiku-4-5": {"input": 1.0, "output": 5.0},
    "gpt-4.1-mini": {"input": 0.40, "output": 1.60, "cache_read": 0.10},
    "gpt-5-mini": {"input": 0.25, "output": 2.00, "cache_read": 0.025},
}


def ctx(**env) -> Context:
    return Context(pricing=PRICING, env={"ANTHROPIC_API_KEY": KEY, **env})


def message(text: str, stop: str = "end_turn", inp: int = 100, out: int = 20,
            cache_read: int = 0, cache_write: int = 0, thinking: bool = False):
    content = [SimpleNamespace(type="text", text=text)]
    if thinking:
        content.insert(0, SimpleNamespace(type="thinking", thinking="", signature="sig"))
    return SimpleNamespace(
        content=content,
        stop_reason=stop,
        usage=SimpleNamespace(input_tokens=inp, output_tokens=out,
                              cache_read_input_tokens=cache_read,
                              cache_creation_input_tokens=cache_write),
    )


def api_error(cls, status: int):
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx.Response(status, request=request)
    return cls(f"error {status}", response=response, body=None)


class FakeClient:
    """Mimics anthropic.Anthropic: .messages.create returns or raises in order."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class AiTestCase(unittest.TestCase):
    def setUp(self):
        ai._clients.clear()
        patcher = mock.patch.object(ai, "BACKOFF_BASE", 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_with(self, client, cfg, context=None):
        with mock.patch.object(ai, "_make_client", return_value=client) as factory:
            result = ai.run(cfg, context or ctx())
        self.factory = factory
        return result

    def assertNoKey(self, result):
        blob = repr((result.source, result.meta, result.error, result.value, result.fields))
        self.assertNotIn(KEY, blob)


class TestPlainAnswers(AiTestCase):
    def test_plain_answer_and_cost(self):
        client = FakeClient(message("Acme sells widgets", inp=1000, out=200, thinking=True))
        r = self.run_with(client, {"prompt": "What does Acme sell?"})
        self.assertEqual(r.status, OK)
        self.assertEqual(r.value, "Acme sells widgets")
        self.assertEqual(r.source, "anthropic:claude-haiku-5-5")
        # 1000 * 0.10 / 1e6 + 200 * 0.50 / 1e6
        self.assertAlmostEqual(r.cost_usd, 0.0002)
        self.assertEqual(r.meta["input_tokens"], 1000)
        self.assertEqual(r.meta["output_tokens"], 200)
        self.assertEqual(r.meta["stop_reason"], "end_turn")
        self.assertEqual(r.meta["attempts"], 1)
        self.assertIn("elapsed_ms", r.meta)
        self.assertNotIn("truncated", r.meta)
        sent = client.calls[0]
        self.assertEqual(sent["model"], "claude-haiku-5-5")
        self.assertEqual(sent["max_tokens"], 300)
        self.assertNotIn("temperature", sent)
        self.assertEqual(sent["extra_body"]["output_config"]["effort"], "low")
        self.assertNoKey(r)

    def test_cache_tokens_priced(self):
        client = FakeClient(message("x", inp=10, out=10, cache_read=2000, cache_write=0))
        r = self.run_with(client, {"prompt": "p"})
        expected = (10 * 0.10 + 10 * 0.50 + 2000 * 0.01) / 1e6
        self.assertAlmostEqual(r.cost_usd, expected)
        self.assertEqual(r.meta["input_tokens"], 2010)
        self.assertEqual(r.meta["cache_read_tokens"], 2000)

    def test_long_context_rate_card(self):
        client = FakeClient(message("x", inp=200000, out=100))
        r = self.run_with(client, {"prompt": "p"})
        self.assertAlmostEqual(r.cost_usd, (200000 * 0.50 + 100 * 2.50) / 1e6)

    def test_skip_variants_are_empty(self):
        for answer in ("SKIP", '"skip."', " Skip ", "skip", "'SKIP'."):
            with self.subTest(answer=answer):
                ai._clients.clear()
                r = self.run_with(FakeClient(message(answer)), {"prompt": "p"})
                self.assertEqual(r.status, EMPTY)
                self.assertEqual(r.value, "")
                self.assertGreater(r.cost_usd, 0)

    def test_custom_skip_token(self):
        r = self.run_with(FakeClient(message("none")), {"prompt": "p", "skip_token": "NONE"})
        self.assertEqual(r.status, EMPTY)

    def test_skip_inside_sentence_is_not_skip(self):
        r = self.run_with(FakeClient(message("I would SKIP this one")), {"prompt": "p"})
        self.assertEqual(r.status, OK)

    def test_quote_stripping(self):
        r = self.run_with(FakeClient(message('  "Hello there"  ')), {"prompt": "p"})
        self.assertEqual(r.value, "Hello there")
        ai._clients.clear()
        r = self.run_with(FakeClient(message("“Curly”")), {"prompt": "p"})
        self.assertEqual(r.value, "Curly")
        ai._clients.clear()
        r = self.run_with(FakeClient(message('""double""')), {"prompt": "p"})
        self.assertEqual(r.value, '"double"')  # one layer only

    def test_strip_false_keeps_text(self):
        r = self.run_with(FakeClient(message(' "kept" ')), {"prompt": "p", "strip": False})
        self.assertEqual(r.value, ' "kept" ')

    def test_empty_prompt_skipped(self):
        client = FakeClient()
        r = self.run_with(client, {"prompt": "   \n"})
        self.assertEqual(r.status, SKIPPED)
        self.assertEqual(r.error, "empty prompt")
        self.assertEqual(client.calls, [])

    def test_truncation_flag(self):
        r = self.run_with(FakeClient(message("A long answer that got cu", stop="max_tokens")),
                          {"prompt": "p"})
        self.assertEqual(r.status, OK)
        self.assertEqual(r.value, "A long answer that got cu")
        self.assertTrue(r.meta["truncated"])


    def test_refusal_is_permanent_failure(self):
        r = self.run_with(FakeClient(message("", stop="refusal")), {"prompt": "p"})
        self.assertEqual(r.status, ERROR)
        self.assertFalse(r.retryable)

    def test_temperature_sent_only_when_set(self):
        client = FakeClient(message("ok"))
        self.run_with(client, {"prompt": "p", "model": "claude-sonnet-4-6", "temperature": 0.2})
        self.assertEqual(client.calls[0]["temperature"], 0.2)


class TestThinking(AiTestCase):
    def sent(self, cfg):
        client = FakeClient(message("ok"))
        self.run_with(client, {"prompt": "p", **cfg})
        return client.calls[0]

    def test_haiku_5_5_thinking_disabled_by_default(self):
        sent = self.sent({"max_tokens": 250})
        self.assertEqual(sent["thinking"], {"type": "disabled"})
        self.assertEqual(sent["max_tokens"], 250)  # no allowance needed
        self.assertEqual(sent["extra_body"]["output_config"]["effort"], "low")

    def test_sonnet_5_5_uses_between_tools(self):
        sent = self.sent({"model": "claude-sonnet-5-5"})
        self.assertEqual(sent["thinking"], {"type": "between_tools"})
        self.assertEqual(sent["max_tokens"], 300)

    def test_opus_5_5_cannot_disable_gets_allowance(self):
        sent = self.sent({"model": "claude-opus-5-5", "max_tokens": 250})
        self.assertNotIn("thinking", sent)
        self.assertEqual(sent["max_tokens"], 250 + ai.THINKING_ALLOWANCE)
        self.assertEqual(sent["extra_body"]["output_config"]["effort"], "low")

    def check_always_on(self, model):
        sent = self.sent({"model": model, "max_tokens": 250})
        self.assertNotIn("thinking", sent)
        self.assertEqual(sent["max_tokens"], 250 + ai.THINKING_ALLOWANCE)
        self.assertEqual(sent["extra_body"]["output_config"]["effort"], "low")
        self.assertEqual(ai._cache_min_tokens(model), 512)
        self.assertIn("temperature", " ".join(ai.validate({"prompt": "p", "model": model, "temperature": 0.2}, ctx())))

    def test_opus_5_6_cannot_disable_gets_allowance(self):
        self.check_always_on("claude-opus-5-6")

    def test_sonnet_5_6_cannot_disable_gets_allowance(self):
        self.check_always_on("claude-sonnet-5-6")

    def test_schema_failure_is_an_error_not_a_cell(self):
        r = self.run_with(FakeClient(message('{"a": "x", "b": "y"}', stop="schema_enforcement_failed")),
                          {"prompt": "p", "model": "claude-opus-5-6", "fields": ["a", "b"]})
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)

    def test_sonnet_4_6_sends_nothing(self):
        sent = self.sent({"model": "claude-sonnet-4-6"})
        self.assertNotIn("thinking", sent)
        self.assertEqual(sent["max_tokens"], 300)

    def test_thinking_true_is_adaptive_with_allowance(self):
        sent = self.sent({"thinking": True, "max_tokens": 100})
        self.assertEqual(sent["thinking"], {"type": "adaptive"})
        self.assertEqual(sent["max_tokens"], 100 + ai.THINKING_ALLOWANCE)

    def test_budget_retry_then_success(self):
        client = FakeClient(message("", stop="max_tokens", inp=900, out=250, thinking=True),
                            message("the answer", inp=900, out=80))
        r = self.run_with(client, {"prompt": "p", "max_tokens": 250})
        self.assertEqual(r.status, OK)
        self.assertEqual(r.value, "the answer")
        self.assertEqual([c["max_tokens"] for c in client.calls], [250, 500])
        self.assertTrue(r.meta["budget_retry"])
        self.assertEqual(r.meta["attempts"], 2)
        self.assertEqual(r.meta["output_tokens"], 330)
        self.assertNotIn("truncated", r.meta)
        self.assertAlmostEqual(r.cost_usd, (1800 * 0.10 + 330 * 0.50) / 1e6)

    def test_budget_retry_only_once_then_retryable_failure(self):
        client = FakeClient(message("", stop="max_tokens", out=250, thinking=True),
                            message("", stop="max_tokens", out=500, thinking=True),
                            message("never"))
        r = self.run_with(client, {"prompt": "p", "max_tokens": 250})
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)
        self.assertIn("500", r.error)
        self.assertEqual(len(client.calls), 2)
        self.assertTrue(r.meta["truncated"])
        self.assertAlmostEqual(r.cost_usd, (200 * 0.10 + 750 * 0.50) / 1e6)

    def test_truncated_with_text_not_retried(self):
        client = FakeClient(message("partial answ", stop="max_tokens"), message("never"))
        r = self.run_with(client, {"prompt": "p"})
        self.assertEqual(r.status, OK)
        self.assertEqual(len(client.calls), 1)

    def test_validate_thinking_rules(self):
        def problems(**cfg):
            return " | ".join(ai.validate({"prompt": "p", **cfg}, ctx()))
        self.assertIn("effort high or below", problems(effort="xhigh"))
        self.assertEqual(problems(effort="xhigh", thinking=True), "")
        self.assertEqual(problems(model="claude-opus-5-5", effort="max"), "")
        self.assertIn("no adaptive thinking", problems(model="claude-haiku-4-5", thinking=True))
        self.assertIn("true or false", problems(thinking="no"))

    def test_estimate_includes_allowance(self):
        cfg = {"prompt": "x" * 300, "model": "claude-opus-5-5", "max_tokens": 100}
        per_row = ((300 / 3 + 1000) * 4.0 + (100 + ai.THINKING_ALLOWANCE) * 20.0) / 1e6
        self.assertAlmostEqual(ai.estimate(cfg, 10, ctx()), per_row * 10)
        cfg = {"prompt": "x" * 300, "max_tokens": 100}  # Haiku 5.5, thinking off: no allowance
        per_row = ((300 / 3 + 1000) * 0.10 + 100 * 0.50) / 1e6
        self.assertAlmostEqual(ai.estimate(cfg, 10, ctx()), per_row * 10)


class TestFields(AiTestCase):
    cfg = {"prompt": "p", "fields": ["signal", "evidence"]}

    def test_happy_path_uses_structured_output(self):
        client = FakeClient(message('{"signal": "hiring SDRs", "evidence": "5 open roles"}'))
        r = self.run_with(client, dict(self.cfg))
        self.assertEqual(r.status, OK)
        self.assertEqual(r.value, "hiring SDRs")
        self.assertEqual(r.fields, {"signal": "hiring SDRs", "evidence": "5 open roles"})
        fmt = client.calls[0]["extra_body"]["output_config"]["format"]
        self.assertEqual(fmt["type"], "json_schema")
        self.assertEqual(fmt["schema"]["required"], ["signal", "evidence"])
        self.assertFalse(fmt["schema"]["additionalProperties"])

    def test_fenced_json_with_prose(self):
        text = 'Here you go:\n```json\n{"signal": "raised a round", "evidence": "TechCrunch"}\n```'
        r = self.run_with(FakeClient(message(text)), dict(self.cfg))
        self.assertEqual(r.status, OK)
        self.assertEqual(r.fields["evidence"], "TechCrunch")

    def test_unparseable_output(self):
        text = "I could not find anything useful about this company. " * 10
        r = self.run_with(FakeClient(message(text)), dict(self.cfg))
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)
        self.assertIn(text[:200], r.error)
        self.assertNotIn(text[:201], r.error)

    def test_missing_key_is_unparseable(self):
        r = self.run_with(FakeClient(message('{"signal": "x"}')), dict(self.cfg))
        self.assertEqual(r.status, ERROR)
        self.assertIn("evidence", r.error)

    def test_first_field_skip_is_empty(self):
        r = self.run_with(FakeClient(message('{"signal": "SKIP", "evidence": ""}')), dict(self.cfg))
        self.assertEqual(r.status, EMPTY)

    def test_one_skipped_field_is_blanked_and_the_rest_kept(self):
        cfg = {**self.cfg, "fields": ["signal", "evidence", "buyer"]}
        r = self.run_with(FakeClient(message('{"signal": "sells x", "evidence": "SKIP", "buyer": "ops"}')), cfg)
        self.assertEqual(r.status, OK)
        self.assertEqual(r.fields, {"signal": "sells x", "evidence": "", "buyer": "ops"})

    def test_mostly_skipped_answer_is_empty_even_with_a_stray_first_field(self):
        # Seen live: the model meant to skip everything and garbled the first token.
        cfg = {**self.cfg, "fields": ["signal", "evidence", "buyer"]}
        r = self.run_with(FakeClient(message('{"signal": "SGRAPH", "evidence": "SKIP", "buyer": "SKIP"}')), cfg)
        self.assertEqual(r.status, EMPTY)

    def test_prompted_json_when_model_lacks_structured_output(self):
        client = FakeClient(message('{"signal": "a", "evidence": "b"}'))
        r = self.run_with(client, {**self.cfg, "model": "claude-sonnet-4-6", "system": "Be brief."})
        self.assertEqual(r.status, OK)
        sent = client.calls[0]
        self.assertIn('"signal", "evidence"', sent["system"])
        self.assertTrue(sent["system"].startswith("Be brief."))
        self.assertNotIn("format", sent.get("extra_body", {}).get("output_config", {}))


class TestRetries(AiTestCase):
    def test_rate_limit_then_success(self):
        client = FakeClient(api_error(anthropic.RateLimitError, 429), message("ok"))
        r = self.run_with(client, {"prompt": "p"})
        self.assertEqual(r.status, OK)
        self.assertEqual(r.meta["attempts"], 2)

    def test_overloaded_and_timeout_retried(self):
        timeout = anthropic.APITimeoutError(request=httpx.Request("POST", "https://x"))
        client = FakeClient(api_error(anthropic.InternalServerError, 529), timeout, message("ok"))
        r = self.run_with(client, {"prompt": "p"})
        self.assertEqual(r.status, OK)
        self.assertEqual(r.meta["attempts"], 3)

    def test_gives_up_retryable(self):
        errors = [api_error(anthropic.RateLimitError, 429) for _ in range(3)]
        r = self.run_with(FakeClient(*errors), {"prompt": "p", "retries": 2})
        self.assertEqual(r.status, ERROR)
        self.assertTrue(r.retryable)
        self.assertEqual(r.meta["attempts"], 3)

    def test_authentication_error_not_retried(self):
        client = FakeClient(api_error(anthropic.AuthenticationError, 401), message("never"))
        r = self.run_with(client, {"prompt": "p"})
        self.assertEqual(r.status, ERROR)
        self.assertFalse(r.retryable)
        self.assertEqual(r.meta["attempts"], 1)
        self.assertEqual(len(client.calls), 1)
        self.assertNoKey(r)

    def test_bad_request_not_retried(self):
        r = self.run_with(FakeClient(api_error(anthropic.BadRequestError, 400)), {"prompt": "p"})
        self.assertFalse(r.retryable)

    def test_key_scrubbed_from_error_text(self):
        err = api_error(anthropic.AuthenticationError, 401)
        err.message = f"invalid x-api-key {KEY}"
        r = self.run_with(FakeClient(err), {"prompt": "p"})
        self.assertNotIn(KEY, r.error)
        self.assertNoKey(r)

    def test_unexpected_exception_never_raises(self):
        client = FakeClient(ValueError("weird"))
        r = self.run_with(client, {"prompt": "p"})
        self.assertEqual(r.status, ERROR)


class TestClients(AiTestCase):
    def test_client_reused(self):
        client = FakeClient(message("a"), message("b"))
        with mock.patch.object(ai, "_make_client", return_value=client) as factory:
            ai.run({"prompt": "p"}, ctx())
            ai.run({"prompt": "q"}, ctx())
        self.assertEqual(factory.call_count, 1)

    def test_openai_provider(self):
        usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=50,
                                prompt_tokens_details=SimpleNamespace(cached_tokens=400))
        response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Paris"), finish_reason="stop")],
            usage=usage,
        )
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=mock.Mock(return_value=response))))
        r = self.run_with(client, {"prompt": "Capital of France?", "provider": "openai"},
                          ctx(OPENAI_API_KEY="sk-openai-x"))
        self.assertEqual(r.value, "Paris")
        self.assertEqual(r.source, "openai:gpt-4.1-mini")
        self.assertAlmostEqual(r.cost_usd, (600 * 0.40 + 400 * 0.10 + 50 * 1.60) / 1e6)

    def test_openai_auth_error_not_retried(self):
        request = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        err = openai.AuthenticationError("bad key", response=httpx.Response(401, request=request), body=None)
        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
            create=mock.Mock(side_effect=err))))
        r = self.run_with(client, {"prompt": "p", "provider": "openai"}, ctx(OPENAI_API_KEY="k"))
        self.assertFalse(r.retryable)


class TestProviders(AiTestCase):
    def openai_client(self):
        response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="ok"), finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, prompt_tokens_details=None))
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=mock.Mock(return_value=response))))

    def test_a_column_can_name_its_own_key(self):
        cfg = {"prompt": "p", "provider": "openai", "base_url": "https://openrouter.example/v1",
               "model": "gpt-4.1-mini", "key": "{{env.OPENROUTER_API_KEY}}"}
        self.assertEqual(ai.validate(cfg, ctx(OPENROUTER_API_KEY="sk-or")), [])
        self.assertTrue(any("OPENROUTER_API_KEY is not set" in p for p in ai.validate(cfg, ctx())))
        # In a run the template is already filled in: that value is the key used.
        client = self.openai_client()
        self.run_with(client, {**cfg, "key": "sk-or-filled"}, ctx(OPENAI_API_KEY="sk-openai"))
        self.assertEqual(self.factory.call_args[0][1], "sk-or-filled")

    def test_a_key_written_into_the_spec_is_refused(self):
        problems = ai.validate({"prompt": "p", "provider": "openai", "key": "sk-live-123"}, ctx(OPENAI_API_KEY="k"))
        self.assertTrue(any("never goes in the spec" in p for p in problems))

    def test_openai_reasoning_effort(self):
        cfg = {"prompt": "p", "provider": "openai", "model": "gpt-5-mini", "effort": "low"}
        self.assertEqual(ai.validate(cfg, ctx(OPENAI_API_KEY="k")), [])
        client = self.openai_client()
        self.run_with(client, cfg, ctx(OPENAI_API_KEY="k"))
        self.assertEqual(client.chat.completions.create.call_args.kwargs["reasoning_effort"], "low")
        self.assertTrue(ai.validate({**cfg, "effort": "max"}, ctx(OPENAI_API_KEY="k")))
        self.assertTrue(any("does not reason" in p for p in
                            ai.validate({**cfg, "model": "gpt-4.1-mini"}, ctx(OPENAI_API_KEY="k"))))


class TestCaching(AiTestCase):
    def test_long_system_marked_cacheable(self):
        client = FakeClient(message("ok"))
        self.run_with(client, {"prompt": "p", "system": "rules " * 600})  # ~3600 chars, ~900 tokens
        system = client.calls[0]["system"]
        self.assertIsInstance(system, list)
        self.assertEqual(system[0]["cache_control"], {"type": "ephemeral"})

    def test_short_system_left_plain(self):
        client = FakeClient(message("ok"))
        self.run_with(client, {"prompt": "p", "system": "Be brief."})
        self.assertEqual(client.calls[0]["system"], "Be brief.")

    def test_minimum_depends_on_model(self):
        # ~900 tokens: enough for Haiku 5.5 (512), not for Sonnet 4.6 (1024).
        client = FakeClient(message("ok"))
        self.run_with(client, {"prompt": "p", "system": "rules " * 600, "model": "claude-sonnet-4-6"})
        self.assertIsInstance(client.calls[0]["system"], str)


class TestValidate(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(ai.validate({"name": "x", "type": "ai", "prompt": "Hi {{name}}"}, ctx()), [])

    def test_missing_key(self):
        problems = ai.validate({"prompt": "p"}, Context(pricing=PRICING, env={}))
        self.assertTrue(any("ANTHROPIC_API_KEY" in p for p in problems))
        problems = ai.validate({"prompt": "p", "provider": "openai"}, ctx())
        self.assertTrue(any("OPENAI_API_KEY" in p for p in problems))

    def test_unknown_price(self):
        problems = ai.validate({"prompt": "p", "model": "claude-mystery-9"}, ctx())
        self.assertTrue(any("pricing.toml" in p and "claude-mystery-9" in p for p in problems))

    def test_other_problems(self):
        problems = ai.validate({"prompt": "", "fields": "signal", "temperature": 0,
                                "max_tokens": 0, "colour": "red"}, ctx())
        text = " | ".join(problems)
        for needle in ("prompt", "fields", "temperature", "max_tokens", "colour"):
            self.assertIn(needle, text)

    def test_key_never_in_problems(self):
        problems = ai.validate({"prompt": "p", "model": "nope"}, ctx())
        self.assertNotIn(KEY, " ".join(problems))


class TestEstimate(unittest.TestCase):
    def test_formula(self):
        cfg = {"prompt": "x" * 300, "system": "y" * 300, "max_tokens": 100}
        per_row = ((600 / 3 + 1000) * 0.10 + 100 * 0.50) / 1e6
        self.assertAlmostEqual(ai.estimate(cfg, 1000, ctx()), per_row * 1000)

    def test_unknown_price_is_zero(self):
        self.assertEqual(ai.estimate({"prompt": "p", "model": "nope"}, 10, ctx()), 0.0)


class TestShippedPricing(unittest.TestCase):
    def test_pricing_toml_covers_defaults(self):
        path = Path(ai.__file__).resolve().parent.parent / "pricing.toml"
        models = tomllib.loads(path.read_text())["models"]
        for model in ai.DEFAULT_MODELS.values():
            self.assertIn(model, models)
        for model, price in models.items():
            self.assertIn("input", price, model)
            self.assertIn("output", price, model)

    def test_doc_lists_keys(self):
        for key in ai.CONFIG_KEYS:
            self.assertIn(key, ai.DOC)


if __name__ == "__main__":
    unittest.main()


def web_message(text, stop="end_turn", searches=1, inp=20000, out=150):
    content = [SimpleNamespace(type="text", text="Let me look at their site."),
               SimpleNamespace(type="server_tool_use", name="web_fetch", input={"url": "acme.com"}),
               SimpleNamespace(type="web_fetch_tool_result", content={}),
               SimpleNamespace(type="text", text=text)]
    return SimpleNamespace(content=content, stop_reason=stop,
                           usage=SimpleNamespace(input_tokens=inp, output_tokens=out, cache_read_input_tokens=0,
                                                 cache_creation_input_tokens=0,
                                                 server_tool_use=SimpleNamespace(web_search_requests=searches)),
                           to_dict=lambda: {"content": [{"type": "text", "text": "partial"}]})


class TestWebFallback(AiTestCase):
    CFG = {"prompt": "Who buys from them?\n\nWebsite text:\n", "web": "fallback",
           "web_when_empty": "", "web_url": "acme.com"}

    def test_an_unread_site_sends_the_web_tools_and_reads_only_the_answer(self):
        client = FakeClient(web_message("The page was clear, so no more reading.\nANSWER:\nCredit unions buy it."))
        r = self.run_with(client, dict(self.CFG))
        self.assertEqual((r.status, r.value), (OK, "Credit unions buy it."))
        sent = client.calls[0]
        self.assertEqual([t["name"] for t in sent["tools"]], ["web_search", "web_fetch"])
        self.assertIn("Start at acme.com", sent["messages"][0]["content"])
        self.assertEqual(sent["max_tokens"], 300 + ai.WEB_EXTRA_TOKENS)
        # 20,000 in and 150 out on Haiku 5.5, plus one search.
        self.assertAlmostEqual(r.cost_usd, (20000 * 0.10 + 150 * 0.50) / 1e6 + 0.01)
        self.assertEqual((r.meta["web"], r.meta["web_searches"]), (True, 1))
        self.assertFalse(ai.batchable({**self.CFG}))

    def test_a_read_site_does_not_touch_the_web(self):
        client = FakeClient(message("Banks."))
        r = self.run_with(client, {**self.CFG, "web_when_empty": "Acme sells core banking software."})
        self.assertEqual(r.value, "Banks.")
        self.assertNotIn("tools", client.calls[0])
        self.assertTrue(ai.batchable({**self.CFG, "web_when_empty": "text"}))

    def test_a_paused_turn_is_carried_on(self):
        client = FakeClient(web_message("", stop="pause_turn", searches=2), web_message("Hospitals.", searches=1))
        r = self.run_with(client, dict(self.CFG))
        self.assertEqual(r.value, "Hospitals.")
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[1]["messages"][-1], {"role": "assistant", "content": [{"type": "text", "text": "partial"}]})
        self.assertEqual(r.meta["web_searches"], 3)

    def test_web_is_checked(self):
        self.assertTrue(ai.validate({"prompt": "x", "web": "fallback"}, ctx()))  # no web_when_empty
        self.assertTrue(ai.validate({"prompt": "x", "web": "sometimes"}, ctx()))
        self.assertEqual(ai.validate({**self.CFG}, ctx()), [])
