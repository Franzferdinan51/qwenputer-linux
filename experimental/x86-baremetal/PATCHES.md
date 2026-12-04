# Qwenputer patches on top of upstream llm.asm

This tree tracks [alesha-pro/llm.asm](https://github.com/alesha-pro/llm.asm).
Pins: `01/`–`06/` + `shared/` and `00-engine/` at upstream commit
`8696d428e0651869cdb9eac4926c1e67c18d605e` (2026-12-04 sync), plus the
Qwenputer layer (`qwenputer/`, `02-baremetal-os/qwenputer.asm`,
`shared/transformer_lfm3.asm`, `scripts/export_lfm3.py`, the
`qp_handle_line` hook in `02-baremetal-os/kernel.asm`).

Every deliberate divergence from upstream is listed here so the next
sync can re-apply or drop them mechanically.

## P1 — pid1_gpu_os.asm: RIP-relative + index register (upstream bug, fixed)

`00-engine/baremetal/boot-legacy/boot-iso/pid1_gpu_os.asm` failed NASM
with `indirect address displacements cannot be RIP-relative` at the
three dirent-scan sites (`lea rbp, [rel g_scan_dents + rbx]` /
`[rel g_dents_buf + rbx]`). Reproduced on a pristine upstream clone
(nasm 2.16.03 and 3.02), so it is an upstream-at-HEAD defect; it blocked
the legacy `asm-llm-gpu-os` binary (the 6th Linux bin).
Fix: `lea rbp, [rel <buf>]` + `add rbp, rbx` at all three sites, marked
`; QWENPUTER PATCH P1` in the source. Result: 6/6 Linux bins build and
pass the verify-static criteria.

## P2 — baremetal/Makefile: demote reloc-abs warnings for the loader

`00-engine/baremetal/loader.asm` hand-rolls its PE headers; the two
absolute label stores in `reloc_page`/`data_page` are correct —
verified by parsing the built EFI: `.reloc` block page RVA = .data VA
(0x10000), block size 12, entry type 0xa000 (DIR64), and the data-page
qword equals imagebase+entry exactly — but NASM ≥ 2.16.03 flags them
`reloc-abs-dword/qword` and the recipe's `-Werror` makes that fatal.
Fix: `LOADER_WFLAGS := -w-error=reloc-abs-dword -w-error=reloc-abs-qword`
added to the two loader recipes only. Result: `BOOTX64.EFI` and
`BOOTX64_QWEN35.EFI` build (PE32+ EFI application, x86-64, 3 sections).

## P3 — LFM3 multi-arch coexistence with upstream's Q4/paged-KV rework

The 8696d42 sync rewrote `shared/transformer.asm` / `shared/constants.inc`
(Q4_0/Q4_K `.asmbin` v4, paged KV cache, batched prefill). Our LFM3
multi-arch layer (`.asmbin` v3 + `HDR_FLAG_LFM3`) collides with it in
four places; all resolved in favour of *both* features working:

1. **Header namespace** (`shared/constants.inc`): flag bit 8 and header
   offsets 112/120 mean LFM3 on v3 files and Q4 on v4 files
   (`HDR_FLAG_LFM3` vs `HDR_FLAG_Q4_LAYERS`, `HDR_OFF_ARCH` vs
   `HDR_OFF_LM_HEAD`, `HDR_SLIDING_WIN` vs `HDR_Q4_MASK`). Safe because
   every reader guards on the header version first, and LFM3 files are
   always tied-embedding, so the lm_head reader never touches offset
   112 for them. Both define sets are kept, with version-scope comments.
2. **CTX layout** (`shared/constants.inc`): upstream now owns offsets
   376–495 (lm-head ptr, Q4 state, batched-prefill buffers, paged-KV
   geometry). The LFM3 extension was **relocated to 496–607**
   (`CTX_ARCH`=496 … `CTX_BUF_SIN2`=584, plus LFM3-only flat
   `CTX_BUF_K_CACHE`=592 / `CTX_BUF_V_CACHE`=600; non-QWEN35
   `CTX_SIZE`=608). All users reference the symbolic names, so the
   renumber is the whole change.
3. **model_check guards** (`shared/transformer.asm`): four upstream
   checks reject valid LFM3 files; each now skips for v3+`HDR_FLAG_LFM3`:
   the tied lm_head offset-112 check, the lm_head extent check, the
   vocab > Qwen3-think-token check (LFM3 vocab is 128k, its special
   tokens live in the arch table), the Q4-flag rejection (bit 8 is
   LFM3 on v3), and the uniform layer-stride check (LFM3 layers are
   non-uniform; offsets live in the arch table).
4. **Batched prefill + arena** (`shared/transformer.asm`):
   `transformer_prefill` now routes LFM3 to the per-token path (the
   batched forward is Qwen-only; the kernel chat path uses the same
   entry, so this mattered in the OS too). The LFM3 arena block —
   which a 3-way merge had left inside `%ifdef QWEN35`, i.e. never
   assembled — was moved out, and the LFM3 flat KV caches are allocated
   there (upstream's Qwen path uses the paged pool; LFM3 keeps its
   `[layer][kv_head][pos][head_dim]` layout) and relocated with the
   other LFM3 buffers (relocation count 7 → 9).

Verified after P3 (Robin KVM): Qwen3-0.6B serial 16/16 + qpcalc oracle
+ chat 51.7 tok/s; LFM3-1.7B serial 16/16, agent pack exits 0, and
Phase-1 raw completion reproduces the v1.3 parity tokens
(`4741, 63908, …` — " Paris. …").

## Non-merges (deliberate)

- None in this sync: every upstream-modified file under `01/`–`06/` and
  `shared/` was merged (19 taken verbatim — they were identical to our
  base; 5 hand-merged 3-way: root `Makefile`, `02-baremetal-os/kernel.asm`,
  `shared/constants.inc`, `shared/tokenizer.asm`, `shared/transformer.asm`).
- Upstream's Qwen3.5 `.asmbin` v3 (the `QWEN35` build flavour) and our
  LFM3 v3 share the version number with different layouts. The two
  flavours are never mixed in one build; our kernel keeps rejecting
  QWEN35-flavour files it cannot parse via the LFM3 flag check.
