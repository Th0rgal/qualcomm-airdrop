#!/usr/bin/env bash
# Assemble a flashable RAM-only Magisk / KernelSU / APatch module zip for Xiaomi 15 (dada).
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
MOD_SRC="$REPO_ROOT/magisk-module"
BUILD_OUT="${BUILD_OUT:-$REPO_ROOT/dist}"

KO_PATH="${KO_PATH:-$BUILD_OUT/qca_cld3_peach_v2-awdl.ko}"
OWLY_PATH="${OWLY_PATH:-$BUILD_OUT/owly-aarch64-musl}"
APK_PATH="${APK_PATH:-$BUILD_OUT/xiaomi15-airdrop.apk}"
OUT_ZIP="${OUT_ZIP:-$BUILD_OUT/xiaomi15-dada-airdrop-OS3.0.307.0-k6.6.118-magisk.zip}"

for req in "$KO_PATH" "$OWLY_PATH" "$APK_PATH"; do
  if [[ ! -f "$req" ]]; then
    echo "ERROR: Missing required artifact: $req" >&2
    exit 1
  fi
done

STAGE_DIR="$(mktemp -d "${TMPDIR:-/tmp}/xiaomi15-airdrop-magisk.XXXXXX")"
trap 'rm -rf "$STAGE_DIR"' EXIT

cp -a "$MOD_SRC/." "$STAGE_DIR/"
mkdir -p "$STAGE_DIR/bin"
cp "$KO_PATH" "$STAGE_DIR/qca_cld3_peach_v2-awdl.ko"
cp "$OWLY_PATH" "$STAGE_DIR/bin/owly"
cp "$APK_PATH" "$STAGE_DIR/xiaomi15-airdrop.apk"

# Guarantee LF line endings for all shell scripts and metadata files
for tf in \
  "$STAGE_DIR/META-INF/com/google/android/update-binary" \
  "$STAGE_DIR/META-INF/com/google/android/updater-script" \
  "$STAGE_DIR/customize.sh" \
  "$STAGE_DIR/service.sh" \
  "$STAGE_DIR/uninstall.sh" \
  "$STAGE_DIR/module.prop" \
  "$STAGE_DIR/sepolicy.rule" \
  "$STAGE_DIR/bin/airdropctl" \
  "$STAGE_DIR/bin/airdropd"; do
  sed -i 's/\r$//' "$tf"
done

chmod 0755 \
  "$STAGE_DIR/META-INF/com/google/android/update-binary" \
  "$STAGE_DIR/customize.sh" \
  "$STAGE_DIR/service.sh" \
  "$STAGE_DIR/uninstall.sh" \
  "$STAGE_DIR/bin/owly" \
  "$STAGE_DIR/bin/airdropctl" \
  "$STAGE_DIR/bin/airdropd"
chmod 0644 \
  "$STAGE_DIR/META-INF/com/google/android/updater-script" \
  "$STAGE_DIR/module.prop" \
  "$STAGE_DIR/sepolicy.rule" \
  "$STAGE_DIR/qca_cld3_peach_v2-awdl.ko" \
  "$STAGE_DIR/xiaomi15-airdrop.apk"

(
  cd "$STAGE_DIR"
  sha256sum qca_cld3_peach_v2-awdl.ko bin/owly bin/airdropctl bin/airdropd xiaomi15-airdrop.apk service.sh customize.sh sepolicy.rule module.prop > SHA256SUMS.txt
)
chmod 0644 "$STAGE_DIR/SHA256SUMS.txt"

mkdir -p "$(dirname "$OUT_ZIP")"
rm -f "$OUT_ZIP"

python3 - "$STAGE_DIR" "$OUT_ZIP" <<'PY'
import os
import stat
import sys
import zipfile

stage_dir, out_zip = sys.argv[1], sys.argv[2]

entries = []
for root, dirs, files in os.walk(stage_dir):
    dirs.sort()
    files.sort()
    for name in files:
        full = os.path.join(root, name)
        rel = os.path.relpath(full, stage_dir).replace(os.sep, "/")
        entries.append((full, rel))

with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for full, rel in entries:
        st = os.stat(full)
        mode = stat.S_IMODE(st.st_mode)
        zi = zipfile.ZipInfo(rel, date_time=(2026, 12, 4, 0, 0, 0))
        zi.create_system = 3  # Unix
        zi.external_attr = (stat.S_IFREG | mode) << 16
        zi.compress_type = zipfile.ZIP_DEFLATED
        with open(full, "rb") as fh:
            zf.writestr(zi, fh.read())

print(f"Packaged {len(entries)} files -> {out_zip}")
PY

sha256sum "$OUT_ZIP"
ls -lh "$OUT_ZIP"
