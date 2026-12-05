#!/usr/bin/env python3
"""Tests for qwen4_geometry.py against the REAL Qwen4-35B-A3B config.

Fixture: fixtures/qwen4-35b-a3b-config.json — the text_config of
Duckets' Qwen4-35B-A3B-MLX-mxfp4 build (Mac, read 2026-12-04), with the
per-tensor quantization block stripped. Every expected value below is
from that config, not from secondary write-ups — two of them
(linear_num_value_heads=32, ple_layer_ids=[2]) contradict the summaries
we had, which is exactly why this test exists.

Run: python3 -m unittest test_qwen4_geometry -v   (from scripts/)
"""

import json
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qwen4_geometry as qg

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "fixtures", "qwen4-35b-a3b-config.json")


def load():
    with open(FIXTURE) as f:
        return json.load(f)


class TestRealQwen4Config(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.geom = qg.parse_qwen4_geometry(load())

    def test_core_header_fields(self):
        g = self.geom
        self.assertEqual(g["asmbin_version"], 4)
        self.assertEqual(g["dim"], 2048)
        self.assertEqual(g["n_layers"], 40)
        self.assertEqual(g["n_heads"], 16)
        self.assertEqual(g["n_kv_heads"], 2)
        self.assertEqual(g["head_dim"], 256)
        self.assertEqual(g["vocab_size"], 248320)
        self.assertEqual(g["max_seq_len"], 1048576)
        self.assertEqual(g["rms_eps"], 1e-06)
        self.assertEqual(g["rope_theta"], 10000000)

    def test_layer_pattern_3_to_1(self):
        g = self.geom
        self.assertEqual(g["n_linear_layers"], 30)
        self.assertEqual(g["n_full_layers"], 10)
        self.assertEqual(g["full_attention_interval"], 4)
        # bits set = linear layers: all except 3,7,11,...,39
        expect = 0
        for i in range(40):
            if (i + 1) % 4 != 0:
                expect |= 1 << i
        self.assertEqual(g["layer_type_mask"], expect)

    def test_linear_attention_dims(self):
        g = self.geom
        self.assertEqual(g["n_lin_k_heads"], 16)
        self.assertEqual(g["n_lin_v_heads"], 32)  # NOT 16 — real config
        self.assertEqual(g["lin_k_dim"], 128)
        self.assertEqual(g["lin_v_dim"], 128)
        self.assertEqual(g["conv_k"], 4)
        self.assertEqual(g["rot_dim"], 64)  # 256 * 0.25

    def test_untied_lm_head_slot(self):
        g = self.geom
        self.assertFalse(g["tied_embeddings"])
        self.assertFalse(g["flags"] & qg.HDR_FLAG_TIED_EMB)
        self.assertIn("112", g["lm_head_slot"])
        self.assertTrue(any("untied" in w for w in g["warnings"]))

    def test_moe_ple_mtp_extensions(self):
        g = self.geom
        self.assertEqual(g["moe"]["num_experts"], 256)
        self.assertEqual(g["moe"]["num_experts_per_tok"], 8)
        self.assertEqual(g["moe"]["moe_intermediate_size"], 512)
        self.assertEqual(g["moe"]["shared_expert_intermediate_size"], 512)
        self.assertEqual(g["ple"]["ple_layer_ids"], [2])
        self.assertEqual(g["ple"]["ngram_size"], 3)
        self.assertEqual(g["ple"]["ngram_vocab_size_base"], 10000000)
        self.assertEqual(g["mtp"]["mtp_num_hidden_layers"], 1)
        self.assertEqual(g["hyper_connections"]["hc_count"], 4)
        self.assertEqual(g["sparse_attention_indexer"]["indexer_budget"],
                         2048)

    def test_derived_deltanet_state(self):
        d = self.geom["derived"]
        # 32 v-heads x [128 x 128] per linear layer
        self.assertEqual(d["deltanet_state_elems_per_linear_layer"],
                         32 * 128 * 128)
        self.assertAlmostEqual(
            d["deltanet_state_mib_bf16_all_linear_layers"],
            32 * 128 * 128 * 2 * 30 / 2**20)
        self.assertAlmostEqual(d["active_expert_fraction"], 8 / 256)

    def test_header_bytes_preview(self):
        buf = qg.header_bytes_preview(self.geom)
        self.assertEqual(len(buf), 256)
        self.assertEqual(buf[0:4], b"ASML")
        self.assertEqual(struct.unpack_from("<I", buf, 4)[0], 4)
        self.assertEqual(struct.unpack_from("<I", buf, 8)[0], 2048)
        self.assertEqual(struct.unpack_from("<I", buf, 16)[0], 40)
        self.assertEqual(struct.unpack_from("<Q", buf, 136)[0],
                         self.geom["layer_type_mask"])
        self.assertEqual(struct.unpack_from("<I", buf, 148)[0], 32)

    def test_cpu_arch_defaults_to_x86(self):
        # The port target (Duckets' direction, 2026-12-04): an x86 CPU
        # compiled into Qwen4's weights — not the RV32IMA machine.
        g = self.geom
        self.assertEqual(g["cpu_arch"]["name"], "x86")
        self.assertEqual(g["cpu_arch"]["code"], qg.CPU_ARCH_X86)
        self.assertEqual(g["cpu_arch"]["header_offset"],
                         qg.HDR_OFF_CPU_ARCH)
        self.assertIn("x86-32", g["cpu_arch"]["subset"])
        buf = qg.header_bytes_preview(g)
        self.assertEqual(
            struct.unpack_from("<I", buf, qg.HDR_OFF_CPU_ARCH)[0],
            qg.CPU_ARCH_X86)

    def test_cpu_arch_rv32ima_still_expressible(self):
        g = qg.parse_qwen4_geometry(load(), cpu_arch="rv32ima")
        self.assertEqual(g["cpu_arch"]["code"], qg.CPU_ARCH_RV32IMA)
        self.assertIsNone(g["cpu_arch"]["subset"])
        buf = qg.header_bytes_preview(g)
        self.assertEqual(
            struct.unpack_from("<I", buf, qg.HDR_OFF_CPU_ARCH)[0],
            qg.CPU_ARCH_RV32IMA)

    def test_cpu_arch_rejects_unknown(self):
        with self.assertRaises(ValueError):
            qg.parse_qwen4_geometry(load(), cpu_arch="arm64")


class TestRejections(unittest.TestCase):
    def test_not_qwen4(self):
        with self.assertRaises(ValueError):
            qg.parse_qwen4_geometry({"model_type": "qwen3",
                                     "text_config": {}})

    def test_layer_types_length_mismatch(self):
        cfg = load()
        cfg["text_config"]["layer_types"] = \
            cfg["text_config"]["layer_types"][:-1]
        with self.assertRaises(ValueError):
            qg.parse_qwen4_geometry(cfg)

    def test_interval_contradiction(self):
        cfg = load()
        cfg["text_config"]["layer_types"][0] = "full_attention"
        with self.assertRaises(ValueError):
            qg.parse_qwen4_geometry(cfg)

    def test_bare_text_config_accepted(self):
        cfg = load()["text_config"]
        cfg["model_type"] = "qwen4_moe_text"
        g = qg.parse_qwen4_geometry(cfg)
        self.assertEqual(g["n_layers"], 40)


if __name__ == "__main__":
    unittest.main()
