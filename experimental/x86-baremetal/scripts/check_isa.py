#!/usr/bin/env python3
"""Scan a built binary for instruction forms outside the AVX1 (Sandy Bridge) ISA.

Usage: python3 scripts/check_isa.py build/asm-llm [build/asm-llm-os.elf ...]

Flags the forms listed below, not every possible extension:
  - FMA and F16C;
  - AVX2: 256-bit integer ops (vp* on ymm, vmovntdqa / vmpsadbw on ymm),
    vpbroadcast*, register-source vbroadcastss/sd, lane-crossing permutes,
    gathers, variable shifts, masked moves, vpblendd;
  - AVX-512: any zmm or mask (k0..k7) register;
  - BMI1/BMI2/LZCNT and other post-Sandy-Bridge scalar extensions
    (movbe, rdrand, rdseed, adcx/adox, rd/wr fs/gs base, invpcid, clflushopt, clwb).
Exit status 1 if anything is found.
"""

import re
import subprocess
import sys

AVX1_YMM_VP_OK = {"vpermilps", "vpermilpd", "vperm2f128", "vptest"}
AVX2_ON_YMM = {"vmovntdqa", "vmpsadbw"}
ALWAYS_BAD = re.compile(
    r"^(vfn?m(add|sub)(sub)?\d{3}[ps][sd]|vfmaddsub\d{3}p[sd]|vfmsubadd\d{3}p[sd]"
    r"|vcvtph2ps|vcvtps2ph"
    r"|vpbroadcast[bwdq]|vbroadcasti128|vinserti128|vextracti128|vperm2i128"
    r"|vpermd|vpermq|vpermps|vpermpd|vp?gather\w+|vpmaskmov[dq]"
    r"|vps[lr]lv[dq]|vpsravd|vpblendd"
    r"|andn|bextr|blsi|blsmsk|blsr|bzhi|mulx|pdep|pext|rorx|sarx|shlx|shrx|lzcnt|tzcnt"
    r"|movbe|rdrand|rdseed|adcx|adox|rd[fg]sbase|wr[fg]sbase|invpcid|clflushopt|clwb)$"
)
AVX512_REG = re.compile(r"\b(zmm\d+|k[0-7])\b")


def disassemble(path):
    head = subprocess.run(["objdump", "-f", path], capture_output=True, text=True, check=True).stdout
    # The Multiboot kernel is an ELF32 wrapper around 64-bit code: decode it as x86-64.
    # Its small 32-bit entry stub may decode as noise; it holds no SIMD code.
    arch = ["-m", "i386:x86-64"] if "elf32" in head else []
    return subprocess.run(
        ["objdump", "-d", "-M", "intel", *arch, "--no-show-raw-insn", path],
        capture_output=True, text=True, check=True,
    ).stdout


def scan(path):
    bad = []
    for line in disassemble(path).splitlines():
        m = re.match(r"\s*([0-9a-f]+):\s+(\S+)\s*(.*)", line)
        if not m:
            continue
        addr, mnem, ops = m.groups()
        reason = None
        if ALWAYS_BAD.match(mnem):
            reason = "FMA/F16C/AVX2/BMI or later"
        elif AVX512_REG.search(ops):
            reason = "AVX-512 register"
        elif "ymm" in ops and (mnem in AVX2_ON_YMM or (mnem.startswith("vp") and mnem not in AVX1_YMM_VP_OK)):
            reason = "AVX2 256-bit integer"
        elif mnem in ("vbroadcastss", "vbroadcastsd") and re.search(r",\s*xmm\d+\s*$", ops):
            reason = "AVX2 register-source broadcast"
        if reason:
            bad.append(f"{path}: {addr}: {mnem} {ops}   [{reason}]")
    return bad


def main():
    paths = sys.argv[1:] or ["build/asm-llm"]
    bad = []
    for p in paths:
        found = scan(p)
        print(f"{p}: {len(found)} non-AVX1 instruction(s)")
        bad += found
    for b in bad[:200]:
        print("  " + b)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
