# OnePlus 7 Pro (`guacamole`) — Device Research & Gate 0 Findings

Status: **Gate 0 complete — patched-module port (Gates 1–2) in progress.**

| | |
|---|---|
| Device | OnePlus 7 Pro (GM1911, codename `guacamole`) |
| SoC | Qualcomm SM8150 (`msmnile`) |
| Wi-Fi | WCN3998 (`genoa`), qcacld-3.0 (Lithium generation) |
| OS | LineageOS 24.0-20261116-NIGHTLY (Android 17), Magisk root |
| Kernel | `4.14.357-openela-perf-g9f007fac27dc` |
| Kernel source | LineageOS `android_kernel_oneplus_sm8150`, lineage-24.0 branch — sources at the exact vermagic commit (`9f007fac27dc`) fetchable and verified |
| Stock module | `/vendor/lib/modules/qca_cld3_wlan.ko`, vermagic `4.14.357-openela-perf-g9f007fac27dc SMP preempt mod_unload modversions aarch64`, `con_mode=0` (default profile) |
| Module SHA-256 | `f9235e49f7bb6a6c221b0cf5a23ceeeeea13a78bb4bf75334d5c7f916719e835` (Gate 1 build-parity target) |

## Why this port is interesting

- **First 4.14-kernel target** (Razr / dada are 6.6) and the **oldest qcacld-3.0 vintage** in the project — a real test of how far the patch set stretches across qcacld generations.
- **First non-SM8750 SoC**; WCN3998 is a Lithium-generation chip with a different firmware/WMI surface than WCN7851.
- All WMI primitives the patch needs are present in the 4.14 tree at the exact running-kernel commit: the NDI vdev type (`WMI_VDEV_TYPE_NDI`, used throughout `core/wma` — the NDI/NDP machinery ships in this qcacld vintage), `WMI_VDEV_ADD_MAC_ADDR_TO_RX_FILTER_CMDID` with its `wmi_send_set_mac_addr_rx_filter_cmd()` TLV implementation, and WMI mgmt-TX with tx params.
- Kernel config (see `stock-artifacts/guacamole/kernel.config`): `CONFIG_CFG80211=y`, `CONFIG_NL80211_TESTMODE=y` (the `cfg80211_ops` layout-parity requirement from the Razr port), `CONFIG_MAC80211` not set.

## Gate 0 findings (stock driver + firmware)

Probes: `scripts/probe_guacamole_tx.py` and `scripts/probe_guacamole_rx.py`, run on-device from `/data/local/tmp` (root). No `/vendor` writes; everything is read-only nl80211.

### TX — blocked in kernel core; patched module required (expected)

Measured live (wlan0 = STA, associated; p2p0 = P2P_DEVICE, down):

| Test | Interface | Result |
|---|---|---|
| `MGMT_TX` AWDL action frame (category 127, OUI `00:17:f2`) | wlan0 (STA) | `ENOTCONN (107)` |
| `MGMT_TX` AWDL action frame | p2p0 (P2P_DEVICE) | `START_P2P_DEVICE` → `ENOTSUP (95)`, then `ENETDOWN (100)` |
| `CMD_FRAME` QoS Data frame | wlan0 | `EINVAL (22)` |

Root cause verified in the exact running-kernel source (`net/wireless/mlme.c` @ `9f007fac27dc`): `cfg80211_mlme_mgmt_tx` rejects category-127 action frames on every usable iftype — STA/P2P_CLIENT hit the BSSID-match `ENOTCONN` gate, P2P_DEVICE/NAN fall through to `EOPNOTSUPP`. `CMD_FRAME` data TX is mgmt-only. This matches the project note that stock host `cfg80211_mgmt_tx` blocks `00:17:f2`; the patch routes TX through the NDI self-peer via WMI instead.

### RX — blocked twice over; patched module required

1. **The action-frame registration slot is permanently held.** 4.14's `cfg80211_mlme_register_mgmt` rejects any registration whose match prefix-collides with an existing one on the same wdev. Registering action frames on wlan0 returns `EALREADY (114)` for match-all **and** for a category-specific `0x7f` prefix — the running wpa_supplicant holds a catch-all action registration on the STA wdev.
2. **Other-BSS frames are not delivered on the STA vdev.** Control experiment: probe-request registration (no supplicant collision) succeeds, yet 8s of idle listening on the associated, busy channel delivered **0 frames** — other-BSS RX filtering is active. The patch's `hdd_awdl_set_other_bss_flags()` exists precisely for this.
3. **Monitor iftype via `NEW_INTERFACE` is pktcapture-gated.** At `9f007fac27dc`, `__wlan_hdd_add_virtual_intf` maps `NL80211_IFTYPE_MONITOR → QDF_MONITOR_MODE`, but the monitor path (`wlan_hdd_add_monitor_check`) is gated on `cds_is_pktcapture_enabled()`; otherwise the mode is coerced to a plain STA session. The patch creates its own monitor netdev instead, so this is moot.
4. **ROC mechanics are healthy.** 900 ms `REMAIN_ON_CHANNEL` cycles are accepted on the STA vdev on 5220, 5745 and 2437 MHz with the STA staying associated — no SSR, no disconnect. Good sign for Gate 2 off-channel coexistence (AWDL channel 149/44 + home channel MCC).

### Verdict

Stock nl80211 can neither send nor receive AWDL traffic on this platform — **both directions require the patched module** (NDI vdev + monitor netdev + WMI bridge), the same architecture as Razr/dada. All required WMI primitives are present in the 4.14 tree, and the kernel-side parity requirements (`CONFIG_NL80211_TESTMODE`) are met.

## Plan

- [x] Gate 0 — stock feasibility probes (this document, `scripts/probe_guacamole_*.py`)
- [ ] Gate 1 — stock-identical `qca_cld3_wlan.ko` build from `9f007fac27dc` (target SHA-256 above). Module is built with `modversions`, so the exported-symbol CRCs must match; plan is to reuse the upstream `extract_*_stock.py` approach (reconstruct `Module.symvers` from the stock module's `__versions` section, falling back to sourcing one from the LineageOS build).
- [ ] Gate 2 — port patch set `0001` + `0002` to the 4.14 qcacld-3.0 tree
- [ ] Gate 3 — end-to-end `owly` on `awdlmon0` against iPhone/iPad
