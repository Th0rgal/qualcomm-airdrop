# OnePlus 7 Pro (`guacamole`) — Device Research & Gates 0–1 Findings

Status: **Gates 0–2 complete — vdevless concurrent AWDL (patch `0007`) validated on-device (T1–T5) — Gate 3 (`owly` end-to-end) next.**

| | |
|---|---|
| Device | OnePlus 7 Pro (GM1911, codename `guacamole`) |
| SoC | Qualcomm SM8150 (`msmnile`) |
| Wi-Fi | WCN3998 (`genoa`), qcacld-3.0 (Lithium generation) |
| OS | LineageOS 24.0-20261116-NIGHTLY (Android 17), Magisk root |
| Kernel | `4.14.357-openela-perf-g9f007fac27dc` |
| Kernel source | LineageOS `android_kernel_oneplus_sm8150`, lineage-24.0 branch — sources at the exact vermagic commit (`9f007fac27dc`) fetchable and verified |
| Stock module | `/vendor/lib/modules/qca_cld3_wlan.ko`, vermagic `4.14.357-openela-perf-g9f007fac27dc SMP preempt mod_unload modversions aarch64`, `con_mode=0` (default profile) |
| Module SHA-256 | stock: `f9235e49f7bb6a6c221b0cf5a23ceeeeea13a78bb4bf75334d5c7f916719e835` — Gate 1 rebuild is structurally identical (see below; bit-exact SHA-256 is unattainable across build machines, explained there) |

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

## Gate 1 — stock-identical `qca_cld3_wlan.ko`: PASSED (on-device, 2026-12-09)

Build: `scripts/build/build_guacamole_gate1.sh` · verification: `scripts/build/compare_ko.py` (generic built-vs-stock comparator with receipt mode) · receipt: `stock-artifacts/guacamole/stock_ko_abi.json`

Every input is pinned to what the stock module itself records:

| Input | Value |
|---|---|
| Kernel source | LineageOS `android_kernel_oneplus_sm8150` @ `9f007fac27dce21d29d8230753b71d5634b8a00e` — the exact vermagic commit (fetch by full 40-char SHA; GitHub rejects the 12-char abbreviation) |
| Toolchain | AOSP `clang-r596125` **build 15071444** (prebuilts @ `android-17.0.0_r1`, llvm-project `de03d430485c…`) — the exact build recorded in the stock module's `.comment` |
| Config | the `/proc/config.gz` snapshot (`stock-artifacts/guacamole/kernel.config`) — reproduces **byte-identically** through `olddefconfig` |
| Make | LOS flags: `ARCH=arm64 LLVM=1 LLVM_IAS=1 LD=ld.lld CLANG_TRIPLE=aarch64-linux-gnu- TARGET_BOARD_PLATFORM=msmnile`; full in-tree `vmlinux modules` |
| Vermagic | `include/config/kernel.release` = `4.14.357-openela-perf-g9f007fac27dc` — exact. A `.scmversion` file containing `-g9f007fac27dc` short-circuits `setlocalversion`, so no git history is needed for the suffix |

Two platform requirements discovered along the way:

- **The build tree must be case-sensitive.** The 4.14 tree contains 12 case-colliding file pairs (`xt_DSCP.c` vs `xt_dscp.c`, …) whose objects are built into vmlinux; on macOS the kernel tree and the `O=` directory must live on a case-sensitive volume (the build script probes for this and aborts otherwise).
- **A full in-tree build is required, not an out-of-tree module build.** The module is built with `modversions` and its 412 imported-symbol CRCs come from `Module.symvers`, which only a `vmlinux` build generates. genksyms recomputes identical CRCs from identical source, so reconstructing `Module.symvers` from the stock `__versions` section is unnecessary when building at the exact commit.

### Parity results (rebuilt vs stock)

| Check | Result |
|---|---|
| `kernel.release` / vermagic | exact match |
| `.modinfo` (14 entries: name, vermagic, depends, …) | identical |
| `.comment` (compiler identity) | byte-identical |
| `__versions` (modversions CRC map) | **412/412 symbols, 0 CRC mismatches** |
| ELF sections | **37/37, all size-identical** |
| Symbol table | **identical profile** — 26,096 entries, per-bind/type counts equal |
| SHA-256 | differs — by design, see below |

- **The LOS packaging strip is `llvm-strip --strip-debug`.** The raw build carries 532 `STT_FILE` symbols that the stock module doesn't have; `--strip-debug` removes exactly those and reproduces the stock `.symtab`/`.strtab`/`.shstrtab` sizes. `--strip-unneeded` over-strips (drops LOCAL FUNC/OBJECT) and is wrong.
- **Bit-exactness across build machines is unattainable — and irrelevant.** The only name-level delta left is a perfect 1:1 rename set: 453 symbols whose ThinLTO-promoted names carry a `.llvm.<module-hash>` suffix (195 `.str.N.llvm.*` string constants + 258 others). That hash derives from module identity on the LOS build farm, so it necessarily differs per machine — same code, same section sizes, same symbol counts, no functional effect. This is why the pass criterion is structural parity (`compare_ko.py`), not SHA-256 equality.

Raw build: `b7cbb106…` (11,602,792 bytes). After the packaging strip: `c9e3948a…` — the artifact that was load-tested.

### On-device load test (root; `/data/local/tmp` only, no `/vendor` writes)

```sh
svc wifi disable
rmmod wlan                             # clean unload (IPA/green_ap/serialization deinit in dmesg)
insmod /data/local/tmp/wlan-gate1.ko   # accepted: vermagic + all 412 CRC checks pass,
                                       # driver initializes (wlan_hdd_state, major 472)
svc wifi enable                        # re-associates, DHCP lease, traffic flows
```

Rollback (`rmmod wlan && insmod /vendor/lib/modules/qca_cld3_wlan.ko`) is clean and WiFi comes back on the stock module. The rebuilt module drives the WCN3998 as a daily driver — Gate 1's criterion (loads from `/data/local/tmp` with the driver fully functional) is met with margin.

## Gate 2 — concurrent AWDL port (vdevless): PASSED (on-device, 2026-12-09)

Patch: [`patches/0007-qcacld-3.0-guacamole-concurrent-awdl.patch`](../../patches/0007-qcacld-3.0-guacamole-concurrent-awdl.patch) — applies at `drivers/staging/qcacld-3.0/` of the `9f007fac27dc` tree · full design & load-test log: [`guacamole-gate2-design.md`](guacamole-gate2-design.md)

### Why 0001 + 0002 could not be reused as-is

- guacamole's `qca_cld3_wlan.ko` is the **legacy OL / HTT-LL datapath** (`CONFIG_LL_DP_SUPPORT` + `CONFIG_MCL`; the qca-wifi-host-cmn `dp/wifi3.0` Lithium code is not compiled) — patch **0002 has no target on this chipset** (no `dp_mon_filter_*` / `dp_pdev_set_advance_monitor_filter`).
- `CONFIG_WLAN_FEATURE_PKT_CAPTURE` is off and the QCA6290+ monitor helpers (`hdd_enable_monitor_mode` & co.) are no-op stubs in this qcacld vintage, so the 0001 monitor lifecycle was rebuilt on 4.14 stock APIs (`hdd_open_adapter()` + `wlan_mon_drv_ops` swap-in, `hdd_start_adapter()`).

### Architecture (0007) — vdevless by design

- **awdlndi0** — NDI vdev created at `awdl_enable=1`: self-peer + WMI mgmt-TX for raw AWDL Action/QoS Data TX; carries the `WMI_VDEV_ADD_MAC_ADDR_TO_RX_FILTER_CMDID` p2p MAC RX filter for hardware 802.11 ACKs.
- **awdlmon0** — **no FW monitor vdev, no SME monitor session**: a plain AF_PACKET capture/TX netdev (`ieee802.11/radiotap`). `ip link set awdlmon0 up` is a pure netdev-state operation.
- **RX**: p2p MAC RX filter → WMI mgmt-rx event → `wma_awdl_mon_rx_fwd()` radiotap synthesis → awdlmon0 (channel-gated, `rx_fwd` counter).
- **TX**: `hdd_awdl_mon_xmit` → `wma_awdl_bridge_xmit` → NDI self-peer WMI mgmt-TX (A-MSDU aggregation, HW-ACK via the same RX filter).
- v7 defaults: `awdl_open_bits=0 awdl_arm_at_enable=1 awdl_mon_ring=0 awdl_mon_vdev=0` — a bare `insmod` is the full configuration.

### The load-test finding that shaped it: the FW monitor vdev kills the firmware

Bisected empirically across v3–v6 and T1–T4 (full matrix in the design log):

| Configuration | Result |
|---|---|
| HTT rx-ring monitor flags armed at load (v3) | FW crash ~2 s after monitor bring-up |
| FW monitor vdev, ring off (v5/v6) | FW crash every **~200–270 delivered frames** |
| **No monitor vdev — RX filter path only (T1–T4)** | **243 + 286 frames sustained, zero crashes** (incl. MCC: STA 2437 + AWDL 5220) |

The monitor vdev's OTHER_BSS mgmt-rx capture was both the crash driver and the 14–40 fps delivery volume. The p2p MAC RX filter delivers ambient AWDL traffic crash-free at sustained volume (~0.3–1 fps idle, ~12 fps bursts with an active share-sheet peer), so v7 drops the monitor vdev entirely. The v6 monitor-vdev path remains available for diagnosis (`insmod … awdl_mon_vdev=1 awdl_open_bits=3`).

### T5 — v7 on-device validation: PASS

- v7 defaults confirmed after bare `insmod`; `awdl_enable=1` arms bridge + RX filter vdev-free; **vdevless ifup** (state UP, `link/ieee802.11/radiotap`, queue woke) with **zero** monitor-vdev starts
- **tcpdump captures on the UP awdlmon0** (34 packets, proper radiotap: 5220 MHz, 11a, dBm signal/noise) — the `owly` prerequisite
- Mid-dwell ifdown keeps RX armed (bridge lifecycle belongs to `awdl_enable`); live `awdl_freq` re-arm (2437→5220) works; disable / rmmod / rollback all crash-free, 48/48 STA pings

### Runtime recipe (root; `/data/local/tmp` only)

```sh
svc wifi disable && rmmod wlan
insmod /data/local/tmp/wlan.ko                     # v7 defaults: vdevless
svc wifi enable                                    # STA re-associates (~30–40 s)
echo 5220 > /sys/module/wlan/parameters/awdl_freq  # peer channel (ch 44; MCC with the STA is proven)
echo 1 > /sys/module/wlan/parameters/awdl_enable   # awdlndi0 + awdlmon0, arms TX bridge + RX filter
ip link set awdlmon0 up                            # plain capture/TX handle — no FW vdev
tcpdump -i awdlmon0                                # radiotap capture
echo 0 > /sys/module/wlan/parameters/awdl_enable   # teardown (awdlmon0 may be UP)
```

## Plan

- [x] Gate 0 — stock feasibility probes (this document, `scripts/probe_guacamole_*.py`)
- [x] Gate 1 — stock-identical `qca_cld3_wlan.ko` built at `9f007fac27dc` and verified on-device (above; `scripts/build/build_guacamole_gate1.sh`, receipt `stock-artifacts/guacamole/stock_ko_abi.json`)
- [x] Gate 2 — concurrent AWDL ported as **vdevless** patch [`0007`](../../patches/0007-qcacld-3.0-guacamole-concurrent-awdl.patch) (0002's Lithium datapath doesn't exist on this chipset; see above) — T1–T5 pass on-device
- [ ] Gate 3 — end-to-end `owly` on `awdlmon0` against iPhone/iPad
