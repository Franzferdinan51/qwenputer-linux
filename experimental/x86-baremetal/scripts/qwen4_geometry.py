#!/usr/bin/env python3
"""Qwen4 (qwen4_moe) config -> .asmbin v4 header geometry.

First code step of the Qwen4 base port (branch `qwen4-base-port`; see
experimental/riscv/docs/qwen4-port.md). This tool does NOT export weights
and does NOT produce a runnable .asmbin. It parses a real Qwen4 config
(the full VL config with a `text_config`, or a bare text config) and
emits the model's geometry in the header terms our .asmbin readers
already use, so the exporter (M2) and the circuit work (M3+) plan
against verified numbers instead of prose.

Header-term conventions (shared/constants.inc, PATCHES.md P3):
  * Header version 4 is the current namespace. On v4, offset 112 is
    HDR_OFF_LM_HEAD and offset 120 is HDR_Q4_MASK. (On v3 those offsets
    meant LFM3 things; readers guard on the version first.)
  * Qwen4 is UNTIED (tie_word_embeddings=false), so a Qwen4 file needs
    the v4 lm_head slot: HDR_FLAG_TIED_EMB stays clear and
    HDR_OFF_LM_HEAD is meaningful. The v3 writer rejects untied configs;
    a Qwen4 exporter must not reuse that path unchanged.
  * In-weights CPU architecture (v4 extension proposed on this branch,
    B2): a compiled Qwenputer file hosts a CPU inside the weights, and
    the header must say which one. HDR_OFF_CPU_ARCH (offset 216, in the
    reserved tail after HDR_ARGMAX_LIMIT @212 and before the layer
    table @256) carries a u32 code: 0 = none (plain inference file),
    1 = rv32ima, 2 = x86. The port target is x86 (Duckets' direction,
    2026-12-04 — see the PORT doc's decision record); rv32ima remains
    expressible because the existing in-weights machine uses it.
  * layer_type_mask: u64, bit l = 1 -> layer l is NOT plain full
    attention (same "not type 0" convention as HDR_LAYER_TYPE_MASK).
    For Qwen4 the set bits are the Gated DeltaNet (linear_attention)
    layers.

Derived quantities the port cares about:
  * DeltaNet recurrent state per linear layer: the gated delta rule
    keeps, per value head, a [linear_key_head_dim x linear_value_head_dim]
    matrix. That state is the Qwenputer circuit's RAM substrate, so its
    size is a headline number here.
  * MoE footprint: experts are the bulk of the 35B; the circuit cannot
    live in "the FFN" the way the dense Qwen3.5 port used SwiGLU layers
    without answering the routing question (see PORT doc, unknowns).

Usage:
  python3 qwen4_geometry.py CONFIG.json [--json]
Exit status is non-zero on any config that is not a consistent
qwen4_moe config.
"""

import argparse
import json
import struct
import sys

ASMBIN_VERSION_V4 = 4
HDR_FLAG_TIED_EMB = 1
HDR_FLAG_QK_NORM = 2
HDR_FLAG_FP16_SCALES = 4

# In-weights CPU architecture (v4 extension, branch qwen4-base-port).
HDR_OFF_CPU_ARCH = 216
CPU_ARCH_NONE = 0
CPU_ARCH_RV32IMA = 1
CPU_ARCH_X86 = 2
CPU_ARCH_CODES = {"none": CPU_ARCH_NONE,
                  "rv32ima": CPU_ARCH_RV32IMA,
                  "x86": CPU_ARCH_X86}
CPU_ARCH_NAMES = {v: k for k, v in CPU_ARCH_CODES.items()}
DEFAULT_CPU_ARCH = "x86"  # the port target (PORT doc, decision record)

LAYER_LINEAR = "linear_attention"
LAYER_FULL = "full_attention"


def text_config_of(config):
    """Accept a full VL config or a bare text config; return text cfg."""
    if "text_config" in config:
        return config["text_config"]
    return config


def parse_qwen4_geometry(config, cpu_arch=DEFAULT_CPU_ARCH):
    """Return the geometry dict, or raise ValueError with the reason.

    cpu_arch names the in-weights CPU a compiled file would host
    ("x86" for this port, "rv32ima" for the existing machine's ISA,
    "none" for a plain inference file). It is a property of the
    compiled artifact, not of the base config, so it is a parameter.
    """
    if cpu_arch not in CPU_ARCH_CODES:
        raise ValueError(f"unknown cpu_arch {cpu_arch!r}; expected one "
                         f"of {sorted(CPU_ARCH_CODES)}")
    tc = text_config_of(config)
    mt = tc.get("model_type", "")
    if mt not in ("qwen4_moe_text", "qwen4_moe"):
        raise ValueError(f"not a Qwen4 config: text model_type={mt!r}")

    n_layers = tc["num_hidden_layers"]
    layer_types = tc.get("layer_types")
    if layer_types is None:
        interval = tc.get("full_attention_interval")
        if not interval:
            raise ValueError("config has neither layer_types nor "
                             "full_attention_interval")
        layer_types = [
            LAYER_FULL if (i + 1) % interval == 0 else LAYER_LINEAR
            for i in range(n_layers)
        ]
    if len(layer_types) != n_layers:
        raise ValueError(f"layer_types has {len(layer_types)} entries, "
                         f"num_hidden_layers={n_layers}")
    bad = set(layer_types) - {LAYER_LINEAR, LAYER_FULL}
    if bad:
        raise ValueError(f"unknown layer types: {sorted(bad)}")

    interval = tc.get("full_attention_interval")
    if interval:
        for i, t in enumerate(layer_types):
            want = LAYER_FULL if (i + 1) % interval == 0 else LAYER_LINEAR
            if t != want:
                raise ValueError(
                    f"layer {i} is {t} but full_attention_interval="
                    f"{interval} implies {want}")

    mask = 0
    for i, t in enumerate(layer_types):
        if t != LAYER_FULL:
            mask |= 1 << i
    n_linear = sum(1 for t in layer_types if t == LAYER_LINEAR)
    n_full = n_layers - n_linear

    head_dim = tc["head_dim"]
    partial = tc.get("partial_rotary_factor",
                     (tc.get("rope_parameters") or {}).get(
                         "partial_rotary_factor", 1.0))
    rot_dim = int(head_dim * partial)

    lin_k_heads = tc["linear_num_key_heads"]
    lin_v_heads = tc["linear_num_value_heads"]
    lin_k_dim = tc["linear_key_head_dim"]
    lin_v_dim = tc["linear_value_head_dim"]
    # Gated-delta-rule recurrent state, elements per linear layer:
    # one [k_dim x v_dim] matrix per value head.
    dn_state_elems = lin_v_heads * lin_k_dim * lin_v_dim

    tied = bool(tc.get("tie_word_embeddings",
                       config.get("tie_word_embeddings", True)))
    flags = HDR_FLAG_QK_NORM | HDR_FLAG_FP16_SCALES
    if tied:
        flags |= HDR_FLAG_TIED_EMB

    geom = {
        "format": "asmbin-header-geometry",
        "asmbin_version": ASMBIN_VERSION_V4,
        "model_type": mt,
        # --- core header fields (offsets per shared/constants.inc) ---
        "dim": tc["hidden_size"],                    # HDR_DIM          @8
        "hidden_dim_moe": tc["moe_intermediate_size"],  # per-expert FFN;
        # HDR_HIDDEN_DIM @12 has no single dense meaning for MoE; the
        # exporter (M2) must decide what lands there. Recorded, not faked.
        "n_layers": n_layers,                         # HDR_N_LAYERS     @16
        "n_heads": tc["num_attention_heads"],         # HDR_N_HEADS      @20
        "n_kv_heads": tc["num_key_value_heads"],      # HDR_N_KV_HEADS   @24
        "head_dim": head_dim,                         # HDR_HEAD_DIM     @28
        "vocab_size": tc["vocab_size"],               # HDR_VOCAB_SIZE   @32
        "max_seq_len": tc["max_position_embeddings"],  # HDR_MAX_SEQ_LEN @36
        "rms_eps": tc["rms_norm_eps"],                # HDR_RMS_EPS      @40
        "rope_theta": (tc.get("rope_parameters") or {}).get(
            "rope_theta", tc.get("rope_theta")),      # HDR_ROPE_THETA   @44
        "flags": flags,                               # HDR_FLAGS        @60
        "tied_embeddings": tied,
        # In-weights CPU hosted by a compiled file (v4 extension @216).
        "cpu_arch": {
            "code": CPU_ARCH_CODES[cpu_arch],         # HDR_OFF_CPU_ARCH
            "name": cpu_arch,
            "header_offset": HDR_OFF_CPU_ARCH,
            "subset": ("x86-32 core subset, staged S1/S2/S3 "
                       "(PORT doc, M2)") if cpu_arch == "x86" else None,
        },
        # v4: HDR_OFF_LM_HEAD @112 is a real slot because Qwen4 is untied.
        "lm_head_slot": "HDR_OFF_LM_HEAD@112 (v4)" if not tied else None,
        # --- hybrid linear-attention block (@128..) ---
        "off_layer_table": 256,                       # HDR_OFF_LAYER_TABLE
        "layer_type_mask": mask,                      # HDR_LAYER_TYPE_MASK
        "layer_type_mask_hex": hex(mask),
        "n_linear_layers": n_linear,
        "n_full_layers": n_full,
        "full_attention_interval": interval,
        "n_lin_k_heads": lin_k_heads,                 # HDR_N_LIN_K_HEADS
        "n_lin_v_heads": lin_v_heads,                 # HDR_N_LIN_V_HEADS
        "lin_k_dim": lin_k_dim,                       # HDR_LIN_K_DIM
        "lin_v_dim": lin_v_dim,                       # HDR_LIN_V_DIM
        "conv_k": tc["linear_conv_kernel_dim"],       # HDR_CONV_K
        "rot_dim": rot_dim,                           # HDR_ROT_DIM
        # --- Qwen4 extension geometry (no v4 header slots yet; M1/M2
        # decide where these land — recorded so nothing is silently
        # dropped) ---
        "moe": {
            "num_experts": tc["num_experts"],
            "num_experts_per_tok": tc["num_experts_per_tok"],
            "moe_intermediate_size": tc["moe_intermediate_size"],
            "shared_expert_intermediate_size":
                tc["shared_expert_intermediate_size"],
        },
        "ple": {
            "ple_layer_ids": tc.get("ple_layer_ids"),
            "ple_embed_dim": tc.get("ple_embed_dim"),
            "ngram_size": tc.get("ngram_size"),
            "ngram_vocab_size_base": tc.get("ngram_vocab_size_base"),
            "split_ngram_parts": tc.get("split_ngram_parts"),
            "heads_per_ngram": tc.get("heads_per_ngram"),
            "ple_conv_kernel_size": tc.get("ple_conv_kernel_size"),
        },
        "mtp": {
            "mtp_num_hidden_layers": tc.get("mtp_num_hidden_layers"),
            "mtp_layer_types": (tc.get("mtp") or {}).get("layer_types"),
        },
        "hyper_connections": {
            "hc_count": tc.get("hc_count"),
            "hc_lowrank": tc.get("hc_lowrank"),
        },
        "sparse_attention_indexer": {
            "indexer_n_heads": tc.get("indexer_n_heads"),
            "indexer_head_dim": tc.get("indexer_head_dim"),
            "indexer_kv_heads": tc.get("indexer_kv_heads"),
            "indexer_budget": tc.get("indexer_budget"),
            "indexer_compress_ratio": tc.get("indexer_compress_ratio"),
        },
        "output_gate_type": tc.get("output_gate_type"),
        # --- derived numbers the port plans against ---
        "derived": {
            "deltanet_state_elems_per_linear_layer": dn_state_elems,
            "deltanet_state_mib_bf16_per_linear_layer":
                dn_state_elems * 2 / 2**20,
            "deltanet_state_mib_bf16_all_linear_layers":
                dn_state_elems * 2 * n_linear / 2**20,
            "active_expert_fraction":
                tc["num_experts_per_tok"] / tc["num_experts"],
        },
        "warnings": _warnings(tc, tied, n_linear),
    }
    return geom


def _warnings(tc, tied, n_linear):
    w = []
    if not tied:
        w.append("untied embeddings: the v3 exporter rejects this; a "
                 "Qwen4 exporter must write a separate lm_head (v4 "
                 "HDR_OFF_LM_HEAD@112)")
    if tc.get("ple_layer_ids") is not None and n_linear:
        w.append(f"ple_layer_ids={tc['ple_layer_ids']}: the config "
                 "attaches PLE to specific layers only, while other "
                 "sources describe PLE as per-layer — resolve from the "
                 "checkpoint tensor names in M1, do not assume")
    if tc.get("hc_count"):
        w.append(f"hc_count={tc['hc_count']}: Hyper-Connections widen "
                 "the residual stream x4; neither the v3/v4 kernels nor "
                 "the q35 circuit compiler model this yet")
    if tc.get("indexer_n_heads"):
        w.append("full_attention layers are SPARSE (indexer selects KV); "
                 "they are not the dense full-attention layers of the "
                 "Qwen3.5 base")
    return w


def header_bytes_preview(geom):
    """Pack the fixed v4 header fields we can already fill (256 B).

    Offsets with no Qwen4 answer yet (tensor offsets, ht_mask, eos ids
    that must come from the tokenizer) stay zero — this is a geometry
    preview for planning/diffing, not a loadable header.
    """
    buf = bytearray(256)
    struct.pack_into("<4sI", buf, 0, b"ASML", geom["asmbin_version"])
    struct.pack_into("<I", buf, 8, geom["dim"])
    struct.pack_into("<I", buf, 16, geom["n_layers"])
    struct.pack_into("<I", buf, 20, geom["n_heads"])
    struct.pack_into("<I", buf, 24, geom["n_kv_heads"])
    struct.pack_into("<I", buf, 28, geom["head_dim"])
    struct.pack_into("<I", buf, 32, geom["vocab_size"])
    struct.pack_into("<I", buf, 36, min(geom["max_seq_len"], 2**32 - 1))
    struct.pack_into("<f", buf, 40, geom["rms_eps"])
    if geom["rope_theta"]:
        struct.pack_into("<f", buf, 44, float(geom["rope_theta"]))
    struct.pack_into("<I", buf, 60, geom["flags"])
    struct.pack_into("<Q", buf, 128, geom["off_layer_table"])
    struct.pack_into("<Q", buf, 136, geom["layer_type_mask"])
    struct.pack_into("<I", buf, 144, geom["n_lin_k_heads"])
    struct.pack_into("<I", buf, 148, geom["n_lin_v_heads"])
    struct.pack_into("<I", buf, 152, geom["lin_k_dim"])
    struct.pack_into("<I", buf, 156, geom["lin_v_dim"])
    struct.pack_into("<I", buf, 160, geom["conv_k"])
    struct.pack_into("<I", buf, 164, geom["rot_dim"])
    struct.pack_into("<I", buf, HDR_OFF_CPU_ARCH, geom["cpu_arch"]["code"])
    return bytes(buf)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("config", help="Qwen4 config.json (full or text-only)")
    ap.add_argument("--json", action="store_true",
                    help="print only the geometry JSON")
    args = ap.parse_args(argv)
    with open(args.config) as f:
        config = json.load(f)
    try:
        geom = parse_qwen4_geometry(config)
    except (ValueError, KeyError) as e:
        print(f"qwen4_geometry: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(geom, indent=1))
        return 0
    print(f"Qwen4 geometry (asmbin v{geom['asmbin_version']} header terms)")
    for k in ("dim", "n_layers", "n_heads", "n_kv_heads", "head_dim",
              "vocab_size", "max_seq_len", "flags", "tied_embeddings",
              "lm_head_slot", "layer_type_mask_hex", "n_linear_layers",
              "n_full_layers", "n_lin_k_heads", "n_lin_v_heads",
              "lin_k_dim", "lin_v_dim", "conv_k", "rot_dim"):
        print(f"  {k:18s} {geom[k]}")
    print(f"  {'cpu_arch':18s} {geom['cpu_arch']['name']} "
          f"(code {geom['cpu_arch']['code']} @ "
          f"{geom['cpu_arch']['header_offset']})")
    d = geom["derived"]
    print(f"  deltanet state   {d['deltanet_state_elems_per_linear_layer']}"
          f" elems/layer, {d['deltanet_state_mib_bf16_all_linear_layers']}"
          " MiB bf16 across linear layers")
    print(f"  experts          {geom['moe']['num_experts']} routed, "
          f"{geom['moe']['num_experts_per_tok']}/tok")
    for w in geom["warnings"]:
        print(f"  WARNING: {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
