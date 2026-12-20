#!/system/bin/sh
# READ-ONLY device info collector for the Xiaomi 15 (dada) AWDL build.
# It only READS from the device and writes into /sdcard/dada_collect/.
# Nothing is flashed, loaded, unloaded or modified.
#
# Usage (from PC, phone connected with USB debugging):
#   adb push collect_dada_device_info.sh /data/local/tmp/
#   adb shell su -c "sh /data/local/tmp/collect_dada_device_info.sh"
#   adb pull /sdcard/dada_collect.tar.gz
#
OUT=/sdcard/dada_collect
rm -rf "$OUT" /sdcard/dada_collect.tar.gz
mkdir -p "$OUT/modules" "$OUT/wifi_cfg" "$OUT/partitions"

echo "[1/6] Build / kernel identity"
{
  echo "== uname -a";            uname -a
  echo "== /proc/version";       cat /proc/version
  echo "== getenforce";          getenforce
  for p in ro.product.device ro.product.vendor.device ro.product.model \
           ro.build.fingerprint ro.vendor.build.fingerprint ro.build.version.incremental \
           ro.build.version.security_patch ro.vendor.build.security_patch \
           ro.boot.slot_suffix ro.boot.hwc ro.boot.hwversion ro.miui.region \
           ro.boot.verifiedbootstate ro.boot.flash.locked; do
    echo "$p=$(getprop $p)"
  done
  echo "== root manager"
  ksud -V 2>/dev/null; ksud debug version 2>/dev/null
  ls -la /data/adb/ 2>/dev/null
  ls -la /data/adb/modules/ 2>/dev/null
  magisk -V 2>/dev/null && echo "(magisk present)"
} > "$OUT/info.txt" 2>&1

echo "[2/6] Kernel config + loaded modules"
cat /proc/config.gz > "$OUT/config.gz" 2>/dev/null
cat /proc/modules   > "$OUT/proc_modules.txt" 2>/dev/null
ls -la /sys/module/qca_cld3_peach_v2/ /sys/module/qca_cld3_peach_v2/parameters/ > "$OUT/qca_sysfs.txt" 2>&1
cat /sys/module/qca_cld3_peach_v2/taint > "$OUT/qca_taint.txt" 2>&1
dmesg 2>/dev/null | grep -iE 'wlan|cnss|qca_cld|hdd|peach|icnss|wcn|module' | tail -n 1500 > "$OUT/dmesg_wlan.txt"
cat /proc/cmdline | tr ' ' '\n' | grep -iE 'androidboot\.(hwc|hwversion|hwlevel|product|cpuid|wifi|baseband)|module' > "$OUT/cmdline_filtered.txt" 2>/dev/null

echo "[3/6] Wi-Fi driver and its dependency modules (.ko)"
for d in /vendor_dlkm/lib/modules /vendor/lib/modules /system_dlkm/lib/modules /odm/lib/modules; do
  [ -d "$d" ] || continue
  tag=$(echo "$d" | tr '/' '_')
  ls -la "$d" > "$OUT/modules/ls${tag}.txt" 2>&1
  for f in modules.dep modules.load modules.alias modules.softdep modules.blocklist modules.options; do
    [ -f "$d/$f" ] && cp "$d/$f" "$OUT/modules/${f}${tag}"
  done
done
for n in qca_cld3_peach_v2 cnss2 cnss_utils cnss_nl cnss_prealloc cnss_plat_ipc_qmi_svc \
         hwid cfg80211 mac80211 qmi_helpers rproc_qcom_common qcom_iommu_util ipam \
         sched-walt sched_walt qcom_va_minidump wlan_firmware_service qcom_ramdump; do
  for d in /vendor_dlkm/lib/modules /vendor/lib/modules /system_dlkm/lib/modules /odm/lib/modules; do
    for f in $(find "$d" -name "${n}.ko" 2>/dev/null); do
      tag=$(echo "$d" | tr '/' '_')
      cp "$f" "$OUT/modules/${n}${tag}.ko"
    done
  done
done

echo "[4/6] Wi-Fi config files (ini / bdwlan list)"
for d in /vendor/etc/wifi /odm/etc/wifi /vendor/firmware/wlan /vendor/firmware_mnt/image; do
  [ -d "$d" ] || continue
  tag=$(echo "$d" | tr '/' '_')
  ls -laR "$d" > "$OUT/wifi_cfg/ls${tag}.txt" 2>&1
done
for f in $(find /vendor/etc/wifi /odm/etc/wifi -name 'WCNSS_qcom_cfg.ini' 2>/dev/null); do
  cp "$f" "$OUT/wifi_cfg/$(echo "$f" | tr '/' '_')"
done

echo "[5/6] Read-only copy of the running boot / vendor_boot images (no personal data)"
SLOT=$(getprop ro.boot.slot_suffix)
for part in boot init_boot vendor_boot; do
  src=/dev/block/by-name/${part}${SLOT}
  [ -e "$src" ] || src=/dev/block/bootdevice/by-name/${part}${SLOT}
  if [ -e "$src" ]; then
    dd if="$src" of="$OUT/partitions/${part}${SLOT}.img" bs=4194304 2>/dev/null
  fi
done

echo "[6/6] Hashing + packing"
( cd "$OUT" && find . -type f ! -name SHA256SUMS.txt -exec sha256sum {} \; > SHA256SUMS.txt )
( cd /sdcard && tar -czf dada_collect.tar.gz dada_collect )
ls -la /sdcard/dada_collect.tar.gz
echo "Done. Pull it with:  adb pull /sdcard/dada_collect.tar.gz"
