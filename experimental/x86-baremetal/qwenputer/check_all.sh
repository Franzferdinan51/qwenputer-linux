#!/bin/bash
# Qwenputer-X86 full check — one command for future upstream syncs.
#
# Phase A (any Linux host with nasm + GNU ld + python3):
#   1. 00-engine: build all 6 Linux bins, verify-static criteria on each,
#      run the 3 CPU suites (http-server, cli, scheduler).
#   2. Phase-1 inference + Phase-3 train + Zero-App OS compile checks.
#   3. EFI builds — only when the pinned payloads are supplied:
#        QP_MODEL_ASMBIN=<qwen3-0.6b .asmbin, sha256 14dc92c1…>
#        QP_GSP_BIN=<gsp_ga10x.bin 610.43.02, sha256 00da3fd9…>
#        QP_NVIDIA_SRC=<open-gpu-kernel-modules 610.43.02 tree>
#      (fixtures.py asserts both hashes itself; skipped with a notice
#      when the env vars are unset.)
#
# Phase B (KVM regression; needs docker, the qptest image, and the
# model dir): QP_KVM=1 ./check_all.sh
#   Syncs this tree into $QP_TEST_DIR/llm-merged-new (default
#   ~/qwenputer-x86-test) and runs run_robin_test.sh (Qwen3-0.6B:
#   build + qpcalc oracle + 16/16 serial + KVM chat) and
#   run_robin_lfm3_checks.sh (LFM3-1.7B serial + agent pack + Qwen
#   serial again on the same kernel).
#
# Exit code is non-zero if any stage fails. Every stage prints PASS/FAIL.
set -u
cd "$(dirname "$0")/.." || exit 1
ROOT=$PWD
FAIL=0
say()  { echo; echo "=== $* ==="; }
pass() { echo "PASS: $*"; }
fail() { echo "FAIL: $*"; FAIL=1; }

say "Phase A0: Qwenputer Desktop backend unit tests (RISC-V track)"
if (cd "$ROOT/../riscv" && python3 -m unittest chipformer.rv.test_desktop_backend >/tmp/qp-check-desktop.log 2>&1); then
  pass "desktop backend unit tests — see /tmp/qp-check-desktop.log"
else
  fail "desktop backend unit tests — see /tmp/qp-check-desktop.log"
fi

say "Phase A1: 00-engine Linux bins + verify-static + CPU suites"
if (cd 00-engine && make linux >/tmp/qp-check-engine.log 2>&1); then
  pass "00-engine make linux (6/6 bins)"
else
  fail "00-engine make linux — see /tmp/qp-check-engine.log"
fi
for b in 00-engine/bin/*; do
  [ -f "$b" ] || continue
  if file "$b" | grep -q "statically linked" \
     && ! readelf -lW "$b" | grep -q INTERP \
     && readelf -lW "$b" | grep GNU_STACK | grep -qv RWE; then
    pass "verify-static $b"
  else
    fail "verify-static $b"
  fi
done
for suite in http-server cli scheduler; do
  if make -C "00-engine/runtime/$suite" test >/tmp/qp-check-$suite.log 2>&1; then
    pass "CPU suite $suite"
  else
    fail "CPU suite $suite — see /tmp/qp-check-$suite.log"
  fi
done

say "Phase A2: Phase-1 / Phase-3 / Zero-App compile checks (qptest container if present)"
if docker image inspect qptest >/dev/null 2>&1; then
  docker run --rm -v "$ROOT":/work qptest bash -c '
    cd /work && make inference FAST_Q8=1 >/dev/null 2>&1 && echo "PASS: phase-1 inference build" || echo "FAIL: phase-1 inference build"
    make train FAST_Q8=1 >/dev/null 2>&1 && echo "PASS: phase-3 train build" || echo "FAIL: phase-3 train build"
    make -C 06-zero-app-os >/dev/null 2>&1 && echo "PASS: zero-app-os build" || echo "FAIL: zero-app-os build"
  ' | tee /tmp/qp-check-builds.log
  grep -q "^FAIL" /tmp/qp-check-builds.log && FAIL=1
else
  echo "SKIP: qptest container image not present on this host"
fi

say "Phase A3: EFI builds (pinned payloads)"
if [ -n "${QP_MODEL_ASMBIN:-}" ] && [ -n "${QP_GSP_BIN:-}" ] && [ -n "${QP_NVIDIA_SRC:-}" ]; then
  if (cd 00-engine/baremetal && make build/BOOTX64.EFI build/BOOTX64_QWEN35.EFI \
        MODEL="$QP_MODEL_ASMBIN" FIRMWARE="$QP_GSP_BIN" NVIDIA="$QP_NVIDIA_SRC" \
        >/tmp/qp-check-efi.log 2>&1) \
     && file 00-engine/baremetal/build/BOOTX64.EFI | grep -q "PE32+ executable for EFI" \
     && file 00-engine/baremetal/build/BOOTX64_QWEN35.EFI | grep -q "PE32+ executable for EFI"; then
    pass "BOOTX64.EFI + BOOTX64_QWEN35.EFI (PE32+ EFI)"
  else
    fail "EFI build — see /tmp/qp-check-efi.log"
  fi
else
  echo "SKIP: QP_MODEL_ASMBIN / QP_GSP_BIN / QP_NVIDIA_SRC not all set"
fi

if [ "${QP_KVM:-0}" = "1" ]; then
  say "Phase B: KVM regression (Qwen + LFM3)"
  TEST_DIR=${QP_TEST_DIR:-$HOME/qwenputer-x86-test}
  tar --exclude='*/build' --exclude='__pycache__' --exclude='bin' -czf - . \
    | (cd "$TEST_DIR/llm-merged-new" && tar xzf -)
  (cd "$TEST_DIR" && docker run --rm --name qp-check \
      -v "$TEST_DIR/models":/models -v "$TEST_DIR/out":/out \
      -v "$TEST_DIR/llm-merged-new":/work \
      -v "$TEST_DIR/run_robin_test.sh":/run_robin_test.sh \
      --device /dev/kvm qptest bash /run_robin_test.sh) >/tmp/qp-check-kvm.log 2>&1
  if grep -q "ALL 16 CHECKS PASSED" /tmp/qp-check-kvm.log \
     && grep -q "ROBIN_TEST_DONE" /tmp/qp-check-kvm.log; then
    pass "Qwen regression (16/16 + qpcalc + chat)"
    grep "decode " /tmp/qp-check-kvm.log | head -1
  else
    fail "Qwen regression — see /tmp/qp-check-kvm.log"
  fi
  (cd "$TEST_DIR" && docker run --rm --name qp-check-lfm3 \
      -v "$TEST_DIR/models":/models -v "$TEST_DIR/out":/out \
      -v "$TEST_DIR/llm-merged-new":/work \
      -v "$TEST_DIR/run_robin_lfm3_checks.sh":/run.sh \
      --device /dev/kvm qptest bash /run.sh) >/tmp/qp-check-lfm3.log 2>&1
  if grep -q "LFM3_SERIAL_EXIT=0" /tmp/qp-check-lfm3.log \
     && grep -q "QWEN_SERIAL_EXIT=0" /tmp/qp-check-lfm3.log; then
    pass "LFM3 regression (serial 16/16 + agent pack + Qwen serial)"
  else
    fail "LFM3 regression — see /tmp/qp-check-lfm3.log"
  fi
fi

echo
if [ $FAIL -eq 0 ]; then echo "CHECK_ALL: ALL RUN STAGES PASSED"; else echo "CHECK_ALL: FAILURES PRESENT"; fi
exit $FAIL
