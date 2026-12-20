#!/usr/bin/env bash
# Reproducible in-tree build of the stock-identical qca_cld3_wlan.ko for
# OnePlus 7 Pro (guacamole, SM8150 / WCN3998 "genoa", qcacld-3.0, kernel 4.14).
#
# Gate 1 of the guacamole port: rebuild the LineageOS 24.0 (20261116-NIGHTLY)
# stock module before the AWDL patch set is applied (Gates 2-3).
#
# Requirements:
#   - Linux x86_64 with ~25 GB free, 8+ GB RAM, git, curl, tar, python3.
#   - The kernel source AND the build (O=) directory must live on a
#     CASE-SENSITIVE filesystem: the 4.14 tree contains 12 case-colliding
#     file pairs (e.g. net/netfilter/xt_DSCP.c vs xt_dscp.c) and those
#     objects are built into vmlinux. On macOS use a case-sensitive
#     sparsebundle (or Disk Image) for WORK_DIR and run the build in a
#     linux/amd64 container that bind-mounts it.
#
# Verified outcome (LOS 20261116-NIGHTLY, built on macOS via Docker + a
# case-sensitive APFS sparsebundle volume):
#   - kernel.release == stock vermagic version part:
#       4.14.357-openela-perf-g9f007fac27dc
#   - .modinfo identical, .comment byte-identical (clang build 15071444)
#   - __versions: 412/412 imported symbols, 0 CRC mismatches vs stock
#   - 37/37 ELF sections size-identical after `llvm-strip --strip-debug`
#     (stock ships without STT_FILE symbols - the LOS packaging strip)
#   - On-device: rmmod wlan && insmod from /data/local/tmp -> driver
#     initializes, WiFi re-associates and passes traffic; rollback clean.
#   - NOT bit-identical by SHA-256: 453 symbol names carry ThinLTO-promoted
#     .llvm.<module-hash> suffixes (195 of them .str.N.llvm.* string
#     constants) derived from build-machine paths. Same code, same sizes,
#     same counts - not reproducible across machines, no functional effect.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
WORK_DIR="${WORK_DIR:-$PWD/work-guacamole}"
KERNEL_DIR="$WORK_DIR/kernel-sm8150"
OUT_DIR="${OUT_DIR:-$WORK_DIR/kbuild-out}"
TOOLCHAIN_DIR="$WORK_DIR/toolchains/clang-r596125-15071444"
STOCK_CONFIG="$REPO_ROOT/stock-artifacts/guacamole/kernel.config"
JOBS="${JOBS:-$(nproc)}"

KERNEL_REPO=https://github.com/LineageOS/android_kernel_oneplus_sm8150.git
KERNEL_SHA=9f007fac27dce21d29d8230753b71d5634b8a00e   # exact vermagic commit
# AOSP prebuilts/clang @ tag android-17.0.0_r1 -> clang-r596125, bid 15071444,
# llvm-project de03d430485c884861198b25459851f429cbdbad: the exact build
# recorded in the stock module's .comment (see docs/devices/guacamole.md).
TOOLCHAIN_URL=https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86/+archive/e7a1fa9e953f2d3ffba29f1436e9124977df813c/clang-r596125.tar.gz
EXPECTED_RELEASE=4.14.357-openela-perf-g9f007fac27dc
STOCK_SHA256=f9235e49f7bb6a6c221b0cf5a23ceeeeea13a78bb4bf75334d5c7f916719e835

check_case_sensitive() {
  local d="$1" probe_a probe_b
  probe_a="$d/.CsProbe."$$"; probe_b="$d/.csprobe."$$"
  mkdir -p "$d"
  touch "$probe_a"
  if [[ -e "$probe_b" ]]; then rm -f "$probe_a"; return 1; fi
  rm -f "$probe_a"
  return 0
}

echo "== Gate 1 build: guacamole qca_cld3_wlan.ko =="

for d in "$(dirname "$KERNEL_DIR")" "$(dirname "$OUT_DIR")"; do
  if ! check_case_sensitive "$d"; then
    echo "FATAL: $d is on a case-INSENSITIVE filesystem (xt_DSCP.o/xt_dscp.o"
    echo "would collide). Move WORK_DIR to a case-sensitive volume." >&2
    exit 1
  fi
done

# 1. Exact toolchain (clang build 15071444)
if [[ ! -x "$TOOLCHAIN_DIR/bin/clang" ]]; then
  mkdir -p "$TOOLCHAIN_DIR"
  echo "== fetching toolchain: clang-r596125 build 15071444 =="
  curl -fSL "$TOOLCHAIN_URL" | tar -xz -C "$TOOLCHAIN_DIR"
fi
export PATH="$TOOLCHAIN_DIR/bin:$PATH"
clang --version | head -1
clang --version | head -1 | grep -q 'Android (15071444' \
  || { echo 'FATAL: wrong clang build (want 15071444)' >&2; exit 1; }

# 2. Kernel sources at the exact vermagic commit
if [[ ! -d "$KERNEL_DIR/.git" ]]; then
  mkdir -p "$KERNEL_DIR"
  git -C "$KERNEL_DIR" init -q
  git -C "$KERNEL_DIR" remote add origin "$KERNEL_REPO"
  git -C "$KERNEL_DIR" -c protocol.version=2 fetch -q --depth=1 origin "$KERNEL_SHA"
  git -C "$KERNEL_DIR" checkout -q FETCH_HEAD
fi
git -C "$KERNEL_DIR" rev-parse HEAD | grep -q "^$KERNEL_SHA" \
  || { echo "FATAL: kernel tree is not at $KERNEL_SHA" >&2; exit 1; }

# 3. Vermagic suffix without git: .scmversion short-circuits setlocalversion
#    (identical result to `git describe` on a tagless depth-1 clone).
printf '%s' '-g9f007fac27dc' > "$KERNEL_DIR/.scmversion"

# 4. Config: the /proc/config.gz snapshot must reproduce byte-identically
mkdir -p "$OUT_DIR"
cp "$STOCK_CONFIG" "$OUT_DIR/.config"
MAKEARGS=(ARCH=arm64 LLVM=1 LLVM_IAS=1 LD=ld.lld CLANG_TRIPLE=aarch64-linux-gnu- TARGET_BOARD_PLATFORM=msmnile)
make -C "$KERNEL_DIR" O="$OUT_DIR" "${MAKEARGS[@]}" olddefconfig
if ! diff -q "$OUT_DIR/.config" "$STOCK_CONFIG" >/dev/null; then
  echo 'FATAL: olddefconfig did not reproduce the stock config byte-identically' >&2
  diff "$OUT_DIR/.config" "$STOCK_CONFIG" | head -20 >&2 || true
  exit 1
fi
echo "config: IDENTICAL to stock"

# 5. Full in-tree build. vmlinux is required: it generates Module.symvers,
#    the source of the module's 412 __versions CRCs. ThinLTO covers vmlinux
#    AND the module (wlan.lto.o) on this tree.
echo "== building vmlinux + modules (${JOBS} jobs) =="
make -C "$KERNEL_DIR" O="$OUT_DIR" "${MAKEARGS[@]}" -j"$JOBS" vmlinux modules

KREL="$(cat "$OUT_DIR/include/config/kernel.release")"
echo "kernel.release: $KREL"
[[ "$KREL" == "$EXPECTED_RELEASE" ]] \
  || { echo "FATAL: kernel.release != $EXPECTED_RELEASE" >&2; exit 1; }

BUILT="$OUT_DIR/drivers/staging/qcacld-3.0/wlan.ko"
[[ -f "$BUILT" ]] || { echo "FATAL: $BUILT missing" >&2; exit 1; }

# 6. LOS packaging strip: stock ships without STT_FILE symbols.
#    llvm-strip --strip-debug reproduces the stock symbol profile exactly
#    (26,096 symtab entries; --strip-unneeded would over-strip LOCAL
#    FUNC/OBJECT).
"$TOOLCHAIN_DIR/bin/llvm-strip" --strip-debug "$BUILT"

FINAL="$WORK_DIR/qca_cld3_wlan.ko"
cp "$BUILT" "$FINAL"
echo "== built: $FINAL =="
sha256sum "$FINAL"
echo "stock SHA-256 (reference, not expected to match bit-exactly): $STOCK_SHA256"

# 7. Structural parity check. Against a stock module dump if provided:
#      STOCK_KO=/path/to/qca_cld3_wlan.ko scripts/build/build_guacamole_gate1.sh
#    otherwise against the committed stock receipt
#    (stock-artifacts/guacamole/stock_ko_abi.json). Exits non-zero on any
#    section/.modinfo/__versions/symbol-profile difference.
if [[ -n "${STOCK_KO:-}" ]]; then
  python3 "$REPO_ROOT/scripts/build/compare_ko.py" "$FINAL" "$STOCK_KO"
elif [[ -f "$REPO_ROOT/stock-artifacts/guacamole/stock_ko_abi.json" ]]; then
  python3 "$REPO_ROOT/scripts/build/compare_ko.py" \
    --receipt "$REPO_ROOT/stock-artifacts/guacamole/stock_ko_abi.json" "$FINAL"
fi

cat <<'EOF'

== next: on-device load test (root) ==
  adb push qca_cld3_wlan.ko /data/local/tmp/wlan-gate1.ko
  adb shell su -c 'svc wifi disable; sleep 3; rmmod wlan; \
    insmod /data/local/tmp/wlan-gate1.ko && lsmod | grep wlan; svc wifi enable'
  # rollback: rmmod wlan; insmod /vendor/lib/modules/qca_cld3_wlan.ko
EOF
