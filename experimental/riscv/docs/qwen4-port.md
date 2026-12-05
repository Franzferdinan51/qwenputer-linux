# Porting Qwenputer to Qwen4 — an x86 computer in Qwen4's weights

**Architecture (target): x86 CPU compiled into Qwen4-35B-A3B weights.**
This supersedes the original framing of this branch (an RV32IMA
circuit moved from Qwen3.5-4B to Qwen4). The port is **both** changes
at once — new base model *and* new in-weights ISA. See the decision
record below.

**Status:** branch `qwen4-base-port`, created from main `49a0baa`,
pushed to Franzferdinan51/qwenputer-linux and verified by ls-remote.
M1 geometry (`a29e533`) and the original PORT doc (`2c7c975`) landed
under the RISC-V framing; the B2 revision (`85ca6fd` code + this doc)
re-points the port at x86. This branch is never merged to main
without Duckets' word; it is the working tree for the port.

**Config source for every number in this doc:** the `text_config` of
Duckets' own Qwen4-35B-A3B build —
`/Volumes/Sabrent/lmstudio-models/duckets/Qwen4-35B-A3B-MLX-mxfp4/config.json`
on the Mac (read 2026-12-04), archived trimmed as
`experimental/x86-baremetal/scripts/fixtures/qwen4-35b-a3b-config.json`.
Two values in it contradict the summaries we had been quoting
(`linear_num_value_heads` is **32**, not 16; `ple_layer_ids` is **[2]**,
not "every layer"). Trust the config, not the summaries.

## Decision record

- **2026-12-04 (original branch direction):** port Qwenputer to the
  Qwen4 base. Read at the time as: same RV32IMA in-weights circuit,
  new host model (Qwen3.5-4B → Qwen4-35B-A3B). M1 and the first
  version of this doc were written under that reading.
- **2026-12-04 19:58 ET (Duckets, clarification — supersedes):**
  quoting the running spec line back at us — *"Architecture:
  RV32IMA - CPU compiled into Qwen3.5-4B weights"* — he directed:
  the machine *"was supposed to be x86"* and *"you was supposed to
  port it to qwen4 as well."* Clarified target, recorded here so it
  is not re-litigated: **an x86 computer compiled into Qwen4's
  weights** — base Qwen3.5-4B → Qwen4-35B-A3B *and* in-weights CPU
  RV32IMA → x86, in one port. The llm.asm x86 track's expertise and
  software become the port's foundation (see "One software stack,
  two substrates"). The existing RISC-V machine is not deleted or
  diminished by this: it stays a working track on its own base. This
  branch is about the x86/Qwen4 machine.

## The one-paragraph verdict

The port is **plausible but not a re-skin**, and the x86 pivot makes
the circuit half harder while making the software half easier. The
load-bearing mechanism survives the base change: Qwen4 still has
Gated DeltaNet layers, and its recurrent state — the substrate the
Qwenputer circuit uses as RAM — is *bigger* per layer than in either
current base. Around it, three things changed at once: the FFN became
routed MoE (the dense SwiGLU the existing circuit compilers build on
is gone), the residual stream is widened ×4 by Hyper-Connections,
and the full-attention layers became sparse-indexed. On top of that,
the x86 pivot swaps the cleanest possible circuit target (fixed-width
RISC, no flags, 32 uniform registers) for the messiest mainstream one
(variable-length decode, implicit EFLAGS, partial-register aliasing) —
in exchange for which the guest software already exists: the x86
Qwenputer OS that runs on real silicon today. Any one of these is a
project. The honest unknowns are flagged as unknowns below; nothing
in this doc is a promise that the compiled computer runs at usable
speed on hardware we own.

## Layer-by-layer mapping (base model — unchanged by the pivot)

Current bases: the in-weights (RISC-V) track sits in Qwen3.5-4B
(hidden 3968, 32 layers, dense); the x86 .asmbin track's hybrid base
is Qwen3.5-2B (hidden 2048, 24 layers, dense, geometry in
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
  Note for the x86 target: the register file the circuit must hold is
  *smaller* than RV32's (8 GPRs + EIP + EFLAGS vs 32 registers), so
  the doubled state is not eaten by registers — it is free for memory.
- **MoE FFN (the hard part):** the existing circuits are compiled into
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
  ~11 GiB GGUF. **Contradiction, unresolved:** M1b must settle it from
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

## The x86 pivot — what changes vs the RISC-V plan

Everything above is the *base* port and survives the pivot intact.
What follows is the *CPU* port, which the pivot replaces wholesale:
the RV32IMA circuit, its compiler targets, and its RISC-V Linux guest
do not carry into this machine. In their place: an x86 circuit, and
the x86 Qwenputer OS as guest.

### Instruction encoding: fixed 4 B vs variable 1–15 B

RV32IMA is the friendliest decode target that exists: every
instruction is exactly 4 bytes, fields sit at fixed bit positions,
and "decode" is wiring. x86 is the opposite: an instruction is 1–15
bytes — legacy prefixes (0x66/0x67 operand/address size, segment
overrides, REP, LOCK), an opcode that may escape through 0x0F (and
0x0F38/0x0F3A for three-byte maps), a ModRM byte, an optional SIB
byte, a displacement of 0/1/4 bytes, and an immediate of 0/1/2/4
bytes — and the *length* is only known once most of that has been
parsed. Two concrete consequences for a circuit that decodes from
weight-state:

1. **Sequential dependency between instructions.** The circuit cannot
   know where instruction *n+1* starts until instruction *n* is fully
   decoded, because *n*'s length is data-dependent. Hardware hides
   this with a predecode pipeline; in weights, each step of
   length-resolution is circuit depth spent before any execution
   happens. Fetch/decode will cost a larger share of the per-step
   budget than it ever did on RV32IMA, where next-PC is always PC+4.
2. **Unaligned everything.** Instructions may start at any byte
   address and cross any boundary the memory layout has. The circuit's
   fetch window must be a sliding byte window, not a word array. (One
   mitigation is ours to take: the guest is our own assembler source,
   so the subset contract in M2 can ban instructions crossing chosen
   boundaries in *our* build — but the decoder must still handle
   unaligned starts, because x86 code density depends on them.)

### Register model: 32 clean regs vs 8 aliased regs + EFLAGS

- RV32IMA: 32 registers, every write is a full-register write, no
  flags — comparisons are ordinary instructions that write a
  register. The circuit's per-step state update is uniform.
- x86-32: 8 GPRs (EAX–EDI) with **partial-register aliasing** —
  AL/AH/AX are views into EAX, and a write to AL must merge into the
  live EAX (AH is bits 8–15, the awkward one). Every register write
  in the circuit becomes a byte-lane merge. More circuit per write,
  and a classic source of subtle divergence.
- **EFLAGS is the bigger tax.** Nearly every ALU instruction writes
  flags implicitly, each opcode writes a *different subset* (INC/DEC
  preserve CF; shifts define OF only for 1-bit shifts; MUL/IMUL set
  CF/OF by a rule and leave the rest undefined), and consumers read
  individual flags (the Jcc family, LAHF, PUSHF, ADC/SBB reading CF
  as an input). The circuit must maintain EFLAGS as first-class
  state, updated by almost every step, with per-opcode flag rules
  tabled exactly. On RV32IMA this entire category of state — and of
  bug — does not exist.
- The compensation: the architectural state is *small*. 8×32-bit
  GPRs + EIP + EFLAGS ≈ 300 bits, vs RV32IMA's 32×32 + PC ≈ 1,056
  bits. Register storage is not the port's problem; flag fidelity
  and decode are.

### Addressing modes

One ModRM+SIB instruction can express base + index×{1,2,4,8} +
displacement — work RV32IMA needs 3–4 instructions for. Guest code
gets denser (fewer circuit steps per program), but each memory
instruction's circuit is wider: effective-address computation is a
small ALU pipeline of its own, with SIB edge cases (no-base and
no-index encodings) that must be exactly right. Net: fewer, fatter
steps. Whether that is a win depends on the circuit's depth budget,
and it is a genuine unknown until M4 measures a real instruction
class end-to-end.

### Recommended target: a staged x86-32 core subset

Not 8086, not full x86-32. Reasoning, in order:

- **8086 / real mode is the easiest circuit and the wrong machine.**
  16-bit segmented addressing (1 MiB, segment:offset arithmetic on
  every access) cannot run the x86 Qwenputer OS, which is a 32-bit
  protected-mode Multiboot kernel. Choosing 8086 would throw away the
  entire software-carries-over argument — the design centre of this
  port (next section). Rejected as the target.
- **Full x86-32 (Pentium-class, all maps, x87, MMX/SSE) is
  unbounded.** The three-byte opcode maps, x87 stack semantics, and
  SIMD are each their own project, and the guest's control code needs
  none of them. Rejected as the *first* target; nothing here forecloses
  growing into it.
- **Recommended: a 386+/Pentium-lite 32-bit protected-mode subset**,
  staged:
  - **S1 (circuit smoke):** MOV (reg/reg, reg/imm, reg/mem via simple
    ModRM), the core ALU ops (ADD/SUB/AND/OR/XOR/CMP/TEST) with exact
    EFLAGS, Jcc/JMP short+near, PUSH/POP, NOP. Flat memory, no SIB
    yet. Enough to prove decode + flags + state update in one
    DeltaNet layer (M4).
  - **S2 (OS-booting core):** the full integer set — LEA, CALL/RET,
    shifts/rotates, MUL/IMUL/DIV/IDIV, INC/DEC, sign/zero extension
    (MOVSX/MOVZX, CBW/CWDE, CDQ), full ModRM+SIB with all displacement
    forms, 0x66 prefix, the common 0x0F two-byte map (Jcc near, SETcc,
    MOVZX/MOVSX, IMUL), string ops without REP. Flat protected mode:
    segment registers loaded once with base-0/limit-4 GiB descriptors
    and never translated again; no paging. System instructions the
    kernel needs (CLI/STI, LGDT/LIDT, port I/O) implemented as
    **bridge traps** — the same role the RV track's Qwen coprocessor
    MMIO plays: IN/OUT to the UART *is* the console.
  - **S3 (full OS comfort):** REP string ops, interrupt/timer model,
    PUSHF/POPF fidelity, anything the subset-checked OS build still
    lacks. x87/SIMD stay out unless a guest path is proven to need
    them (the OS's transformer kernels are *not* guest code in this
    design — see next section).
- **Boot is a gift of the Multiboot design.** The silicon OS boots
  via Multiboot, which hands off in 32-bit protected mode with flat
  segments already set. In-weights there is no BIOS and no GRUB —
  and none is needed: the circuit initialises CS/DS/SS/EIP to exactly
  the Multiboot handoff state and starts at the kernel entry. The
  hardest part of a real x86 boot (real mode, A20, the mode switch)
  simply never happens.
- **The subset is enforceable, because the guest is ours.** The x86
  track already ships `scripts/check_isa.py`; M2 adds a subset
  profile to it, and the in-weights OS build must pass the checker
  for the subset the circuit implements. The contract runs both ways:
  the circuit implements S2, and the OS build provably uses nothing
  outside S2.

### Difficulty deltas vs RV32IMA — honestly

1. **Decode depth.** RV decode is wiring; x86 decode is a sequential
   state machine whose output (instruction length) gates the next
   fetch. Expect decode to consume materially more of the per-step
   circuit budget. This is the pivot's single largest cost.
2. **Flags fidelity.** An entire state channel RV never had, with
   per-opcode partial-update rules and architecturally-undefined
   corners that must be made deterministic *somehow* and then
   matched in lockstep testing. The test surface grows accordingly:
   every ALU op × flag × boundary value, not just op × result.
3. **Partial-register merges.** Byte-lane write merging on every
   register write; AH (bits 8–15) in particular. Mechanical, but
   unforgiving.
4. **Per-instruction width.** ModRM+SIB effective addresses make
   memory instructions individually much wider than any RV32IMA
   instruction — offset by needing fewer of them.
5. **What gets *easier*:** register-file state shrinks ~3.5×;
   segmentation is a non-problem under the flat Multiboot model
   (RV's privilege/CSR machinery was not free either); and the guest
   software, test oracles (the OS already runs on silicon under
   QEMU, so lockstep reference behaviour is *recordable*, not
   spec-read), and ISA checker already exist.
6. **The fallback, stated plainly:** if full x86 decode stalls, the
   staged subset is **not** a consolation prize and not a fake — the
   OS is our own assembler source, so a subset-checked S2 build of
   the OS still genuinely boots the OS's core paths (kernel prompt,
   REPL, agent harness, calc) in-weights. What the subset will
   *never* do is run arbitrary x86 binaries — no stock Linux, no
   GRUB, no third-party code. The RV machine boots stock Linux
   because RV32IMA *is* its full target ISA; the x86 machine, at
   S2/S3, runs *our* OS. That is the honest scope of the port, and
   it is the scope Duckets' direction actually names: our Qwenputer
   OS, in Qwen4.

## One software stack, two substrates — the design centre

The pivot's payoff, and the reason x86 is worth its decode cost:
**the same x86 Qwenputer OS can run on both substrates.**

- On **real silicon** (the llm.asm track), the OS is a bare-metal
  kernel: a real x86 CPU executes it, and it loads a model file and
  runs inference itself — OS as computer *and* inference engine.
- **In Qwen4's weights** (this port), the circuit compiled into the
  DeltaNet layers *is* the CPU. The transformer's forward pass is
  the clock; the OS's control plane — kernel services, REPL, the
  qp_agent harness, the RAM-FS, the scheduler — executes as guest
  code on that circuit. Inference is not something the guest drives
  in this design; inference is the medium the guest lives in. (This
  inverts one role vs the silicon track, and the doc won't pretend
  otherwise: the OS's matmul/transformer kernels are host-side code
  and do **not** port. What ports is everything above them.)

What carries from the x86 track, concretely:

- **The OS source itself** (`experimental/x86-baremetal`: kernel,
  REPL/chat loop, qp_agent layer, RAM-FS, scheduler, skills) — as
  the in-weights machine's firmware and operating system, built with
  a subset profile (M2). One source tree, two builds: silicon and
  in-weights.
- **`scripts/check_isa.py`** — becomes the subset gate: the tool that
  proves a build stays inside the circuit's ISA.
- **`check_all` + the serial regression pattern** (16/16 + qpcalc
  oracle) — the acceptance harness shape; the same checks that gate
  the silicon OS gate the in-weights one, against recorded silicon
  behaviour as the oracle.
- **The .asmbin format family and v4 header** (PATCHES.md P3
  version-scoping) — the in-weights machine ships in the same format
  the silicon track boots, now including the `HDR_OFF_CPU_ARCH`
  field (B2, `85ca6fd`) that declares which CPU a file hosts.
- **The 00-engine Qwen4 work** — layer geometry, descriptor layout,
  and the Qwen4 forward knowledge the exporter (M3) builds on.

And what carries from the *concept's* other track: the DeltaNet-as-RAM
mechanism and circuit-compilation discipline proven by the RISC-V
machine, the bridge/coprocessor pattern for guest I/O, and the
lockstep-verification discipline. The RISC-V machine's *software*
(Buildroot Linux, agentshell, its rootfs) does **not** carry — it
belongs to that machine. The desktop WebUI carries unchanged: it
talks to a console and a seat, and its seat already prefers Qwen4.

## What must be redesigned

1. **Exporter** — new writer path: MoE tensor layout (256 experts ×
  40 layers), untied lm_head, PLE tensors (or their documented
  omission), MTP layer (or its documented omission), HC mixing
  weights, sparse-indexer weights. The v3 writer's uniform assumptions
  (dense FFN slots 4/5 per layer) do not survive contact with MoE.
2. **Kernel geometry** — 40 layers (mask still fits u64), MoE buffers
  in CTX, HC stream state, indexer state. Shared-kernel work on the
  x86 track.
3. **The circuit compiler, re-targeted** — it must emit an x86
  decoder + datapath (this doc's S1–S3) into DeltaNet state instead
  of an RV32IMA core, *and* answer the MoE question (above) and the
  HC-input question. This is research, not plumbing, and it is the
  port's main body of work.
4. **Merge/build tooling** — the 4B merge needed ~31 GB RAM and
  produced an 18.7 GB bf16 checkpoint. Qwen4 bf16 is ~70 GB of
  weights before the compiler touches anything.
5. **A subset-checked OS build** — a `check_isa.py` profile for
  S2/S3 and an OS build flavour that passes it (M2/M7).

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
  Qwen4puter would actually execute. M4 is designed to answer a small
  version of this question before anyone builds the whole thing.

## Milestones

- **M1 — config/geometry (DONE on this branch, `a29e533`;
  B2 extension `85ca6fd`):** `scripts/qwen4_geometry.py` parses the
  real Qwen4 config and emits .asmbin v4 header geometry; 14/14 tests
  pass against the archived real config
  (`scripts/fixtures/qwen4-35b-a3b-config.json`), including the two
  values that contradicted our summaries (v heads 32;
  ple_layer_ids [2]). Header preview packs the fixed fields; mask
  `0x7777777777`. B2 adds `HDR_OFF_CPU_ARCH` @216 (0 none, 1 rv32ima,
  2 x86; default x86) — the header now declares which CPU a compiled
  file hosts.
- **M1b — settle the PLE contradiction:** enumerate PLE tensors in
  the actual checkpoint (Mac MLX build's safetensors index — read
  only) and record which layers truly carry PLE. Update this doc.
- **M2 — x86 subset decision (decision made in this doc's B2
  revision; M2 is its ratification and formalisation):** the staged
  x86-32 core subset S1/S2/S3 above, flat Multiboot entry, system
  instructions as bridge traps. Deliverables: a formal subset spec
  (opcode-by-opcode), a `check_isa.py` profile implementing it, and
  a subset-checked build of the existing x86 OS proving the current
  source fits S2 (or a written list of the source changes that make
  it fit). If Duckets wants a different subset, this milestone is
  where that word lands — before any circuit work depends on it.
- **M3 — exporter skeleton:** extend the writer to emit a v4 file
  *skeleton* for Qwen4 (header incl. cpu_arch=x86 + descriptor table
  + tokenizer + embedding + lm_head, no layer weights), verified by
  the existing reader-side checks; then one real DeltaNet layer's
  tensors, diffed against the checkpoint like
  `verify_export_qwen35.py` does for v3.
- **M4 — circuit smoke: ONE x86 instruction class on ONE DeltaNet
  layer:** compile the S1 core (MOV + one ALU class with exact
  EFLAGS) into a single Qwen4 DeltaNet layer in isolation on the Mac
  (MLX or HF eager — correctness only, speed explicitly out of
  scope) and check lockstep against recorded behaviour of the same
  instruction stream on the silicon OS under QEMU. This is the
  go/no-go gate for the whole port: if one layer can't host x86
  decode + flags, the full port doesn't start.
- **M5 — MoE placement decision:** shared-expert-only vs pinned
  routing vs fixed-expert-subset, decided by an experiment (route
  circuit positions each way, measure text fidelity KL the way
  `textcheck.py` does for the 4B merge), written up here.
- **M6 — HC + sparse-attention kernels:** whatever M4/M5 leave
  standing, get a full 40-layer forward running *somewhere* with the
  circuit layers in place (executor path preferred).
- **M7 — full merge + guest bring-up:** compiled checkpoint, bridge,
  and the **existing x86 Qwenputer OS booting in-weights** to its
  prompt under the subset-checked build — the same regression gates
  the silicon build passes (16/16 serial + qpcalc oracle), run
  against the in-weights machine. Desktop seat already speaks Qwen4;
  the desktop becomes this machine's face the day M7 passes.

## Honest unknowns (collected)

1. MoE circuit placement — central unknown, M5 decides.
2. Whether Hyper-Connections mixing can be folded at export time or
   needs live kernel/compiler support.
3. PLE's true per-layer footprint in the checkpoint (M1b).
4. Whether the q35 compiler's DeltaNet state ownership survives
   Qwen4's block (HC-fed inputs, 32 v-heads).
5. Where the compiled machine executes at usable speed on hardware
   we have access to.
6. Text-fidelity cost of bypassing PLE and MTP in a compiled build.
7. **(new, the pivot's own)** x86 decode depth: how much of a
   DeltaNet layer's per-step budget the variable-length decoder
   actually consumes — M4 measures the first real number.
8. **(new)** EFLAGS fidelity: whether the circuit can maintain
   per-opcode flag semantics exactly enough for lockstep over long
   instruction streams, including the architecturally-undefined
   corners made deterministic by fiat.
9. **(new)** Subset coverage: whether the existing x86 OS source
   fits S2 without surgery beyond assembler-level substitutions —
   M2's checker run answers this with a list, not an opinion.
