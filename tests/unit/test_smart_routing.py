import unittest
from unittest.mock import patch

from core import model_catalog, model_health, v1_gateway


SERVICES = [
    {"id": "flow2api", "name": "Flow2API", "port": 8009},
    {"id": "aistudio2api", "name": "AIStudio2API", "port": 2048},
    {"id": "muse2api", "name": "Muse2API", "port": 18610},
]


def _fake_listing(service_id, services, get_api_key, force_refresh=False):
    catalog = {
        "flow2api": [
            {"id": "gemini-nano-banana-3", "desc": "Flow banana 3"},
            {"id": "omni-1.2-flash", "desc": "Omni 1.2 flash video"},
        ],
        "aistudio2api": [
            {"id": "gemini-3.1-flash-image", "desc": "AIStudio flash image"},
            {"id": "gemini-4-neon", "desc": "Gemini 4 neon"},
        ],
        "muse2api": [
            {"id": "muse-image-2.0", "desc": "Muse image 2.0"},
        ],
    }
    models = [model_catalog.classify_model_meta(service_id, m["id"], m["desc"]) for m in catalog.get(service_id, [])]
    return {"ok": True, "models": models, "counts": {"all": len(models)}}


class SmartRoutingTests(unittest.TestCase):
    def setUp(self):
        v1_gateway.reset_stats()
        v1_gateway.invalidate_model_index()

    def tearDown(self):
        v1_gateway.reset_stats()
        v1_gateway.invalidate_model_index()

    def test_invalid_routing_strategy_raises_400(self):
        with self.assertRaises(v1_gateway.V1Error) as ctx:
            v1_gateway.normalize_routing_strategy("unknown_mode")
        self.assertEqual(ctx.exception.status, 400)

    def test_free_and_cost_strategies_prefer_free_quota_over_credits(self):
        with patch.object(model_catalog, "list_service_models", side_effect=_fake_listing), \
             patch.object(model_health, "read", return_value={}), \
             patch.object(model_health, "is_circuit_open", return_value=False):
            cands_bal = v1_gateway.resolve_model_candidates("auto/image-best", SERVICES, lambda _: "", strategy="balanced")
            self.assertEqual(cands_bal[0][0], "flow2api")

            cands_free = v1_gateway.resolve_model_candidates("auto/image-best", SERVICES, lambda _: "", strategy="free")
            self.assertIn(cands_free[0][0], ("aistudio2api", "muse2api"))
            self.assertEqual(cands_free[-1][0], "flow2api")

            cands_cost = v1_gateway.resolve_model_candidates("auto/image-best", SERVICES, lambda _: "", strategy="cost")
            self.assertIn(cands_cost[0][0], ("aistudio2api", "muse2api"))
            self.assertEqual(cands_cost[-1][0], "flow2api")

    def test_fast_strategy_uses_real_latency_metrics(self):
        v1_gateway.record_metric("POST /v1/images", "flow2api", "gemini-nano-banana-3", True, 200, 9000.0)
        v1_gateway.record_metric("POST /v1/images", "muse2api", "muse-image-2.0", True, 200, 1200.0)
        with patch.object(model_catalog, "list_service_models", side_effect=_fake_listing), \
             patch.object(model_health, "read", return_value={}), \
             patch.object(model_health, "is_circuit_open", return_value=False):
            cands = v1_gateway.resolve_model_candidates("auto/image-best", SERVICES, lambda _: "", strategy="fast")
            self.assertEqual((cands[0][0], cands[0][1]), ("muse2api", "muse-image-2.0"))

    def test_stable_strategy_prefers_higher_success_rate(self):
        v1_gateway.record_metric("POST /v1/images", "flow2api", "gemini-nano-banana-3", False, 502, 500.0)
        v1_gateway.record_metric("POST /v1/images", "aistudio2api", "gemini-3.1-flash-image", True, 200, 2000.0)
        with patch.object(model_catalog, "list_service_models", side_effect=_fake_listing), \
             patch.object(model_health, "read", return_value={}), \
             patch.object(model_health, "is_circuit_open", return_value=False):
            cands = v1_gateway.resolve_model_candidates("auto/image-best", SERVICES, lambda _: "", strategy="stable")
            self.assertEqual((cands[0][0], cands[0][1]), ("aistudio2api", "gemini-3.1-flash-image"))

    def test_quality_strategy_prefers_s_tier_over_a_tier(self):
        with patch.object(model_catalog, "list_service_models", side_effect=_fake_listing), \
             patch.object(model_health, "read", return_value={}), \
             patch.object(model_health, "is_circuit_open", return_value=False):
            cands = v1_gateway.resolve_model_candidates("auto/image-best", SERVICES, lambda _: "", strategy="quality")
            self.assertEqual(cands[0][2]["tier"], "S")

    def test_explain_model_route_and_capabilities_catalog(self):
        v1_gateway.record_metric("POST /v1/images", "aistudio2api", "gemini-3.1-flash-image", True, 200, 1500.0)
        with patch.object(model_catalog, "list_service_models", side_effect=_fake_listing), \
             patch.object(model_health, "read", return_value={}), \
             patch.object(model_health, "is_circuit_open", side_effect=lambda sid, mid: sid == "flow2api"):
            decision = v1_gateway.explain_model_route("auto/image-best", SERVICES, lambda _: "", strategy="free")
            self.assertEqual(decision["strategy"], "free")
            self.assertIn("避开 1 个熔断节点", decision["reason"])
            self.assertIn("aistudio2api/gemini-3.1-flash-image", decision["reason"])
            self.assertEqual(decision["selected"]["service"], "aistudio2api")

            cap = v1_gateway.get_capabilities_catalog(SERVICES, lambda _: "")
            self.assertEqual(len(cap["routing_strategies"]), 6)
            img = next(m for m in cap["models"] if m["id"] == "gemini-3.1-flash-image")
            self.assertEqual(img["cost_type"], "free_quota")
            self.assertIsNotNone(img["metrics"])
            self.assertEqual(img["metrics"]["success_rate"], 100.0)
            veo = next(m for m in cap["models"] if m["id"] == "omni-1.2-flash")
            self.assertTrue(veo["supported_params"]["supports_audio"])
