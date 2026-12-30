"""Offline checks for graph topology and validation. No model execution."""
import json
from pathlib import Path
import unittest

from gpu.wan_lora_workflow import make_graph, validate_graph

ARGS = dict(image="beach.png", high_model="high.safetensors", low_model="low.safetensors",
            high_lora="high_adapter.safetensors", low_lora="low_adapter.safetensors",
            text_encoder="text.safetensors", vae="vae.safetensors")


class Workflow(unittest.TestCase):
    def test_checked_in_template_sampling_values(self):
        path = Path(__file__).parent / "gpu/workflows/wan/video_wan2_2_14B_i2v.json"
        ui = json.loads(path.read_text(encoding="utf-8"))
        subgraph = ui["definitions"]["subgraphs"][0]
        nodes = {node["id"]: node for node in subgraph["nodes"]}
        graph = make_graph(**ARGS)
        # The UI template switches to these values when turbo mode is false.
        self.assertEqual(nodes[128]["widgets_values"][0], graph["86"]["inputs"]["steps"])
        self.assertEqual(nodes[127]["widgets_values"][0], graph["86"]["inputs"]["end_at_step"])
        self.assertEqual(nodes[126]["widgets_values"][0], graph["86"]["inputs"]["cfg"])
        self.assertAlmostEqual(nodes[104]["widgets_values"][0], graph["104"]["inputs"]["shift"])
        links = {(v["origin_id"], v["target_id"]) for v in subgraph["links"]}
        for edge in ((95, 101), (96, 102), (104, 86), (103, 85), (86, 85), (85, 87), (87, 94)):
            self.assertIn(edge, links)

    def test_experts_and_sampler_sequence(self):
        graph = make_graph(**ARGS)
        self.assertTrue(validate_graph(graph))
        self.assertEqual(graph["101"]["inputs"]["lora_name"], "high_adapter.safetensors")
        self.assertEqual(graph["102"]["inputs"]["lora_name"], "low_adapter.safetensors")
        self.assertEqual(graph["86"]["inputs"]["end_at_step"], 10)
        self.assertEqual(graph["85"]["inputs"]["start_at_step"], 10)
        self.assertEqual(graph["85"]["inputs"]["end_at_step"], 20)

    def test_lightning_matches_checked_in_template_switch_values(self):
        path = Path(__file__).parent / "gpu/workflows/wan/video_wan2_2_14B_i2v.json"
        ui = json.loads(path.read_text(encoding="utf-8"))
        nodes = {node["id"]: node for node in ui["definitions"]["subgraphs"][0]["nodes"]}
        graph = make_graph(**ARGS, mode="lightning")
        high, low = graph["86"]["inputs"], graph["85"]["inputs"]
        self.assertEqual(high["steps"], nodes[118]["widgets_values"][0])
        self.assertEqual(high["cfg"], nodes[122]["widgets_values"][0])
        self.assertEqual(high["end_at_step"], nodes[124]["widgets_values"][0])
        self.assertEqual(low["steps"], high["steps"])
        self.assertEqual(low["cfg"], high["cfg"])
        self.assertEqual(low["start_at_step"], high["end_at_step"])
        self.assertEqual(low["end_at_step"], high["steps"])
        self.assertEqual(high["sampler_name"], "euler")
        self.assertEqual(high["scheduler"], "simple")
        self.assertAlmostEqual(graph["101"]["inputs"]["strength_model"], nodes[101]["widgets_values"][1])
        self.assertAlmostEqual(graph["102"]["inputs"]["strength_model"], nodes[102]["widgets_values"][1])

    def test_lightning_adapter_rejected_in_standard_mode(self):
        args = dict(ARGS, high_lora="wan2.2_i2v_lightx2v_4steps_lora_v1_high_noise.safetensors")
        with self.assertRaises(ValueError):
            make_graph(**args)
        self.assertEqual(make_graph(**args, mode="lightning")["86"]["inputs"]["steps"], 4)
        with self.assertRaises(ValueError):
            make_graph(**dict(ARGS, mode="turbo"))

    def test_broken_model_chain_and_output_are_rejected(self):
        graph = make_graph(**ARGS)
        graph["103"]["inputs"]["model"] = ["101", 0]
        with self.assertRaises(ValueError):
            validate_graph(graph)
        graph = make_graph(**ARGS)
        graph["108"]["inputs"]["video"] = ["87", 0]
        with self.assertRaises(ValueError):
            validate_graph(graph)

    def test_invalid_fields(self):
        for values in ({"high_lora": "../x.safetensors"}, {"frames": 32}, {"width": 641},
                       {"strength_high": 0}, {"strength_low": float("nan")}, {"seed": True}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                make_graph(**dict(ARGS, **values))


if __name__ == "__main__":
    unittest.main()
