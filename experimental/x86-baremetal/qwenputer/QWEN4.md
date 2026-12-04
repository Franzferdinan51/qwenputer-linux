# Qwen4 on Qwenputer-X86 — upstream 00-engine import (2026-12-04)

Upstream [alesha-pro/llm.asm](https://github.com/alesha-pro/llm.asm) added a
whole new tree, `00-engine/`, after our 02ac969 sync. It is imported here
whole at upstream commit **8696d428e0651869cdb9eac4926c1e67c18d605e**
(253 commits on main at import time), as the sibling directory
`experimental/x86-baremetal/00-engine/`.

## What Qwen4 support actually is (upstream's implementation)

- Flagship model: **Qwen4-35B-A3B** — the real Qwen4 (`qwen4_moe`):
  35B total, 256 routed experts, ~3.8B active, 40 layers
  (10×(3× Gated DeltaNet→MoE + 1× Qwen Sparse Attention→MoE)),
  hidden 2048, native 1M context.
- Engine: a bare-metal GPU engine + UEFI OS in pure x86-64 NASM plus
  hand-assembled SM86 SASS. Build is `nasm` + `ld -static -nostdlib` only —
  no C, no libc, no CUDA, no `nvidia.ko`. The Qwen4 host code is shared
  with Qwen3.5 in `00-engine/baremetal/qwen35/` (`bm_qwen35` +
  `qwen35-moe` SASS kernels + PLE + MTP).
- Model format is **GGUF, in two files** (not `.asmbin`):
  1. primary `Qwen4-35B-A3B-UD-IQ4_XS.gguf`
  2. a separate ~11 GiB **PLE GGUF** (per-layer n-gram embedding table)
  The MTP head is `blk.40` of the primary GGUF.
- ISO build (from upstream root README):

  ```sh
  make -C 00-engine/baremetal iso \
    GGUF=/path/to/Qwen4-35B-A3B-UD-IQ4_XS.gguf \
    PLE_GGUF=/path/to/Qwen4-35B-A3B-PLE.gguf \
    TARGET=nvidia-ga10x
  ```

- Hardware target: one RTX 3090-class card (SM86, `nvidia-ga10x`).
  Upstream-claimed: 64K FP16 KV in 22,398/24,576 MiB, 145–150 tok/s
  decode bare-metal. **These numbers are upstream's, not ours** (see
  limits below).

Also imported from the same upstream delta (all additive, nothing of ours
overwritten): `shared/pretok.asm`, `shared/sse2_compat.inc`,
`shared/unicode.inc`, `shared/usb2ps2.asm`, `shared/ctxshift.asm`,
`shared/matmul_sse2.asm`, `01-qwen3-inference/test_q4.asm`,
`02-baremetal-os/cpupm.asm`, `scripts/ASMBIN_V3.md`,
`scripts/check_qwen3_8b_checkpoint.py`, `scripts/ci_bench.py`,
`scripts/calib/`.

**Follow-up (2026-12-04, v1.4): the modified files were merged too.**
Every upstream-modified file under `01/`–`06/` and `shared/` is now at
8696d42: 19 taken verbatim (they were identical to our base) and 5
hand-merged 3-way (root `Makefile`, `02-baremetal-os/kernel.asm`,
`shared/constants.inc`, `shared/tokenizer.asm`, `shared/transformer.asm`)
so upstream's Q4 `.asmbin` v4, paged KV cache, batched prefill, `/status`
+ multi-session REPL and UEFI loader coexist with the Qwenputer layer
(`transformer_lfm3.asm`, LFM3 constants, the `qp_handle_line` kernel
hook). The collisions and their resolutions are documented in
`../PATCHES.md` (P3); the regression gates below all pass on the
merged tree.

## Honest limits

1. **RISC-V Qwenputer-Linux track: not applicable.** Upstream Qwen4 is
   GPU/SM86-only; there is no CPU `.asmbin` path, and a 35B MoE + PLE +
   MTP architecture cannot be expressed in the current `.asmbin` v3
   header/exporter. Documented, not forced.
2. **No Qwen4 GPU boot test on our fleet.** We have no SM86 GPU:
   Mac Studio = Apple Silicon, Robin = Vega iGPU, Batman = RTX 5060 Ti
   (SM120, not supported upstream). Qwen4 GPU behaviour and speeds above
   remain upstream-claimed until an SM86 card exists here.

## What WAS verified here (Robin, 2026-12-04, nasm 2.16.03 + GNU ld)

- **6 of 6** Linux binaries build clean: `asm-llm-gpu`, `qwen35`,
  `multi-arch`, `asm-llm-server`, `llm-asm`, `asm-llm-gpu-os`
  (the 6th after our P1 fix, below).
- Static checks pass on all 6 (the `verify-static` criteria): statically
  linked, zero `INTERP`, `GNU_STACK` RW non-exec.
- All three CPU test suites pass: `runtime/http-server`, `runtime/cli`,
  `runtime/scheduler` (the suites `make test-cpu` runs after the build).
- `llm-asm inspect` verified against a real 2.7 GB GGUF (metadata +
  tensor census printed correctly). The OpenAI SSE server binary
  (`asm-llm-server`) builds; upstream's paged KV cache is now our OS's
  KV path via the merge, and the radix/paged scheduler suite passes.
- Regression on the merged tree: Qwenputer OS **16/16 serial boot
  checks** + qpcalc oracle on Robin KVM, chat decode 51.7 tok/s;
  LFM3-1.7B serial 16/16 + agent pack on the same kernel; Phase-1 raw
  completion reproduces the v1.3 LFM3 parity tokens. Duckets' layers
  (`qp_agent.py` v3, qpcalc, skills/scheduler, `transformer_lfm3.asm`,
  `export_lfm3.py`, `qp_handle_line`) preserved.
- **EFI builds now work.** `BOOTX64.EFI` and `BOOTX64_QWEN35.EFI`
  build (PE32+ executable for EFI, x86-64, 3 sections) with
  `MODEL=` our own `qwen3-0.6b-q8_0.asmbin` — its SHA-256 is exactly
  the one upstream's `fixtures.py` pins (14dc92c1…) — and
  `FIRMWARE=` the GSP firmware from NVIDIA's official 610.43.02 driver
  package, whose SHA-256 likewise matches the pin (00da3fd9…) exactly;
  `fixtures.py` asserts both hashes itself during the build. The PE
  was parsed after the build: sections, `.reloc` block and entry
  pointer all land exactly. An ISO also packs end-to-end (2.6 GiB,
  built with a fleet GGUF as payload) — packing proof only: that
  payload is not a model this engine runs, and booting any of it
  still needs an SM86 GPU (limit 2 above). One-command rerun:
  `qwenputer/check_all.sh` with the `QP_*` env vars set (see its header).

## Upstream bugs at this pin — both fixed here (see `../PATCHES.md`)

1. **P1 (fixed):** `pid1_gpu_os.asm` failed NASM with
   `indirect address displacements cannot be RIP-relative` at the three
   dirent-scan sites (`lea rbp, [rel g_dents_buf + rbx]` etc.).
   Reproduced on a pristine upstream clone (nasm 2.16.03 and 3.02) —
   an upstream-at-HEAD defect that blocked the legacy `asm-llm-gpu-os`
   binary. Fixed in our tree with `lea` + `add` (marked in source).
2. **P2 (fixed):** the baremetal EFI loader failed `-Werror` builds on
   NASM ≥ 2.16.03 (`reloc-abs-dword/qword` on the hand-rolled PE
   header's two absolute label stores). The stores are provably
   correct (see the PE parse above), so the two warning classes are
   demoted for the loader recipes only.
