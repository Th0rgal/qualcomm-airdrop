# qualcomm-airdrop

**Native Apple AirDrop (AWDL) on rooted Qualcomm Android phones — stock Wi-Fi firmware, zero `/boot` or `/vendor` modifications, SELinux Enforcing, regular Wi-Fi stays connected.**

![iPhone AirDropping to Motorola Razr 60 Ultra](docs/assets/airdrop-demo.jpg)

- **Qualcomm `qcacld-3.0` chips** (FastConnect 6900 / 7800 / 7900) — full bidirectional send & receive with iPhone and Mac.
- **Root required** (Magisk / KernelSU) — patched `.ko` is loaded strictly in RAM from `/data`; a reboot always restores stock Wi-Fi.
- **Tested today on** Motorola **Razr 60 Ultra** (SM8750 / WCN7851 `peach_v2`, Android 15) against iPhone Air, iPhone 13 mini, and Apple-silicon MacBook Air.

---

## Will it work on my phone?

| Device | SoC / Wi-Fi Chip | OS / Kernel | Status | Notes |
|---|---|---|---|---|
| **Motorola Razr 60 Ultra** (`leap_geuw`) | SM8750 / WCN7851 (`peach_v2`) | Android 15 (`6.6.46`) | ✅ Working | [Prebuilt v1.0.0 release](../../releases) |
| **OnePlus 7 Pro** (`guacamole`) | SM8150 / WCN3998 (`genoa`) | LineageOS 24 / Android 17 (`4.14.357`) | 🧪 In progress | [Gates 0–2: vdevless concurrent AWDL validated on-device](docs/devices/guacamole.md) — first 4.14-kernel port |
| *Your Qualcomm phone* | *WCN6855 / WCN7850 / WCN7851 (`qcacld-3.0`)* | *Android 13–16* | 🧪 Untested | **Run Gate 0 below & PR your device!** |

### 2-Minute Gate 0 Quickstart (Firmware Feasibility Check)

Before compiling anything, verify over `adb` (root) that your phone runs `qcacld-3.0` and whether its stock firmware accepts Apple `00:17:f2` Action frames, unassociated `0x0088` QoS Data, and `WMI_VDEV_ADD_MAC_ADDR_TO_RX_FILTER_CMDID` hardware ACKs:

```sh
# 1. Read-only recon: confirms qcacld-3.0 module, /proc/config.gz, NDI/DBS & firmware capabilities
./scripts/gate0/razr_recon.sh

# 2. Push the safe nl80211 probe (never calls NEW_INTERFACE) and test raw AWDL frames
adb push scripts/gate0/nl80211_safe_probe.py /data/local/tmp/
adb shell 'su -c "python3 /data/local/tmp/nl80211_safe_probe.py --mode list"'
adb shell 'su -c "python3 /data/local/tmp/nl80211_safe_probe.py --iface wlan0 --mode action --freqs 5220,5745,2437 --count 10"'
adb shell 'su -c "python3 /data/local/tmp/nl80211_safe_probe.py --iface wlan0 --mode data   --freqs 5220,5745,2437 --count 10"'
```

*(Note: stock `qcacld-3.0` often blocks `00:17:f2` in host `cfg80211_mgmt_tx` — our kernel patch bypasses the host check and routes TX through the NDI self-peer with `WMI_VDEV_ADD_MAC_ADDR_TO_RX_FILTER_CMDID` armed for hardware 802.11 ACKs. See [`docs/AWDL-SPEC.md`](docs/AWDL-SPEC.md) for the exact Gate 0 criteria.)*

---

## How it works

```
┌──────────────────────────────────────────────────────────────────────────┐
│  Android App  : BLE Continuity 0x004C (type 0x05) wake + QS Tile + Share │
├──────────────────────────────────────────────────────────────────────────┤
│  owly + airdropd/ctl : AWDL TAP (awdl0) + mDNS + HTTPS/TLS server :8771  │
├──────────────────────────────────────────────────────────────────────────┤
│  RAM-only qcacld-3.0 patches : awdlndi0 + awdlmon0 + raw TX bypass       │
│                                + HW RX MAC filter (WMI ACK)              │
├──────────────────────────────────────────────────────────────────────────┤
│  Stock Qualcomm Wi-Fi FW (unmodified) : wlan0 DBS stays connected        │
└──────────────────────────────────────────────────────────────────────────┘
```

Inspect the kernel diffs directly:
- [`patches/0001-qcacld-3.0-sm8750-concurrent-awdl.patch`](patches/0001-qcacld-3.0-sm8750-concurrent-awdl.patch) — concurrent NDI + monitor vdevs, raw `00:17:f2` Action + `0x0088` QoS Data TX bypass, `WMI_VDEV_ADD_MAC_ADDR_TO_RX_FILTER_CMDID` HW ACK filter, MAC-slot lifecycle & `awdl_*` sysfs tunables.
- [`patches/0002-qca-wifi-host-cmn-peach-awdl-mon-coexist.patch`](patches/0002-qca-wifi-host-cmn-peach-awdl-mon-coexist.patch) — monitor-mode coexistence on `peach` while preserving `wlan0` STA RXDMA offsets.
- [`patches/0003`–`0006`](patches/) — `omdrop-owl` static musl build, Android FUSE `renameat2` fallback, `owly standalone` (no D-Bus/`nl80211`), QoS Data framing, and Android IPv6 policy routing.
- [`patches/0007-qcacld-3.0-guacamole-concurrent-awdl.patch`](patches/0007-qcacld-3.0-guacamole-concurrent-awdl.patch) — OnePlus 7 Pro / WCN3998 (4.14 **LL datapath**): **vdevless** `awdlmon0` — no FW monitor vdev (its OTHER_BSS mgmt-rx flood exhausts the firmware every ~200–270 frames); RX via the p2p MAC RX filter → WMI mgmt-rx → radiotap, TX via the NDI mgmt-TX bridge.

---

## Porting to another Qualcomm device

1. **Pull OEM kernel + WLAN sources** (`qcacld-3.0` + `qca-wifi-host-cmn`, published by Motorola, Xiaomi, OnePlus, etc.) and your phone's `/proc/config.gz`.
2. **Run [`scripts/gate0/`](scripts/gate0/)** (go/no-go check for `qcacld-3.0`, NDI/DBS concurrency, and raw frame capabilities).
3. **Apply the 2 kernel patches** ([`0001`](patches/0001-qcacld-3.0-sm8750-concurrent-awdl.patch) and [`0002`](patches/0002-qca-wifi-host-cmn-peach-awdl-mon-coexist.patch)) and adapt hunks to your driver version, chipset (`peach`, `kiwi`, `hamilton`…), and DBS policy.
4. **Match stock kernel ABI** (`modversions` CRCs + struct layouts via [`scripts/build/verify_ko_abi.py`](scripts/build/verify_ko_abi.py)). **Watch out for vendor config fragments:** on the Razr, a missing `CONFIG_NL80211_TESTMODE=y` shrank `struct cfg80211_ops` by 16 bytes (1032 → 1016 B), shifting every ops pointer after `.testmode_cmd` and causing `wiphy_register()` to fail with `-EINVAL` (surfaced as `-EIO` in `__hdd_soc_probe`).
5. **`insmod` in RAM from `/data/local/tmp/`** (never overwrite `/vendor` or `/boot`), verify concurrent `wlan0` + `awdl0`, and **open a PR adding your device to the table above!**

---

## Install & Build (Razr 60 Ultra, Android 15 `V2VL35.42-*`)

**Prebuilt install:**
1. Root with Magisk (or KernelSU) and download `razr-airdrop-magisk-v1.0.0.zip` + `razr-airdrop.apk` from [Releases](../../releases) (verify `SHA256SUMS`).
2. Flash the zip in Magisk, reboot, install the APK, grant Superuser + Nearby/Bluetooth permissions, and add the **AirDrop** Quick Settings tile (*Off*, *Ask*, *Auto-accept*, *Send only*).
3. CLI (root): `airdropctl status | set-mode auto | set-config --channel 44 | browse 10 | send --to <name> file…`

*(The `.ko` only loads on the exact kernel/vendor build it was compiled against — rebuild after an OTA update.)*

**Build from source:**
```sh
scripts/build/build_all.sh            # fetches clang-r510928 + Motorola sources, builds & ABI-verifies .ko
scripts/build/build_owly.sh           # clones omdrop-owl, applies patches, static aarch64-musl build
scripts/build/build_android_apk.sh
scripts/build/package_magisk_module.sh
```

---

## Known Limitations

- **Slower than iPhone↔iPhone:** data traverses a monitor vdev + userspace TAP without firmware Block-Ack / A-MPDU aggregation, and reply frames currently go out at legacy rates (`awdl_phy=0`).
- **Fixed-channel discovery latency:** the phone announces on a single configured channel (e.g., Ch 44 EU / Ch 149 US) instead of dynamically following the peer's AWDL channel sequence, so iPhones can take a few seconds to spot it.
- **No simultaneous SoftAP hotspot:** WCN7851's policy manager cannot run SoftAP and the AWDL monitor vdev at the same time.

For deep field notes, verified transfer receipts, and the throughput roadmap (VHT TX rates, channel-sequence tracking, NDI firmware-peer data path), see **[`docs/NOTES.md`](docs/NOTES.md)** and **[`docs/AWDL-SPEC.md`](docs/AWDL-SPEC.md)**.

---

## Credits & License

- AWDL / AirDrop userspace built on **[`t4t5/omdrop-owl`](https://github.com/t4t5/omdrop-owl)** (MIT) and the **[`seemoo-lab/owl`](https://github.com/seemoo-lab/owl)** / [Open Wireless Link](https://owlink.org/) research (SEEMOO, TU Darmstadt).
- Kernel patches modify Qualcomm `qcacld-3.0` / `qca-wifi-host-cmn` (GPL-2.0 / ISC dual-licensed source as shipped by Motorola).
- **License:** Original scripts, Magisk module, and Android app in this repo are **MIT**; kernel patches are **GPL-2.0** matching the files they modify.
- Apple, AirDrop, and AWDL are trademarks of Apple Inc. Independent interoperability project, unaffiliated with Apple, Qualcomm, or Motorola.
