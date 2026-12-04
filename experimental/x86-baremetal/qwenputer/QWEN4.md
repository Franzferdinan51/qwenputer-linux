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
`scripts/calib/`. Modified upstream files under `01/`–`06/` and `shared/`
were **not** force-merged: our copies carry the Qwenputer layer
(`transformer_lfm3.asm`, LFM3 constants, the `qp_handle_line` kernel hook),
and a file-by-file merge of those is separate work.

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

- 5 of 6 Linux binaries build clean: `asm-llm-gpu`, `qwen35`,
  `multi-arch`, `asm-llm-server`, `llm-asm`.
- Static checks pass on all 5 (the `verify-static` criteria): statically
  linked, zero `INTERP`, `GNU_STACK` RW non-exec.
- All three CPU test suites pass: `runtime/http-server`, `runtime/cli`,
  `runtime/scheduler` (the suites `make test-cpu` runs after the build).
- Regression: our merged Qwenputer OS still passes **16/16 serial boot
  checks** + the qpcalc oracle on Robin KVM, chat decode 51.9 tok/s —
  Duckets' layers (`qp_agent.py` v3, qpcalc, skills/scheduler,
  `transformer_lfm3.asm`, `export_lfm3.py`, `qp_handle_line`) untouched.
- `bin/BOOTX64.EFI` was not built: the baremetal Makefile's default
  `MODEL=` points at a model path on the upstream author's machine; an
  EFI/ISO build needs a real GGUF supplied (recipe above).

## Known upstream bug at this pin (not ours, not fixed here)

`make test-cpu` / full `make engine` fails in
`00-engine/baremetal/boot-legacy/boot-iso/pid1_gpu_os.asm` with
`error: indirect address displacements cannot be RIP-relative` at lines
2398/2989/3718 (`movzx eax, word [rbp + DIRENT_RECLEN]`). Reproduced on a
pristine upstream clone with nasm 2.16.03 (and with nasm 3.02 on macOS),
so it is an upstream-at-HEAD defect in the legacy boot-iso target, not an
import artifact. It blocks only the `asm-llm-gpu-os` legacy binary; the
Qwen4 path (`baremetal/` + `qwen35`) does not use it. Left as-is to keep
the import byte-faithful; revisit on the next upstream sync.
