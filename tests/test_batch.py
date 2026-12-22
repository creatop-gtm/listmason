"""Half-price batch runs: a column with batch = true sends a full run's uncached
cells to Anthropic's Message Batches API in one go. No network: the client is faked."""

from __future__ import annotations

import json
import threading
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from listmason import cache as cache_mod, spec as specs
from listmason.columns import ai
from listmason.columns.base import ERROR, OK, Result
from tests.test_ai import AiTestCase, FakeClient, ctx, message
from tests.test_core import Workspace


def item(custom_id, result):
    return SimpleNamespace(custom_id=custom_id, result=result)


def ok(msg):
    return SimpleNamespace(type="succeeded", message=msg)


class FakeBatches:
    """messages.batches: create, retrieve (ended on the second look), results."""

    def __init__(self, answer):
        self.answer = answer  # custom_id, params -> a result item's .result
        self.created: list[list[dict]] = []
        self.looks = 0

    def create(self, requests):
        self.created.append(requests)
        return SimpleNamespace(id=f"msgbatch_{len(self.created)}", processing_status="in_progress")

    def retrieve(self, batch_id):
        self.looks += 1
        counts = SimpleNamespace(succeeded=1, errored=0, canceled=0, expired=0)
        return SimpleNamespace(id=batch_id, processing_status="ended" if self.looks >= 2 else "in_progress",
                               request_counts=counts)

    def results(self, batch_id):
        requests = self.created[int(batch_id.split("_")[1]) - 1]
        return [item(r["custom_id"], self.answer(r["custom_id"], r["params"])) for r in reversed(requests)]


class RunMany(AiTestCase):
    def setUp(self):
        super().setUp()
        for name, value in (("BATCH_POLL_FIRST", 0.0), ("BATCH_POLL_MAX", 0.0)):
            patcher = mock.patch.object(ai, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        # The ledger of batches sent lives in a folder of its own, never the person's.
        import tempfile
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.ledger = Path(home.name) / "batches.json"
        patcher = mock.patch.object(ai, "_ledger_path", return_value=self.ledger)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_batch_left_waiting_is_picked_up_not_sent_twice(self):
        client = FakeClient()
        batches = FakeBatches(lambda custom_id, params: ok(message(params["messages"][0]["content"].upper(), inp=1000, out=200)))
        client.messages.batches = batches
        cfgs = [{"prompt": "acme", "batch": True}, {"prompt": "beta", "batch": True}]
        # The first run stops waiting before the batch ends, as a closed terminal would.
        batches.looks = -10**9
        with mock.patch.object(ai, "_make_client", return_value=client), mock.patch.object(ai, "BATCH_GIVE_UP", -1):
            first = ai.run_many(cfgs, ctx())
        self.assertTrue(all(r.status == ERROR for r in first))
        self.assertEqual(len(batches.created), 1)
        self.assertEqual(len(json.loads(self.ledger.read_text())), 1)   # written down the moment it was accepted
        # The next run for the same cells reads that batch. Nothing is sent again.
        batches.looks = 5
        said = []
        with mock.patch.object(ai, "_make_client", return_value=client):
            second = ai.run_many(cfgs, ctx(), say=said.append)
        self.assertEqual(len(batches.created), 1)
        self.assertEqual([(r.status, r.value) for r in second], [(OK, "ACME"), (OK, "BETA")])
        self.assertTrue(any("picked up" in line for line in said))
        self.assertEqual(json.loads(self.ledger.read_text()), {})       # read, so crossed off

    def test_other_cells_send_their_own_batch(self):
        client = FakeClient()
        batches = FakeBatches(lambda custom_id, params: ok(message("x", inp=10, out=10)))
        client.messages.batches = batches
        with mock.patch.object(ai, "_make_client", return_value=client):
            ai.run_many([{"prompt": "one", "batch": True}], ctx())
            batches.looks = 0
            ai.run_many([{"prompt": "two", "batch": True}], ctx())
        self.assertEqual(len(batches.created), 2)
        self.assertEqual(json.loads(self.ledger.read_text()), {})

    def test_cells_come_back_in_order_at_half_price(self):
        def answer(custom_id, params):
            prompt = params["messages"][0]["content"]
            if "broken" in prompt:
                return SimpleNamespace(type="errored", error=SimpleNamespace(
                    error=SimpleNamespace(type="api_error", message="overloaded")))
            if "thinks" in prompt:
                return ok(message("", stop="max_tokens", inp=1000, out=300))
            return ok(message(prompt.upper(), inp=1000, out=200))

        client = FakeClient(message("SECOND TRY", inp=1000, out=200))  # for the cell that ran out
        client.messages.batches = FakeBatches(answer)
        cfgs = [{"prompt": "acme", "batch": True}, {"prompt": "broken", "batch": True},
                {"prompt": "   ", "batch": True}, {"prompt": "thinks hard", "batch": True},
                {"prompt": "beta", "fields": ["sells"], "batch": True}]
        with mock.patch.object(ai, "_make_client", return_value=client):
            out = ai.run_many(cfgs, ctx())

        sent = client.messages.batches.created[0]
        self.assertEqual([r["custom_id"] for r in sent], ["c0", "c1", "c3", "c4"])  # the empty prompt is not sent
        self.assertNotIn("extra_body", sent[0]["params"])
        self.assertEqual(sent[0]["params"]["output_config"]["effort"], "low")
        self.assertNotIn("batch", sent[0]["params"])

        self.assertEqual((out[0].status, out[0].value), (OK, "ACME"))
        self.assertAlmostEqual(out[0].cost_usd, 0.0002 / 2)  # half of 1000 in + 200 out on Haiku 5.5
        self.assertEqual(out[0].meta["batch"], "msgbatch_1")
        self.assertEqual((out[1].status, out[1].retryable), (ERROR, True))
        self.assertIn("overloaded", out[1].error)
        self.assertEqual(out[2].status, "skipped")
        self.assertEqual((out[3].status, out[3].value), (OK, "SECOND TRY"))  # asked again the ordinary way
        self.assertEqual(out[3].meta["batch_first_try"], "msgbatch_1")
        self.assertAlmostEqual(out[3].cost_usd, (1000 * 0.1 + 300 * 0.5) / 1e6 / 2 + 0.0002)
        self.assertEqual(out[4].status, ERROR)  # "BETA" is no JSON object for the field
        self.assertNoKey(out[1])

    def test_a_batch_that_is_refused_fails_its_cells(self):
        client = FakeClient()
        client.messages.batches = SimpleNamespace(create=mock.Mock(side_effect=RuntimeError("no")))
        with mock.patch.object(ai, "_make_client", return_value=client):
            out = ai.run_many([{"prompt": "a"}, {"prompt": "b"}], ctx())
        self.assertTrue(all(r.status == ERROR and "not accepted" in r.error for r in out))

    def test_batch_is_checked_in_the_spec(self):
        self.assertIn("batch must be true or false", ai.validate({"prompt": "x", "batch": "yes"}, ctx()))
        self.assertTrue(any("anthropic" in p for p in ai.validate(
            {"prompt": "x", "provider": "openai", "batch": True}, ctx(OPENAI_API_KEY="k"))))
        self.assertEqual(ai.validate({"prompt": "x", "batch": True}, ctx()), [])


SPEC = """
name = "job"
[budget]
max_usd = {cap}
[[column]]
name = "loud"
type = "fake"
text = "{{{{company_name}}}}"
{batch}
"""


def batching_type(cost=0.01):
    """A fake column type that also takes cells in a batch, at half price."""
    lock = threading.Lock()
    single, batches = [], []

    def run(cfg, ctx):
        with lock:
            single.append(cfg)
        return Result.ok(cfg["text"].upper(), source="fake", cost_usd=cost)

    def run_many(cfgs, ctx, say=None):
        batches.append(cfgs)
        return [Result.ok(c["text"].upper(), source="fake", cost_usd=cost / 2, meta={"batch": "b1"}) for c in cfgs]

    return types.SimpleNamespace(
        TYPE="fake", DOC="", DEFAULT_WORKERS=2, BATCH_MIN=3, BATCH_DISCOUNT=0.5,
        validate=lambda cfg, ctx: [], estimate=lambda cfg, n, ctx: cost * n,
        run=run, run_many=run_many, single=single, batches=batches)


class Runner(Workspace):
    def test_samples_run_at_once_and_full_runs_batch_what_is_not_cached(self):
        module = batching_type()
        cache = self.cache("cache.sqlite")
        spec = SPEC.format(cap=1.0, batch="batch = true")
        sample = self.run_spec(spec, module, mode="sample", cache=cache, sample_rows=4)
        self.assertEqual((len(module.single), module.batches), (4, []))
        # The projection is at the batch price a full run pays.
        self.assertAlmostEqual(sample["projected_full_cost_usd"], 0.01 / 2 * 10)

        full = self.run_spec(spec, module, mode="run", cache=cache)
        self.assertEqual(len(module.batches), 1)
        self.assertEqual(len(module.batches[0]), 6)  # 10 rows, 4 from the sample's cache
        self.assertEqual(len(module.single), 4)
        self.assertEqual(full["columns"][0]["ok"], 10)
        self.assertAlmostEqual(full["cost_usd"], 6 * 0.005)

    def test_too_few_cells_or_too_close_to_the_cap_run_cell_by_cell(self):
        module = batching_type()
        self.run_spec(SPEC.format(cap=1.0, batch="batch = true"), module, csv_path=self.list_of(2))
        self.assertEqual((module.batches, len(module.single)), ([], 2))  # under BATCH_MIN

        module = batching_type()
        full = self.run_spec(SPEC.format(cap=0.03, batch="batch = true"), module)
        self.assertEqual(module.batches, [])  # the upper bound ($0.05) could pass the $0.03 cap
        self.assertEqual(full["status"], "stopped_at_cost_cap")

    def test_cells_that_cannot_be_batched_run_on_their_own(self):
        module = batching_type()
        module.batchable = lambda cfg: not cfg["text"].endswith(("1", "2"))  # Company 1 and Company 2
        full = self.run_spec(SPEC.format(cap=1.0, batch="batch = true"), module)
        self.assertEqual(len(module.batches[0]), 8)
        self.assertEqual(sorted(c["text"] for c in module.single), ["Company 1", "Company 2"])
        self.assertEqual(full["columns"][0]["ok"], 10)

    def test_turning_batch_on_keeps_the_hash_and_the_cache(self):
        plain = specs.load(self.write("a.toml", SPEC.format(cap=1.0, batch="")))
        batched = specs.load(self.write("b.toml", SPEC.format(cap=1.0, batch="batch = true")))
        self.assertEqual(plain.hash, batched.hash)
        cfg = {"text": "Acme"}
        self.assertEqual(cache_mod.cell_key("fake", cfg), cache_mod.cell_key("fake", {**cfg, "batch": True}))


if __name__ == "__main__":
    unittest.main()
