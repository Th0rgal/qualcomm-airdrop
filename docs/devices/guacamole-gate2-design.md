# Gate 2 — Concurrent AWDL port design
## qcacld-3.0 @ 9f007fac (4.14) — OnePlus 7 Pro guacamole / WCN3998, LL datapath

## Datapath identity (resolved in survey)

guacamole `qca_cld3_wlan.ko` is the **legacy OL / HTT-LL datapath**
(`CONFIG_LL_DP_SUPPORT` + `CONFIG_MCL`; `ol_txrx_soc_attach`; qca-wifi-host-cmn
`dp/wifi3.0` Lithium code NOT compiled — no cmn dp objects in `/cs/out`).

Consequences:
- Upstream patch **0002 is dead** for this target: `dp_pdev_set_advance_monitor_filter` /
  `dp_mon_filter_*` do not exist. STA+monitor coexist must be rebuilt on the LL path.
- `CONFIG_WLAN_FEATURE_PKT_CAPTURE` is off: `wlan_hdd_add_monitor_check` /
  `wlan_hdd_del_monitor` are compiled out; `cds_is_pktcapture_enabled()` is false.
- No QCA6290+ defines: `hdd_enable_monitor_mode`, `hdd_monitor_set_rx_monitor_cb`,
  `hdd_rx_monitor_callback` are no-op stubs.
- `FEATURE_MONITOR_MODE_SUPPORT` IS compiled: HTT monitor pop
  (`htt_rx_mon_amsdu_rx_in_order_pop_ll`), `wlan_hdd_set_mon_chan`,
  monitor vdev-up event, `hdd_set_mon_rx_cb`, `sme_create_mon_session`.

## Architecture (from 0001, kept)

- **awdlndi0** — `QDF_NDI_MODE` vdev, created by the controller via the
  `hdd_awdl_ndi_create/destroy` helpers (wlan_hdd_nan_datapath.c hunk). TX-side vdev:
  its self peer carries our raw frames; the WMI RX MAC filter is armed on its vdev id.
- **awdlmon0** — `QDF_MONITOR_MODE` vdev: RX (radiotap) *and* the TX entry point
  (`wlan_mon_drv_ops.ndo_start_xmit = hdd_awdl_mon_xmit` → `wma_awdl_bridge_xmit`).
  owly injects radiotap-wrapped 802.11 frames here.
- **WMA TX bridge** (`core/wma/src/wma_awdl_bridge.h`, included by wma_data.c after
  `wma_update_tx_send_params`): A-MSDU aggregation + hrtimer collect window →
  `struct wmi_mgmt_params` → `wlan_mgmt_txrx_mgmt_frame_tx(self_peer,
  wma->mac_context, buf, NULL, awdl_bridge_complete, WLAN_UMAC_COMP_MLME, &mgmt)`.
  4.14 deltas vs 6.6: `struct p2p_set_mac_filter` + `wmi_send_set_mac_addr_rx_filter_cmd()`
  (6.6: `set_rx_mac_filter` / `wmi_unified_set_mac_addr_rx_filter`), everything else
  verified stock-identical (RATEID enum, WMA_TX_SEND_*_TYPE at wma_data.c:2353,
  GENERIC_NODOWLOAD_ACK_COMP_INDEX at wma.h:1161, mgmt_ota_comp_cb, cds_packet_alloc,
  wmi_service_enabled, WLAN_INVALID_VDEV_ID=255).
- **RX MAC filter**: `WMI_VDEV_ADD_MAC_ADDR_TO_RX_FILTER` (TLV:
  wmi_unified_p2p_tlv.c) on the NDI vdev — gives hardware 802.11 ACK for our unicast
  AWDL frames and FW-side delivery of frames addressed to the AWDL MAC.
  Event reply hook in target_if_p2p.c (`awdl_rx_filter_reply`).

## LL coexist mechanism (replaces 0002)

1. **HTT LL RX ring flags** — `htt_h2t.c: htt_h2t_rx_ring_cfg_msg_ll`:
   when `hdd_awdl_mon_ring_armed()` (the load-time `awdl_mon_ring=1` module
   parameter), OR in the monitor ring enable flags (ctrl/mgmt/null/phy/hdr/ppdu)
   exactly as `QDF_GLOBAL_MONITOR_MODE` does — evaluated when the single
   RX_RING_CFG message is built at HTT attach (pktlog-precedented init-time
   decision, same pattern as the `ol_cfg_is_packet_log_enabled` block above it).
   Decap stays per-vdev (monitor vdev = raw, STA = native), the flags only add
   frame classes to ring delivery, so the concurrent STA data path is unaffected.
   **HARDWARE FINDING (v1 load test, 2026-12-09): a LIVE re-send of
   RX_RING_CFG crashes genoa FW.** v1's `ol_txrx_awdl_rx_ring_cfg()` re-send on
   `awdl_enable=1` → "icnss: Received early crash indication from FW" 780 µs
   after "htt_h2t_rx_ring_cfg_msg_ll: Monitor mode is enabled"; FW PD down
   (cause: FW crash); the STA connection died and every later step (monitor
   vdev create via `hdd_start_adapter`, vdev stop/delete, re-enable) failed
   against the dead/recovering FW. Stock never re-sends this message (only
   htt.c:703 at attach, re-run on SSR re-attach), so there is no supported
   runtime path. v2 arms the flags at load time; the runtime `awdl_enable`
   toggle only tracks the `ol_rx.c` dispatch state (`hdd_awdl_mon_flags_owned`)
   and fails loudly (-EOPNOTSUPP) when the ring was not armed at load.
2. **RX dispatch** — `ol_rx.c: ol_rx_in_order_indication_handler` (peer resolves
   *before* the pop): if AWDL active and (`peer->vdev == monitor vdev` or `!peer`),
   pop with `htt_rx_mon_amsdu_rx_in_order_pop_ll` (builds radiotap, uses the monitor
   rx desc), else stock `htt_rx_amsdu_pop`. Delivery stays stock:
   `peer->rx_opt_proc(vdev, peer, tid, head_msdu)` → monitor vdev osif_rx
   (`hdd_mon_rx_packet_cbk` → `netif_rx` on awdlmon0).
3. **HARDWARE FINDING (v3 + filter-off probe, 2026-12-09): the HTT monitor
   ring never delivered a frame — WMI mgmt RX is the only ingress, it is
   monitor-vdev-driven, and it crashed genoa FW ~2 s after bring-up.**
   - awdlmon0 RX counters stayed 0 in every run; all AWDL action frames
     (category 0x7f) arrived via WMI_MGMT_RX_EVENTID → `wma_mgmt_rx_process`
     (wma_mgmt.c:3581, WMA_RX_WORK_CTX) → p2p/PE callbacks → logged & dropped
     (`lim_process_action_frame_no_session`).
   - Delivery is monitor-vdev-driven: the v2 windows (NDI up on ch 2437/5745,
     ring flags armed, no monitor vdev — station-ops bug) saw ZERO frames in
     25 s next to the actively transmitting iPhone; every observed frame fell
     63–225 ms after monitor vdev 2 UP.
   - Crash signature (3 repros, incl. `awdl_rx_filter_enable=0`): frames at
     ~0.1–1 Hz for 2.0–2.7 s → malformed WMI mgmt event (`pe_handle_mgmt_frame`:
     "Failed to fill cds packet from event buffer", lim_api.c:1274) → FW assert
     ~80 ms later. RX MAC filter exonerated; TX bridge never accepted a frame.
     Remaining suspects: monitor vdev alone, or ring flags × monitor vdev.
   - v4 bisect knobs: `awdl_open_bits` (bit0 monitor vdev/chan-sync, bit1
     bridge+filter), `awdl_arm_at_enable` (bridge+filter at awdl_enable=1 —
     no monitor vdev), ring gate relaxed to a warning. Runs: R3 arm-at-enable
     (no vdev), R1 ring-off full trio, R2 vdev only.
   - v4 bisect result: R3 (ring ON, bridge+filter armed at enable, no
     monitor vdev) clean for 20 s — zero frames, zero crashes; bridge
     hrtimer + RX filter + armed ring flags are idle-stable, and delivery
     (and the crash) both need the monitor vdev. R1/R2 (ring OFF + ifup)
     were INVALID: v4's relaxed ring gate returned 0 without setting the
     coexist flag, so `__hdd_mon_open` skipped the vdev start and ifup
     failed ("RTNETLINK answers: Bad address", mon_vdev=255, MTU 1500).
   - v5: split `hdd_awdl_mon_coexist_owned()` (lifecycle claim, returns
     `hdd_awdl_enabled` — gates `__hdd_mon_open` vdev start +
     `wlan_hdd_set_mon_chan`) from new `hdd_awdl_mon_ring_dispatch()`
     (enabled && ring-armed — gates the ol_rx monitor pop; ring-off keeps
     the stock pop path); plus WMI mgmt RX → radiotap synthesis:
     `wma_awdl_mon_rx_fwd()` in wma_awdl_bridge.h, hooked in
     `wma_mgmt_rx_process` after the frame copy — minimal radiotap
     (CHANNEL + DBM_ANTSIGNAL + DBM_ANTNOISE, no RATE: WMI rate units
     unverified), `awdl_mon_rx` param (default 1), channel-gated on the
     bridge freq, `rx_fwd` counter in the status/stats lines.
4. **Monitor vdev lifecycle** (all stock 4.14 APIs, mirrors `hdd_start_all_adapters`
   QDF_MONITOR_MODE case at wlan_hdd_main.c:8094):
   - create (awdl_enable=1, `hdd_awdl_open_mon_adapter()` in the controller):
     guards (no existing monitor vdev, no SAP) → prune P2P adapters (stock
     add_monitor_check recipe, rtnl held; tracked in `hdd_awdl_p2p_pruned`) →
     `hdd_open_adapter(hdd_ctx, QDF_MONITOR_MODE, "awdlmon0",
     wlan_hdd_get_intf_addr(...), NET_NAME_UNKNOWN, rtnl_held=true)` — netdev
     registered, vdev NOT yet created → **force
     `mon_adapter->dev->netdev_ops = &wlan_mon_drv_ops`** (HARDWARE FINDING,
     v2 load test: 4.14 `hdd_open_adapter()` → `hdd_set_station_ops()` only
     assigns the monitor netdev ops in dedicated `QDF_GLOBAL_MONITOR_MODE`;
     in coexist con_mode the netdev gets the station `wlan_drv_ops`, so
     `ip link set awdlmon0 up` silently runs the STATION `__hdd_open` —
     vdev gets created and the ifup "succeeds", but no `hdd_set_mon_rx_cb`,
     no PE mon session, no `hdd_awdl_on_mon_open` hook (no channel/bridge/
     filter/carrier) and TX goes to the station xmit. Swap under rtnl right
     after hdd_open_adapter returns, before first ifup).
   - ifup (`ip link set awdlmon0 up`): `__hdd_mon_open` → **hunk: start the
     monitor vdev BEFORE `hdd_set_mon_rx_cb`** (`hdd_start_adapter(mon)` →
     `hdd_start_station_adapter` → `hdd_vdev_create` → SME/WMA vdev create/start,
     sets `adapter->vdev`/`vdev_id`), because stock `__hdd_mon_open` only starts
     vdevs in dedicated monitor con_mode while `hdd_set_mon_rx_cb` needs the vdev
     for `cdp_vdev_register` + `sme_create_mon_session` → stock
     `hdd_set_mon_rx_cb` + `hdd_enable_monitor_mode` (no-op) → **hook
     `hdd_awdl_on_mon_open`**: MTU 8192, pre-set `sta_ctx->ch_info`
     (freq/channel_width/cb_mode + phy_mode = eHDD_DOT11_MODE_11n, the
     hdd_mon_select_cbmode pattern) + `wlan_hdd_set_mon_chan(mon, freq,
     CH_WIDTH_20MHZ)`, then `hdd_awdl_arm_tx_and_filter` (bridge start + RX
     filter), carrier on.
   - channel: `wlan_hdd_set_mon_chan(mon, freq, CH_WIDTH_20MHZ)` — con-mode gate at
     wlan_hdd_main.c:7834 relaxed for `hdd_awdl_mon_coexist_owned()`; SME roam channel
     change + monitor vdev-up event wait; **hook `hdd_awdl_on_mon_chan`** on success
     (syncs bridge freq + re-arms RX filter).
   - teardown: `wma_awdl_bridge_stop()` + stop/deinit/close mon (osif_vdev_sync
     dance; hdd_stop_adapter's monitor case runs sme_delete_mon_session +
     hdd_vdev_destroy) + `hdd_open_p2p_interface()` when P2P was pruned
     (`hdd_awdl_p2p_pruned`) + `hdd_awdl_restore_other_bss_flags` (dispatch state
     off; ring flags stay armed until module reload) + NDI destroy.
   - SSR: `hdd_start_all_adapters`' monitor case already restarts a monitor
     adapter through the station path (hdd_start_station_adapter +
     hdd_set_mon_rx_cb + wlan_hdd_set_mon_chan with the cached mon_chan_freq —
     wlan_hdd_is_session_type_monitor() is false without PKT_CAPTURE). The TX
     bridge / RX MAC filter must be re-armed by toggling awdl_enable after SSR.

## Module parameters (controller, wlan_hdd_main.c TU)

`awdl_mon_ring` (load-time bool, default 0 — arms the HTT rx ring monitor delivery
flags at HTT attach; required for AWDL RX: `insmod wlan.ko awdl_mon_ring=1`);
`awdl_enable` (0/1), `awdl_freq` (MHz or 6/44/149), `awdl_mac`,
`awdl_status`; bridge: `awdl_rate_mbps`, `awdl_phy/mcs/nss/attempts`,
`awdl_amsdu*`, `awdl_collect_us`, `awdl_tx_capacity`, `awdl_home_channel`,
`awdl_raw_mgmt_tx`, `awdl_rx_filter_enable`, `awdl_tx_stats`.
`awdl_sta_regular_rx` / `awdl_mo_data_rx` kept as tuning knobs (no LL DP-filter
consumers; possible ring-flag subset switches if Gate 3 shows STA impact).
v4 bisect params: `awdl_open_bits` (load-time int, default 3: bit0 monitor vdev
start/channel sync, bit1 TX bridge + RX MAC filter), `awdl_arm_at_enable`
(load-time bool, default 0: arm bridge+filter at awdl_enable=1 without ifup —
no monitor vdev); the `awdl_mon_ring` gate now warns instead of -EOPNOTSUPP
so ring-off configurations load for bisection. v5 adds `awdl_mon_rx`
(default 1: WMI mgmt RX → radiotap synthesis on the monitor netdev, gated
on the bridge channel) and an `rx_fwd` counter in the stats lines. v7 flips
the defaults to the vdevless architecture: `awdl_open_bits` 0 (was 3),
`awdl_arm_at_enable` 1 (was 0), plus `awdl_mon_vdev` (load-time bool,
default 0 = vdevless; 1 restores the v6 monitor-vdev path for diagnosis).

## File map (this port)

New files:
- `core/hdd/inc/wlan_awdl_api.h` (cross-TU prototypes; LL hooks:
  `hdd_awdl_mon_coexist_owned/regular_rx/mo_data_rx`, `hdd_awdl_mon_vdev_id`,
  `hdd_awdl_mon_ring_armed`, NDI create/destroy) — DONE
- `core/hdd/src/wlan_hdd_awdl.h` (controller, included at end of wlan_hdd_main.c)
  — ported: LL ring-arm functions, `hdd_awdl_mon_vdev_id()` (new), inline
  `hdd_awdl_open_mon_adapter()` (replaces the PKT_CAPTURE-gated
  wlan_hdd_add_monitor_check; forces `wlan_mon_drv_ops` on the netdev —
  see the lifecycle note), ch_info-based channel setting, P2P prune/restore
- `core/wma/src/wma_awdl_bridge.h` (TX bridge + RX filter) — DONE
- `inc/wlan_awdl_api.h` → `../core/hdd/inc/wlan_awdl_api.h` (symlink; 4.14 Kbuild
  only puts the top-level `inc/` dir on the global INCS path, not `core/hdd/inc`)

Modified (0001 hunks, adapted):
- `core/hdd/src/wlan_hdd_main.c` — top: `#include "wlan_awdl_api.h"` + static
  forward decls + `max_mtu` in `hdd_mon_mode_ether_setup`;
  `__hdd_mon_open`: monitor-vdev start block (hdd_start_adapter when
  coexist-owned + session not opened) BEFORE `hdd_set_mon_rx_cb` +
  `hdd_awdl_on_mon_open` hook in the final `if (!ret)` block; `__hdd_stop` hook
  before `hdd_stop_adapter` (6.6 hooked `hdd_stop_no_trans`);
  `wlan_mon_drv_ops` ndo_start_xmit/ndo_set_mac_address;
  `wlan_hdd_set_mon_chan` con-gate relax (hdd_awdl_mon_coexist_owned()) +
  `hdd_awdl_on_mon_chan` hook on the vdev-up wait success branch;
  `hdd_wlan_exit` hook after hdd_enter(); file-end
  `#include "wlan_hdd_awdl.h"`.
  SKIP: `wlan_hdd_del_monitor`/`add_monitor_check` MAC-leak fix (PKT_CAPTURE-gated,
  not compiled).
- `core/hdd/src/wlan_hdd_nan_datapath.c` — NDI freq override + appended
  `hdd_awdl_ndi_create/destroy` (6-arg hdd_open_adapter, freq→chan,
  `hdd_vdev_destroy`, no deflink/params/is_virtual_iface).
- `core/wma/src/wma_data.c` — `#include "wma_awdl_bridge.h"` after
  `wma_update_tx_send_params`.
- `core/wma/src/wma_mgmt.c` — include `wlan_awdl_api.h` + the
  `wma_awdl_mon_rx_fwd()` hook in `wma_mgmt_rx_process` (after the frame
  copy, before `mgmt_txrx_rx_handler`); radiotap synthesis lives in
  wma_awdl_bridge.h.
- SKIP: `core/wma/src/wma_dev_if.c` — the 6.6 `WMI_VDEV_TYPE_NDI` hunk in
  `cdp_update_mac_id` sits in an MLO-only block (no 4.14 counterpart).
- `components/target_if/p2p/src/target_if_p2p.c` — RX-filter event hook
  (`awdl_rx_filter_reply`) + event registration.

New LL-DP edits (replacing 0002):
- `core/dp/htt/htt_h2t.c` — monitor ring flags armed at load time
  (`awdl_mon_ring` via `hdd_awdl_mon_ring_armed()`).
- `core/dp/txrx/ol_rx.c` — monitor/unknown-peer dispatch in
  `ol_rx_in_order_indication_handler`.
- (v1 also touched `core/dp/txrx/ol_txrx.c` with a live ring-cfg re-send helper —
  removed in v2 after the on-device FW crash; the file is back to stock.)

## 4.14 substitution cheat-sheet

`adapter->deflink->vdev_id` → `adapter->vdev_id`;
`hdd_objmgr_get_vdev_by_user(ndi->deflink, X)` → `(ndi, X)`;
`WLAN_HDD_GET_MONITOR_CTX_PTR(deflink)` + ctx->freq/bw/phy → `sta_ctx->ch_info` +
`wlan_hdd_set_mon_chan(adapter, freq, CH_WIDTH_20MHZ)`;
`ucfg_dp_set_mon_conf_flags`/`cdp_txrx_get_psoc_param(CDP_MONITOR_FLAG)` /
`ucfg_dp_update_intf_mac` → LL ring-cfg / `hdd_update_dynamic_mac` only;
`qdf_net_update_net_device_dev_addr` → `memcpy(dev->dev_addr, …)` (4.14 plain array);
`strscpy` → `strlcpy`; `is_virtual_iface` dropped; `wlan_hdd_add_monitor_check` →
inline P2P-prune + `hdd_open_adapter`.

## Risks / unknowns (Gate 3 empirical)

- FW semantics of LL ring monitor flags armed at load in normal STA con_mode —
  **answered by the v3/probe finding (item 3 above): the ring never delivered
  a frame; the only ingress is monitor-vdev-driven WMI mgmt RX**, which crashed
  FW ~2 s after bring-up in every run so far. v4 bisects monitor vdev vs ring
  flags: if ring-off is crash-free, keep the vdev, default the ring OFF and
  synthesize radiotap from `wma_mgmt_rx_process`; if the vdev itself is fatal,
  the fallback is a delivery mechanism without it (WMI frame filter / mgmt rx
  filter registration). (v1's live re-send variant is dead — see item 1.)
  **ANSWERED by the v5 run (see run log): ring OFF + monitor vdev is
  crash-free and the WMI mgmt RX → radiotap synthesis delivers (727 frames);
  the ring stays OFF by default and the synthesis is the primary path.**
- Peer tagging of other-BSS frames in coexist (monitor self-peer vs unknown) —
  dispatch handles both; verify with owly + hwsim-style packet counters.
- Monitor vdev create via `hdd_start_adapter` next to a live STA on genoa FW
  — **RETIRED by v2 load-test evidence**: mon vdev 2 created cleanly next to
  the associated STA (no vdev-start rejection, no FW crash), teardown and
  re-enable both clean. (v1 never reached this: FW was already down from the
  ring-cfg re-send crash.)
- MCC channel switch for the monitor vdev while STA connected
  (`sme_roam_channel_change_req` on the mon session) — policy manager may reject;
  verify; fallback: home-channel mode (`awdl_home_channel`).
- P2P pruning may disturb Wi-Fi Direct users on-device (restored on teardown).

## Load-test run log

### v5 (gate2_loadtest5.sh; dmesg_v5run.log [189811]–[191317]) — RX PROVEN, two defects found

- ifup OK: mon_vdev=2, MTU 8192, radiotap link type (v4 ownership-split bug fixed).
- **RX synthesis works**: `rx_fwd` 83→727 frames over the dwell (freq 2437,
  rssi −35…−67, snr ~30, len 261–348; "action frame without session" 21→96).
  WMI mgmt RX is the only ingress; the HTT ring never delivers (v3 conclusion
  stands). Answers risk 1: **ring OFF + monitor vdev is crash-free** (35+ s at
  10 Hz traffic; v3's ~2.6 s assert needed ring flags × monitor vdev).
- **Mid-dwell STA roam was benign**: after the module swap the STA re-associated
  on 2.4 GHz (2437); 14 s in it deauthed (reason 3) roaming back to 5 GHz. Each
  roam made the SME restart NDI vdev 1 → 5220 and MON vdev 2 → 2437 in pairs
  (twice); RX synthesis flowed straight through both restarts (fwd #300–#700);
  STA connected 5220 at +31 s and stayed through teardown. The step-4 ping FAIL
  was a mid-roam snapshot — the same 2.4→5 flip-flop happened post-teardown with
  AWDL off. NDI follows the STA channel (SCC) — TX-channel risk for Gate 3.
- NO-CARRIER on awdlmon0 by step 4: the SME vdev-restart path drops the monitor
  netdev carrier (`wlan_hdd_netif_queue_control`) and nothing restores it in
  coexist. Cosmetic for AF_PACKET RX; TX-relevant (qdisc).
- `ip -s` RX read 0 despite 727 forwards: `wlan_mon_drv_ops.ndo_get_stats =
  hdd_get_stats` returns `&adapter->stats`, not `dev->stats`.
- **Disable teardown FW crash (191047.6–191048.8)**: bridge stop + filter clear
  (vdev 1) → awdlmon0 unregistered **without ndo_stop ever running** (no
  "AWDL: awdlmon0 stopped"; `DEVICE_IFACE_OPENED` left set on the UP netdev) →
  p2p0 recreated 18 ms later, **reusing freed vdev id 2** while not yet in
  Created state → during NDI delete `[Ref id 49] vdev(2) not Created`
  (191047.677) → scan done vdev 0 → `[Ref id 0] vdev(2)` ×2 in softirq
  (191048.841) → FW early crash (191048.849). Verdict: **vdev-id-2 reuse race**
  (fresh p2p0 vdev hit by NDI-delete/scan softirq processing), compounded by
  the skipped ndo_stop — not a monitor-vdev zombie.
- v5 survived the in-place SSR: FW down → `hdd_reset_all_adapters` → reinit →
  wlan0 reconnected (2.4 then 5 GHz), ping OK. Note: the rmmod during SSR can
  fail, leaving the experimental module loaded.

### v6 — teardown + stats + carrier fixes (build in progress)

- Teardown: `dev_close(mon->dev)` before the sync-protected close.
  `__dev_close_many` clears IFF_UP/`__LINK_STATE_START` **before** ndo_stop, so
  async users (scan-done, policy-mgr, mgmt-rx) stop touching the vdev during
  delete; `__hdd_stop` then runs `hdd_awdl_on_mon_stop` → `hdd_stop_adapter`
  monitor case → `hdd_deinit_adapter` (v5 called `hdd_stop_adapter` directly on
  the administratively-UP netdev). Direct sequence kept as fallback for a
  never-opened netdev only.
- P2P restore moved **after** the NDI destroy (own rtnl window) — kills the
  id-2 reuse race (v5 created p2p0 between the monitor and NDI deletes).
- Carrier re-assert in `hdd_awdl_on_mon_chan` (runs on every channel sync —
  i.e. also after every SME vdev restart).
- `hdd_awdl_mon_rx_account(len)`: `adapter->stats` mirror of the stock
  `hdd_mon_rx_packet_cbk` idiom (wlan_hdd_tx_rx.c:1401), called from
  `wma_awdl_mon_rx_fwd`; prototype in wlan_awdl_api.h.
- Test: gate2_loadtest6.sh — 2 s STA ping logger through the dwell, mid/post
  dwell `ip -s` on awdlmon0, disable crash-window check, full dmesg pull.

### v6 results (gate2_loadtest6.sh; dmesg_v6run.log [191003]–[192535]) — teardown fixed, crash driver isolated

- All four v6 fixes verified: disable is crash-free (dev_close → ndo_stop runs,
  "AWDL: awdlmon0 stopped" logged, clean unregister), `ip -s` RX on awdlmon0
  mirrors rx_fwd exactly (`hdd_awdl_mon_rx_account`), carrier re-asserted after
  SME restarts, P2P restore after the NDI destroy (no id-2 reuse), rollback to
  stock clean.
- In-place SSR resilience: trio auto-recreated (NDI vdev 1 + mon vdev 2), RX
  synthesis resumed post-SSR.
- **Mid-dwell crashes remained** (192463.96, 192479.46): reframed — the v5
  "roams" were SSR-recovery churn; both v5 and v6 crashes are **frame-count
  driven** (~200–270 delivered frames per arm cycle, ~256-deep FW-resource
  exhaustion signature), not time-driven. STA IPv4 loss is SSR-downstream.
- Crash B (rmmod, 192520.760, 22 ms into unload): correlates with a
  started-monitor-vdev session; `on_driver_exit` is a no-op after a clean
  disable, so it is stale state in the stock unload path. objmgr ref-id 46/49
  decode pending (enum not located).
- NDI channel pattern: initial create → requested freq (2437/chanmode 11);
  every SSR recovery re-create → 5220/chanmode 8 (the FW NAN cluster re-homes
  the NDI to the 5 GHz social channel 44). The p2p MAC RX filter is
  channel-agnostic once armed — 2437-tagged frames still arrived post-SSR.

### T1 (gate2_loadtest_t1.sh) — vdevless arm-at-enable: first fully crash-free lifecycle

- Config: `awdl_mon_ring=0 awdl_open_bits=0 awdl_arm_at_enable=1` (v6 module,
  no code change): awdl_enable=1 starts bridge+filter with **no monitor vdev,
  no mon session** (awdlmon0 never ifup'd; mon_vdev=255 sentinel).
- 30 frames over ~105 s armed dwell; **0 crashes across dwell + disable +
  rmmod** (crash B did not reproduce — never-started monitor vdev). STA 9/9
  ping OK, freq stable 2437. roc-invalid counter frozen (104→104) — v6's
  ~10 Hz `tgt_p2p_mgmt_frame_rx_cb: vdev id of current roc invalid` errors
  are tied to the started monitor vdev, not to filter-delivered frames.
- `ip -s` RX works on the DOWN netdev (30 pkt / 8835 B, dropped=30
  no-listener) but **tcpdump/libpcap refuses to bind a DOWN interface** →
  owly needs awdlmon0 UP → v7 must make ifup vdev-free (stock coexist ifup
  always starts the monitor session via hdd_start_adapter, independent of
  open_bits — bit0 only gates the channel sync).
- Rate collapse explained by code: `wma_awdl_mon_rx_fwd()` fires on EVERY WMI
  mgmt-rx event (wma_mgmt.c hook, before component dispatch). v6's 14–40 fps
  was the monitor vdev's OTHER_BSS mgmt flood; the p2p MAC filter path
  delivers ambient peer traffic only (~0.3–1 fps idle, bursts to ~12 fps
  with an active share-sheet peer). **The crash driver and the delivery
  volume were the same thing: the monitor vdev.**

### T2–T4 (gate2_loadtest_t2/t3/t4.sh) — VERDICT A COMPLETE: filter path crash-free past the threshold

- T2: 3 arm cycles (P1 5220, P2 5745, P3 5220), 149 frames, 0 crashes, 0
  vdev(2) starts. Peer (iPad) lives on ch 44 (5220): P2 at 5745 delivered
  exactly zero. P3 was accelerating at the end (~6 fps with active share-sheet
  interaction).
- T3: single 240 s armed dwell at 5220 in **MCC** (STA on 2437, NDI+filter on
  5220): 243 frames, 0 crashes, 0 ping failures → the AWDL channel does not
  need to match the STA channel (Gate 3 can pin AWDL to 44 regardless of AP
  band).
- T4: 300 s dwell: **286 frames, 0 crashes** (dwell+disable+rmmod), 0 vdev(2)
  starts, 0 ping failures, rx_fwd == `ip -s` RX packets (286), dropped=286
  (no listener — dev DOWN). Past the ~200–270-frame band that crashed v5/v6
  every time on the monitor path.
- **Gate 2 conclusion (VERDICT A): the FW monitor vdev's OTHER_BSS mgmt-rx
  flood was the sole crash driver; the p2p MAC RX filter → WMI mgmt-rx →
  radiotap synthesis path is crash-free at sustained volume. Final
  architecture = vdevless.**

### v7 — vdevless by default (wlan-gate2-v7.ko)

- `__hdd_mon_open`: coexist-owned + vdevless (`awdl_mon_vdev=0`, new default)
  → skip `hdd_start_adapter`/`hdd_set_mon_rx_cb`/`hdd_enable_monitor_mode`/
  bandwidth bumps; call `hdd_awdl_on_mon_open` directly (MTU 8192, ch_info
  contract, DEVICE_IFACE_OPENED, carrier on, queue wake) and return 0.
  awdlmon0 becomes a plain AF_PACKET capture/TX handle: RX via the WMI
  mgmt-rx fwd hook (filter on the NDI vdev), TX via `hdd_awdl_mon_xmit` →
  `wma_awdl_bridge_xmit` (NDI self-peer, `mgmt.vdev_id` = NDI — verified
  vdev-independent of the monitor).
- `hdd_start_all_adapters` QDF_MONITOR_MODE case: vdevless guard — re-assert
  netdev state via `hdd_awdl_on_mon_open` instead of re-creating the monitor
  vdev after SSR (this case was the v6 SSR auto-recreation path).
- `hdd_awdl_on_mon_stop`: stops the bridge only in the legacy ifup-armed mode
  (open_bits bit1); with arm-at-enable the bridge lifecycle belongs to
  awdl_enable (plain ifdown keeps RX synthesis alive; disable stops it in
  `hdd_awdl_teardown_locked`, which calls `wma_awdl_bridge_stop()` first).
- `awdl_freq` while enabled + vdevless: `wlan_hdd_set_mon_chan` is rejected
  (con-gate now also covers vdevless) — instead `wma_awdl_bridge_set_freq()`
  + `wma_awdl_rx_filter_arm()` on the NDI vdev (mirrors `on_mon_chan`).
- `__hdd_stop` needs no change: `hdd_stop_adapter`'s monitor case
  (sme_delete_mon_session + hdd_vdev_destroy) is empirically safe on a
  no-session monitor — T1's DOWN-device teardown called it directly, clean.
- T5 (gate2_loadtest_t5.sh): bare insmod (v7 defaults), vdevless ifup,
  tcpdump capture on UP awdlmon0, mid-dwell ifdown/ifup cycle, live
  `awdl_freq` re-arm, disable (dev_close path), rmmod, rollback. PASS = 0
  crashes, 0 vdev(2) starts, non-empty pcap, frames delivered.

### T5 (gate2_loadtest_t5.sh) — v7 on-device validation: V7 PASS (Gate 2 complete)

- v7 defaults confirmed on-device after bare insmod: `open_bits=0`,
  `arm_at_enable=Y`, `mon_ring=N`, `mon_vdev=N`; enable → vdevless arm
  (mon_vdev=255 sentinel, ndi_vdev=1, bridge + RX filter armed at
  awdl_enable=1).
- **Vdevless ifup**: `ip link set awdlmon0 up` → state UP,
  `link/ieee802.11/radiotap`, MTU 8192, queue woke (qlen 1000),
  "AWDL: awdlmon0 UP on freq=5220". Zero vdev starts, zero monitor
  sessions — hdd_start_adapter/hdd_set_mon_rx_cb/sme_create_mon_session
  fully bypassed.
- **tcpdump binds and captures on the UP awdlmon0** (the owly requirement
  that failed in T1 with a DOWN netdev): 34 packets, proper radiotap
  (5220 MHz, 11a, dBm signal/noise), ch-44 beacons/probe responses plus
  AWDL peer traffic. 240 s dwell: 32 frames delivered, 0 crashes, 0 ping
  failures (48/48).
- **Mid-dwell ifdown/ifup cycle**: fwd frozen during the 10 s ifdown
  (bridge stayed armed — frames dropped at socket level with no
  listener), "awdlmon0 stopped" logged, re-ifup clean, 0 vdev starts →
  the on_mon_stop gating works as designed (plain ifdown does not stop
  arm-at-enable RX).
- **Live awdl_freq re-arm while enabled**: 2437 → RXFILTER set + reply
  status=1; 5220 → same — the vdevless freq path (wma_awdl_bridge_set_freq
  + wma_awdl_rx_filter_arm on the NDI vdev) works; wlan_hdd_set_mon_chan
  never invoked.
- Disable while awdlmon0 UP (dev_close path): RXFILTER clear, bridge
  stopped (accepted=0 submitted=0 completed=0 dropped=4 — four
  kernel-originated frames [MLD on ifup] cleanly rejected by the bridge's
  TX filter), awdlmon0 unregistered. 0 crashes. rmmod: 0 crashes (crash B
  stays absent in vdevless mode). Rollback to stock clean.
- **Gate 2 complete: T1–T5 pass, vdevless architecture validated
  end-to-end on-device. owly prerequisites in place: awdlmon0 ifup-able
  vdev-free, tcpdump-capturable, TX bridge NDI-anchored.**

### Smoke test — shipped-patch artifact parity (gate2_smoke_rebuilt.sh)

After a trailing-EOF whitespace fix in `wlan_hdd_main.c`, the patch was
regenerated and the module rebuilt. The rebuilt `.ko` differs from the
T5-tested one in exactly 14 ThinLTO `.llvm.<module-hash>` symbol-name
suffixes (identical addresses/sizes/modinfo — the Gate 1 documented
build-identity artifact), so the exact shipped-patch artifact was
load-tested on-device: bare insmod (v7 defaults confirmed on-device),
enable, vdevless ifup, tcpdump capture, disable, rmmod, rollback — 0
crashes, 0 monitor-vdev starts, STA ping OK throughout, 1 ambient frame
captured in the 75 s near-idle window (no active peer; proves the
RX → radiotap → awdlmon0 → tcpdump path in this exact binary). Patch
verification: `git apply --check` clean (zero warnings) against pristine
`9f007fac27dc`, and the applied tree is identical to the built tree.
