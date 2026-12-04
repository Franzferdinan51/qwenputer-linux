# Porting Qwenputer to the Qwen4 base (Qwen4-35B-A3B)

**Status:** branch `qwen4-base-port`, created from main `49a0baa`,
pushed to Franzferdinan51/qwenputer-linux and verified by ls-remote:
content head `2c7c975` (M1 code `a29e533` + this doc; the status-line
update commit is its child). This branch is never merged to main
without Duckets' word; it is the working tree for the port.

**Config source for every number in this doc:** the `text_config` of
Duckets' own Qwen4-35B-A3B build —
`/Volumes/Sabrent/lmstudio-models/duckets/Qwen4-35B-A3B-MLX-mxfp4/config.json`
on the Mac (read 2026-12-04), archived trimmed as
`experimental/x86-baremetal/scripts/fixtures/qwen4-35b-a3b-config.json`.
Two values in it contradict the summaries we had been quoting
(`linear_num_value_heads` is **32**, not 16; `ple_layer_ids` is **[2]**,
not "every layer"). Trust the config, not the summaries.

## The one-paragraph verdict

The port is **plausible but not a re-skin**. The load-bearing mechanism
survives: Qwen4 still has Gated DeltaNet layers, and its recurrent
state — the substrate the Qwenputer circuit uses as RAM — is *bigger*
per layer than in either current base. But three things around it
changed at once: the FFN became routed MoE (the dense SwiGLU the
circuit compiler also builds on is gone), the residual stream is
widened ×4 by Hyper-Connections, and the full-attention layers became
sparse-indexed. Any one of those is a project; the port is all three,
plus a 9× scale jump. The honest unknowns are flagged as unknowns
below; nothing in this doc is a promise that the compiled computer
runs at usable speed on hardware we own.

## Layer-by-layer mapping

Current bases: the in-weights (RISC-V) track sits in Qwen3.5-4B
(hidden 3968, 32 layers, dense); the x86 .asmbin track's hybrid base is
Qwen3.5-2B (hidden 2048, 24 layers, dense, geometry in
`scripts/ASMBIN_V3.md`). Qwen4 numbers are from the config above.

| aspect | Qwen3.5-2B (x86 v3) | Qwen3.5-4B (RV track) | Qwen4-35B-A3B |
|---|---|---|---|
| hidden size | 2048 | 3968 | 2048 |
| layers | 24 | 32 | 40 |
| pattern | 3 DeltaNet : 1 full attn | same family pattern | 3 DeltaNet : 1 full attn (`full_attention_interval=4`) |
| layer_type_mask | `0x777777` | — (HF merge, no .asmbin) | `0x7777777777` (computed by `qwen4_geometry.py`, test-verified) |
| DeltaNet k heads / dim | 16 / 128 | (q35 compiler target) | 16 / 128 |
| DeltaNet v heads / dim | 16 / 128 | | **32 / 128** |
| DeltaNet state / layer | 16×128×128 = 262,144 el | | 32×128×128 = **524,288 el** (2× per layer) |
| DeltaNet state, all linear layers (bf16) | 18 layers ≈ 9 MiB | | 30 layers = **30 MiB** |
| conv kernel (DeltaNet) | 4 | | 4 |
| full-attn heads / kv heads / head_dim | 8 / 2 / 256 | | 16 / 2 / 256 |
| full-attn kind | dense, gated output | | **sparse** (indexer: 4 heads, head_dim 128, 1 kv head, budget 2048, compress 4), sigmoid output gate |
| rotary | partial 0.25 → rot_dim 64 | | partial 0.25 → rot_dim 64 (plus mrope sections in the VL config; text path uses default rope) |
| FFN | dense SwiGLU, intermediate 6144 | dense SwiGLU | **MoE: 256 routed experts, top-8, intermediate 512 each + shared expert 512** |
| residual stream | ×1 | ×1 | **Hyper-Connections hc_count=4** (lowrank 256) |
| vocab | 248,320 | 248,320 (+230,324 chip tokens appended in the RV merge) | 248,320 — same tokenizer family, same eos ids (248046/248044) |
| embeddings | tied (v3 writer *requires* tied) | | **untied** — separate lm_head (v4 header offset 112 exists for exactly this) |
| max positions | 4096 in exported file | | 1,048,576 native |
| extras | — | | PLE n-gram table; MTP head (1 full-attn layer, config `mtp`) |

### What each delta means for the circuit

- **DeltaNet state (the RAM):** the gated-delta-rule state per linear
  layer doubles (v heads 16→32) and there are 30 linear layers instead
  of 18. More state = more room for the compiled machine's memory and
  registers. This is the single most encouraging number in the port.
  *Unknown:* whether the q35 compiler's state layout (which dims it
  owns, tau/mu bookkeeping) maps onto Qwen4's DeltaNet block unchanged
  — Qwen4's block also feeds from a ×4 Hyper-Connections stream, so the
  state's *inputs* are not the same shape even if the state itself is.
- **MoE FFN (the hard part):** the RV circuit is compiled into
  DeltaNet **+ SwiGLU** layers. Qwen4 has no dense SwiGLU: per token,
  a router picks 8 of 256 experts (plus the always-on shared expert).
  A compiled circuit needs *deterministic* arithmetic; data-dependent
  routing is the opposite. Candidate placements, none yet proven:
  (a) circuit lives in DeltaNet layers + the **shared expert only**
  (always active, dense, 512-wide — narrow but deterministic);
  (b) pin/force routing for circuit-owned positions so the same
  experts always fire there (changes model behaviour at those
  positions; the RV bridge already "owns" its positions, so this is
  philosophically consistent — but the router is a learned matrix, and
  forcing it is surgery, not configuration);
  (c) compile the circuit across a *fixed subset* of experts treated
  as one wide dense FFN. **This is the port's central unknown.**
- **Hyper-Connections (hc_count=4):** the residual stream is 4
  parallel streams with learned mixing. Neither the x86 kernels nor
  the q35 circuit compiler model this. The exporter can carry the
  weights; *running* them needs new kernel/compiler work, or a
  finding that the mixing can be folded at export time. Unknown.
- **Sparse attention layers:** the 10 full-attention layers select KV
  via an indexer instead of attending densely. For the circuit this
  mostly matters if circuit state rides those layers (in the 2B/4B
  bases the circuit is DeltaNet-centred, so the hope is it doesn't).
  For plain inference in our x86 kernel it is new code regardless.
- **PLE:** config says `ple_layer_ids=[2]` — PLE attached at layer 2
  only in this build — while the upstream 00-engine material
  describes a per-layer n-gram table and ships it as a separate
  ~11 GiB GGUF. **Contradiction, unresolved:** M1 must settle it from
  the checkpoint's tensor names before any exporter work assumes
  either. Port stance until then: **bypass** PLE in the first compiled
  build (the base model's PLE input is an additive embedding-side
  signal; a circuit build can ship without it and accept the quality
  delta, exactly as the x86 QWEN4.md documents it as a separate file).
  Repurposing the n-gram table as circuit storage is a fun idea and
  nothing more — it is a learned embedding lookup, not writable RAM.
- **MTP head:** 1 extra full-attention layer (`mtp` block; blk.40 in
  the GGUF). **Bypass** for the port's first builds — it is a
  speculative-decoding draft head, irrelevant to hosting the circuit.
  Revisit only if a future milestone wants draft-speed chat on top of
  the compiled machine.
- **Untied embeddings:** the v3 exporter *rejects* untied configs.
  The v4 header already reserves the lm_head slot (offset 112) — one
  reason the port's geometry targets v4 (see the M1 tool). The RV
  merge's chip-token trick (appending special tokens) costs double on
  Qwen4: every appended token needs an embedding row **and** an
  lm_head row.

## What carries over unchanged

- **Guest Linux + rootfs + env scripts** (agentshell, ask, nb, calc
  wrappers): they talk to the machine through the bridge/console, not
  to the base model's weights. Base-agnostic by construction.
- **Agent framework** (qp_agent v3, scheduler, skills) and the
  **desktop WebUI + seat logic** shipped this week: the desktop's chat
  seat *already* prefers Qwen4 (49a0baa). The desktop is not the port;
  it's already waiting on the other side of it.
- **The .asmbin concept and the v4 header namespace** (PATCHES.md P3
  version-scoping), the descriptor-table pattern, Q8_0 encoding.
- **The tokenizer**: same 248,320 vocab and special-token ids.
- **Firmware and test harnesses**: the RISC-V ISA target doesn't
  change; calc.c, the serial regression pattern (16/16 + oracle), and
  the lockstep-checking discipline all carry.

## What must be redesigned

1. **Exporter** — new writer path: MoE tensor layout (256 experts ×
  40 layers), untied lm_head, PLE tensors (or their documented
  omission), MTP layer (or its documented omission), HC mixing
  weights, sparse-indexer weights. The v3 writer's uniform assumptions
  (dense FFN slots 4/5 per layer) do not survive contact with MoE.
2. **Kernel geometry** — 40 layers (mask still fits u64), MoE buffers
  in CTX, HC stream state, indexer state. On the x86 track this is
  shared-kernel work; on the RV track it's the HF-side merge target
  (`Qwen4MoeForConditionalGeneration` is a *VL* class — a text-only
  extraction step the 4B port never needed).
3. **Circuit placement** — the q35 compiler needs an answer to MoE
  (above) and to HC inputs. This is research, not plumbing.
4. **Merge/build tooling** — the 4B merge needed ~31 GB RAM and
  produced an 18.7 GB bf16 checkpoint. Qwen4 bf16 is ~70 GB of
  weights before the compiler touches anything.

## Size / scale reality

- Qwen4-35B-A3B: ~70 GB bf16, ~20 GB at MXFP4 (our Mac builds), plus
  ~11 GiB PLE GGUF if PLE is carried. Active compute is ~3.8B/token —
  the *serving* cost is 4B-class; the *storage and compile* cost is
  35B-class. Don't confuse the two.
- The Mac Studio (128 GB) can plausibly hold a 4-bit merge/build.
  A bf16 merge almost certainly does not fit alongside the compiler's
  working set. Plan the port at 4-bit (the x86 track's Q4 v4 header
  support is directly relevant) or on a bigger machine.
- Running the compiled result at speed is an open hardware question
  on this fleet: the x86 00-engine Qwen4 path is SM86-only (no such
  card here), the MLX route that serves our Qwen4 builds does not run
  custom-compiled circuit layers, and the RV track's executors are
  CUDA/Triton-shaped. **Unknown, stated plainly:** where a compiled
  Qwen4puter would actually execute. M3 is designed to answer a small
  version of this question before anyone builds the whole thing.

## Milestones

- **M1 — config/geometry (DONE on this branch, `a29e533`):**
  `scripts/qwen4_geometry.py` parses the real Qwen4 config and emits
  .asmbin v4 header geometry; 11/11 tests pass against the archived
  real config (`scripts/fixtures/qwen4-35b-a3b-config.json`),
  including the two values that contradicted our summaries
  (v heads 32; ple_layer_ids [2]). Header preview packs the fixed
  fields; mask `0x7777777777`.
- **M1b — settle the PLE contradiction:** enumerate PLE tensors in
  the actual checkpoint (Mac MLX build's safetensors index — read
  only) and record which layers truly carry PLE. Update this doc.
- **M2 — exporter skeleton:** extend the writer to emit a v4 file
  *skeleton* for Qwen4 (header + descriptor table + tokenizer +
  embedding + lm_head, no layer weights), verified by the existing
  reader-side checks; then one real DeltaNet layer's tensors, diffed
  against the checkpoint like `verify_export_qwen35.py` does for v3.
- **M3 — circuit smoke on ONE DeltaNet layer:** compile the smallest
  existing circuit primitive (a single IR op / the calc bridge's
  smallest program) into one Qwen4 DeltaNet layer in isolation on the
  Mac (MLX or HF eager — correctness only, speed explicitly out of
  scope) and check lockstep against the reference. This is the
  go/no-go gate for the whole port: if a single layer can't host the
  circuit, the full port doesn't start.
- **M4 — MoE placement decision:** shared-expert-only vs pinned
  routing vs fixed-expert-subset, decided by an experiment (route
  circuit positions each way, measure text fidelity KL the way
  `textcheck.py` does for the 4B merge), written up here.
- **M5 — HC + sparse-attention kernels:** whatever M3/M4 leave
  standing, get a full 40-layer forward running *somewhere* with the
  circuit layers in place (executor path preferred).
- **M6 — full merge + guest bring-up:** compiled checkpoint, bridge,
  firmware, agentshell, serial regression — the same gates the
  current bases passed, at Qwen4 scale. Desktop seat already speaks
  Qwen4; the desktop becomes this machine's face the day M6 passes.

## Honest unknowns (collected)

1. MoE circuit placement — central unknown, M4 decides.
2. Whether Hyper-Connections mixing can be folded at export time or
   needs live kernel/compiler support.
3. PLE's true per-layer footprint in the checkpoint (M1b).
4. Whether the q35 compiler's DeltaNet state ownership survives
   Qwen4's block (HC-fed inputs, 32 v-heads).
5. Where the compiled machine executes at usable speed on hardware
   we have access to.
6. Text-fidelity cost of bypassing PLE and MTP in a compiled build.
