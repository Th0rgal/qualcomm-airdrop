#!/usr/bin/env bash
# Build & ABI-verify qca_cld3_peach_v2-baseline.ko and qca_cld3_peach_v2-awdl.ko
# for Xiaomi 15 (dada, xiaomi.eu OS3.0.307.0.WOCCNXM, kernel 6.6.118).
set -euo pipefail

REPO_ROOT="${REPO_ROOT:-$(cd "$(dirname "$0")/../.." && pwd)}"
WORK_DIR="${WORK_DIR:-/root/dada-airdrop-build/work}"
OUT_DIR="${OUT_DIR:-$WORK_DIR/out}"
STOCK_DIR="$REPO_ROOT/stock-artifacts/dada"
JOBS="${JOBS:-$(nproc)}"
EXPECTED_VERMAGIC="6.6.118-android15-8-gc44b714366cc-abogki519650608-4k SMP preempt mod_unload modversions aarch64"

mkdir -p "$WORK_DIR/src" "$WORK_DIR/toolchains" "$WORK_DIR/kbuild-out" "$OUT_DIR"

# 1. Fetch AOSP clang-r510928 + build-tools if not present
CLANG_DIR="$WORK_DIR/toolchains/clang-r510928"
BT_DIR="$WORK_DIR/toolchains/build-tools"
PBT_DIR="$WORK_DIR/toolchains/plat-build-tools"

if [[ ! -x "$CLANG_DIR/bin/clang" ]]; then
  echo "[1/6] Fetching AOSP clang-r510928..."
  mkdir -p "$CLANG_DIR"
  curl -fSL "https://android.googlesource.com/platform/prebuilts/clang/host/linux-x86/+archive/refs/heads/main-kernel-build-2024/clang-r510928.tar.gz" \
    | tar -xz -C "$CLANG_DIR"
fi
if [[ ! -d "$BT_DIR/include" ]]; then
  echo "[1b] Fetching kernel build-tools..."
  mkdir -p "$BT_DIR"
  curl -fSL "https://android.googlesource.com/kernel/prebuilts/build-tools/+archive/refs/heads/main/linux-x86.tar.gz" \
    | tar -xz -C "$BT_DIR"
fi
if [[ ! -x "$PBT_DIR/bin/bison" ]]; then
  echo "[1c] Fetching platform build-tools (bison/m4)..."
  mkdir -p "$PBT_DIR/share/bison"
  curl -fSL "https://android.googlesource.com/platform/prebuilts/build-tools/+archive/refs/heads/main-kernel-build-2024/linux-x86.tar.gz" \
    | tar -xz -C "$PBT_DIR"
  curl -fSL "https://android.googlesource.com/platform/prebuilts/build-tools/+archive/refs/heads/main-kernel-build-2024/common/bison.tar.gz" \
    | tar -xz -C "$PBT_DIR/share/bison"
fi

# 2. Clone CLO sources matching 5.2.1.119O + KERNEL.PLATFORM.4.0.r1-11100-kernel.0
clone_tag() {
  local url="$1" tag="$2" dst="$3"
  if [[ ! -d "$dst/.git" ]]; then
    echo "Cloning $url @ $tag -> $dst"
    git clone --depth 1 --branch "$tag" "$url" "$dst"
  fi
}

echo "[2/6] Cloning CLO kernel, WLAN, platform, and dataipa sources..."
clone_tag "https://git.codelinaro.org/clo/la/kernel/qcom.git" "KERNEL.PLATFORM.4.0.r1-11100-kernel.0" "$WORK_DIR/src/kernel-msm"
clone_tag "https://git.codelinaro.org/clo/la/platform/vendor/qcom-opensource/wlan/qcacld-3.0.git" "WLAN.LA.1.0.r1-07500-pakala.0" "$WORK_DIR/src/wlan/qcacld-3.0"
clone_tag "https://git.codelinaro.org/clo/la/platform/vendor/qcom-opensource/wlan/fw-api.git" "WLAN.LA.1.0.r1-07500-pakala.0" "$WORK_DIR/src/wlan/fw-api"
clone_tag "https://git.codelinaro.org/clo/la/platform/vendor/qcom-opensource/wlan/platform.git" "WLAN.LA.1.0.r1-07500-pakala.0" "$WORK_DIR/src/wlan-platform"
clone_tag "https://git.codelinaro.org/clo/la/platform/vendor/opensource/dataipa.git" "LA.VENDOR.15.4.0.r1-15500-pakala.0" "$WORK_DIR/src/dataipa"

if [[ ! -d "$WORK_DIR/src/wlan/qca-wifi-host-cmn/.git" ]]; then
  echo "Cloning qca-wifi-host-cmn @ f0811a2862df2ccc098f8b6124d27a7bc502fb7b..."
  git clone --branch WLAN.LA.1.0.r1-07800-pakala.0 --shallow-since=2025-03-15 \
    "https://git.codelinaro.org/clo/la/platform/vendor/qcom-opensource/wlan/qca-wifi-host-cmn.git" \
    "$WORK_DIR/src/wlan/qca-wifi-host-cmn"
  git -C "$WORK_DIR/src/wlan/qca-wifi-host-cmn" checkout f0811a2862df2ccc098f8b6124d27a7bc502fb7b
fi

ln -sfn ../qca-wifi-host-cmn "$WORK_DIR/src/wlan/qcacld-3.0/cmn"
ln -sfn ../fw-api "$WORK_DIR/src/wlan/qcacld-3.0/api"

# Fetch Xiaomi sun_perf.config + dada_perf.config
for cfg in sun_perf.config dada_perf.config; do
  if [[ ! -f "$STOCK_DIR/$cfg" ]]; then
    curl -fSL "https://raw.githubusercontent.com/MiCode/Xiaomi_Kernel_OpenSource/dada-v-oss/arch/arm64/configs/vendor/$cfg" \
      -o "$STOCK_DIR/$cfg"
  fi
done

# 3. Prepare kernel output directory matching Xiaomi 15 6.6.118 GKI ABI
echo "[3/6] Preparing kbuild-out for 6.6.118-android15-8..."
export PATH="$CLANG_DIR/bin:$PBT_DIR/bin:$BT_DIR/bin:$PATH"
export LD_LIBRARY_PATH="$BT_DIR/lib64:$PBT_DIR/lib64:${LD_LIBRARY_PATH:-}"
export BISON_PKGDATADIR="$PBT_DIR/share/bison"
export M4="$PBT_DIR/bin/m4"
export CC="$CLANG_DIR/bin/clang"
export LD="$CLANG_DIR/bin/ld.lld"

sed -i 's|^SUBLEVEL = .*|SUBLEVEL = 118|' "$WORK_DIR/src/kernel-msm/Makefile"

KBUILD_OUT="$WORK_DIR/kbuild-out"
cp "$STOCK_DIR/boot_ikconfig.config" "$KBUILD_OUT/.config"
cat "$STOCK_DIR/sun_perf.config" "$STOCK_DIR/dada_perf.config" >> "$KBUILD_OUT/.config"

sed -i 's|^CONFIG_LOCALVERSION_AUTO=y|# CONFIG_LOCALVERSION_AUTO is not set|' "$KBUILD_OUT/.config"
sed -i 's|^CONFIG_LOCALVERSION=.*|CONFIG_LOCALVERSION=""|' "$KBUILD_OUT/.config"
sed -i 's|^CONFIG_MODULE_SIG_ALL=y|# CONFIG_MODULE_SIG_ALL is not set|' "$KBUILD_OUT/.config"
sed -i 's|^CONFIG_UNUSED_KSYMS_WHITELIST=.*|CONFIG_UNUSED_KSYMS_WHITELIST=""|' "$KBUILD_OUT/.config"
sed -i 's|^CONFIG_TRIM_UNUSED_KSYMS=y|# CONFIG_TRIM_UNUSED_KSYMS is not set|' "$KBUILD_OUT/.config"
printf '%s\n' '-android15-8-gc44b714366cc-abogki519650608-4k' > "$KBUILD_OUT/localversion-android"

make -C "$WORK_DIR/src/kernel-msm" O="$KBUILD_OUT" \
  ARCH=arm64 LLVM=1 LLVM_IAS=1 LOCALVERSION="" \
  HOSTCC="$CC" HOSTCFLAGS="-I$BT_DIR/include" \
  HOSTLDFLAGS="-L$BT_DIR/lib64 -Wl,-rpath,$BT_DIR/lib64" \
  olddefconfig

make -k -C "$WORK_DIR/src/kernel-msm" O="$KBUILD_OUT" -j"$JOBS" \
  ARCH=arm64 LLVM=1 LLVM_IAS=1 LOCALVERSION="" \
  HOSTCC="$CC" HOSTCFLAGS="-I$BT_DIR/include" \
  HOSTLDFLAGS="-L$BT_DIR/lib64 -Wl,-rpath,$BT_DIR/lib64" \
  prepare scripts || true

"$CC" -E -P -D__KERNEL__ -D__ASSEMBLY__ -DLINKER_SCRIPT \
  -I"$WORK_DIR/src/kernel-msm/arch/arm64/include" -I"$KBUILD_OUT/arch/arm64/include/generated" \
  -I"$WORK_DIR/src/kernel-msm/include" -I"$KBUILD_OUT/include" \
  -include "$WORK_DIR/src/kernel-msm/include/linux/kconfig.h" \
  "$WORK_DIR/src/kernel-msm/scripts/module.lds.S" \
  -o "$KBUILD_OUT/scripts/module.lds"

cp "$STOCK_DIR/Module.symvers" "$KBUILD_OUT/Module.symvers"

DATAIPA_INC="$WORK_DIR/src/dataipa/drivers/platform/msm/include"
echo "Using DATAIPA_INC=$DATAIPA_INC"

# Normalize LF in repo python helpers
sed -i 's/\r$//' "$REPO_ROOT/scripts/build/gen_ddk_kbuild.py" "$REPO_ROOT/scripts/build/verify_ko_abi.py"

build_variant() {
  local name="$1" src_root="$2" out_ko="$3" out_report="$4"
  echo "=== Building $name ==="
  python3 "$REPO_ROOT/scripts/build/gen_ddk_kbuild.py" \
    --qcacld-dir "$src_root/qcacld-3.0" \
    --kernel-src "$WORK_DIR/src/kernel-msm" \
    --kernel-out "$KBUILD_OUT" \
    --wlan-platform-inc "$WORK_DIR/src/wlan-platform/inc" \
    --dataipa-inc "$DATAIPA_INC" \
    --kernelversion "6.6.118" \
    --disable-panic-on-bug

  make -C "$WORK_DIR/src/kernel-msm" O="$KBUILD_OUT" \
    M="$src_root/qcacld-3.0" \
    ARCH=arm64 LLVM=1 LLVM_IAS=1 LOCALVERSION="" \
    KBUILD_MODPOST_WARN=0 \
    -j"$JOBS" modules

  "$CLANG_DIR/bin/llvm-strip" --strip-debug \
    -o "$out_ko" "$src_root/qcacld-3.0/qca_cld3_peach_v2.ko"

  python3 "$REPO_ROOT/scripts/build/verify_ko_abi.py" \
    "$out_ko" \
    --stock-json "$STOCK_DIR/stock_ko_abi.json" \
    --symvers "$STOCK_DIR/Module.symvers" \
    --expected-vermagic "$EXPECTED_VERMAGIC" \
    --ignore-missing-stock "get_hw_country_version,get_hw_version_platform,nf_register_net_hooks,nf_unregister_net_hooks" \
    --out "$out_report"
}

if [[ "${BUILD_BASELINE:-1}" == "1" ]]; then
  echo "[4/6] Gate 1 Baseline build..."
  build_variant baseline "$WORK_DIR/src/wlan" \
    "$OUT_DIR/qca_cld3_peach_v2-baseline.ko" \
    "$OUT_DIR/baseline_abi_report.json"
fi

if [[ "${BUILD_AWDL:-1}" == "1" ]]; then
  echo "[5/6] Gate 2 AWDL patched build..."
  AWDL_SRC="$WORK_DIR/src/wlan-awdl"
  rm -rf "$AWDL_SRC"
  cp -a "$WORK_DIR/src/wlan" "$AWDL_SRC"
  sed -i 's/\r$//' "$REPO_ROOT/patches/0001-qcacld-3.0-sm8750-concurrent-awdl.patch" \
    "$REPO_ROOT/patches/dada/0002-qca-wifi-host-cmn-peach-awdl-mon-coexist-5.2.1.119O.patch"
  git -C "$AWDL_SRC/qcacld-3.0" apply "$REPO_ROOT/patches/0001-qcacld-3.0-sm8750-concurrent-awdl.patch"
  git -C "$AWDL_SRC/qca-wifi-host-cmn" apply "$REPO_ROOT/patches/dada/0002-qca-wifi-host-cmn-peach-awdl-mon-coexist-5.2.1.119O.patch"
  build_variant awdl "$AWDL_SRC" \
    "$OUT_DIR/qca_cld3_peach_v2-awdl.ko" \
    "$OUT_DIR/awdl_abi_report.json"
fi

echo "[6/6] === KERNEL MODULE BUILD COMPLETE ==="
ls -lh "$OUT_DIR"/*.ko
