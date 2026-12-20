#!/usr/bin/env python3
"""Generate Kleaf-equivalent Kbuild + autoconf + grep_defines for qca_cld3_peach_v2.ko."""
import argparse
import ast
import os
import re
import subprocess
import tempfile
from pathlib import Path


def load_bzl_data(bzl_path: Path) -> dict:
    src = bzl_path.read_text()
    tree = ast.parse(src)
    ns = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            code = compile(ast.Module(body=[node], type_ignores=[]), str(bzl_path), "exec")
            exec(code, ns)
    return ns


def parse_config_file(path: Path) -> dict[str, str]:
    cfg = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$", line)
        if m:
            cfg[m.group(1)] = "n"
            continue
        if line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            cfg[k.strip()] = v.strip()
    return cfg


def resolve_kconfig(
    kernel_src: Path,
    kernel_out: Path,
    qcacld_dir: Path,
    defconfig_path: Path,
    overrides: dict[str, str],
    kernelversion: str = "6.6.46",
) -> tuple[dict[str, str], set[str]]:
    kconfig_text = (qcacld_dir / "Kconfig").read_text()
    module_syms = {
        "CONFIG_" + m.group(1)
        for m in re.finditer(r"^\s*(?:menu)?config\s+([A-Za-z0-9_]+)\b", kconfig_text, re.M)
    }
    kernel_cfg = parse_config_file(kernel_out / ".config")
    # Find any external symbols referenced in qcacld-3.0/Kconfig (depends on / select / if)
    ext_refs = set()
    for line in kconfig_text.splitlines():
        s = line.strip()
        if s.startswith(("depends on ", "select ", "imply ", "if ", "default ")):
            for tok in re.findall(r"\b([A-Z][A-Z0-9_]+)\b", s):
                if f"CONFIG_{tok}" not in module_syms and tok not in ("HEX", "INT", "BOOL", "STRING", "TRISTATE"):
                    ext_refs.add(tok)

    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        ext_kconfig = td_path / "Kconfig.ext"
        ext_lines = []
        for sym in sorted(ext_refs):
            val = kernel_cfg.get(f"CONFIG_{sym}", "n")
            if val in ("y", "n", "m"):
                ext_lines.append(f"config {sym}\n\tbool\n\tdefault {'y' if val in ('y', 'm') else 'n'}\n")
            elif val.startswith('"'):
                ext_lines.append(f"config {sym}\n\tstring\n\tdefault {val}\n")
            else:
                ext_lines.append(f"config {sym}\n\tint\n\tdefault {val}\n")
        ext_kconfig.write_text("\n".join(ext_lines))

        combined_kconfig = td_path / "Kconfig.combined"
        combined_kconfig.write_text(
            f'source "{ext_kconfig}"\n'
            f'source "{qcacld_dir / "Kconfig"}"\n'
        )
        merged_cfg = td_path / ".config"
        lines = (kernel_out / ".config").read_text().splitlines()
        lines.append("# --- qcacld-3.0 defconfig ---")
        lines.extend(defconfig_path.read_text().splitlines())
        lines.append("# --- overrides ---")
        for k, v in overrides.items():
            if v == "n":
                lines.append(f"# {k} is not set")
            else:
                lines.append(f"{k}={v}")
        merged_cfg.write_text("\n".join(lines) + "\n")

        env = os.environ.copy()
        env.update(
            {
                "SRCARCH": "arm64",
                "ARCH": "arm64",
                "KERNELVERSION": kernelversion,
                "srctree": str(kernel_src),
                "KCONFIG_CONFIG": str(merged_cfg),
            }
        )
        conf_bin = kernel_out / "scripts/kconfig/conf"
        res = subprocess.run(
            [str(conf_bin), "--olddefconfig", str(combined_kconfig)],
            cwd=str(td_path),
            env=env,
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"conf failed ({res.returncode}):\n{res.stdout}\n{res.stderr}")
        resolved = parse_config_file(merged_cfg)
        return resolved, module_syms


def write_ddk_autoconf(out_path: Path, resolved: dict[str, str], module_syms: set[str], overrides: dict[str, str]):
    lines = [
        "/* Auto-generated Kleaf-equivalent ddk_autoconf.h for qca_cld3_peach_v2 */",
        "#ifndef DDK_AUTOCONF_H",
        "#define DDK_AUTOCONF_H",
    ]
    # Include all module Kconfig symbols plus any explicitly overridden symbols
    keys = sorted(module_syms | set(overrides.keys()))
    for k in keys:
        v = resolved.get(k, "n")
        if v == "n":
            lines.append(f"#undef {k}")
        elif v == "y":
            lines.append(f"#define {k} 1")
        elif v == "m":
            lines.append(f"#define {k}_MODULE 1")
        else:
            lines.append(f"#define {k} {v}")
    lines.append("#endif /* DDK_AUTOCONF_H */")
    out_path.write_text("\n".join(lines) + "\n")


def write_grep_defines(out_path: Path, kernel_src: Path):
    feature_grep_map = [
        ("nl80211_validate_key_link_id", "net/wireless/nl80211.c", "CFG80211_MLO_KEY_OPERATION_SUPPORT"),
        ("struct link_station_parameters", "include/net/cfg80211.h", "CFG80211_LINK_STA_PARAMS_PRESENT"),
        ("NL80211_EXT_FEATURE_PUNCT", "include/uapi/linux/nl80211.h", "NL80211_EXT_FEATURE_PUNCT_SUPPORT"),
        ("unsigned int link_id, u16 punct_bitmap", "include/net/cfg80211.h", "CFG80211_RU_PUNCT_NOTIFY"),
        ("NL80211_EXT_FEATURE_AUTH_AND_DEAUTH_RANDOM_TA", "include/uapi/linux/nl80211.h", "CFG80211_EXT_FEATURE_AUTH_AND_DEAUTH_RANDOM_TA"),
        ("NL80211_CMD_SET_TID_TO_LINK_MAPPING", "include/uapi/linux/nl80211.h", "WLAN_FEATURE_11BE_MLO_TTLM"),
        ("IEEE80211_CHANCTX_CHANGE_PUNCTURING", "include/net/mac80211.h", "CFG80211_RU_PUNC_CHANDEF"),
    ]
    lines = ["/* Auto-generated grep_defines.h */"]
    for pattern, relfile, flag in feature_grep_map:
        p = kernel_src / relfile
        if p.exists() and pattern in p.read_text(errors="ignore"):
            lines.append(f"#define {flag} (1)")
    out_path.write_text("\n".join(lines) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qcacld-dir", type=Path, required=True)
    ap.add_argument("--kernel-src", type=Path, required=True)
    ap.add_argument("--kernel-out", type=Path, required=True)
    ap.add_argument("--wlan-platform-inc", type=Path, required=True)
    ap.add_argument("--dataipa-inc", type=Path, required=True)
    ap.add_argument("--target", default="sun")
    ap.add_argument("--variant", default="gki")
    ap.add_argument("--chipset", default="peach-v2")
    ap.add_argument("--disable-panic-on-bug", action="store_true")
    ap.add_argument("--extra-cflag", action="append", default=[])
    ap.add_argument("--extra-src", action="append", default=[])
    ap.add_argument("--config-override", action="append", default=[], help="KEY=VAL")
    ap.add_argument("--kernelversion", default="6.6.46")
    args = ap.parse_args()

    qcacld = args.qcacld_dir.resolve()
    bzl = load_bzl_data(qcacld / "wlan_qcacld3_modules.bzl")
    defconfig = qcacld / f"configs/{args.target}_{args.variant}_{args.chipset}_defconfig"

    overrides = {
        # Inherit cnss2 sun_gki_defconfig out-of-tree Kconfig symbols that
        # Kleaf propagates via ddk_module(deps = ["//vendor/qcom/opensource/wlan/platform:sun_perf_cnss2"])
        # and that are checked in configs/config_to_feature.h despite not being in qcacld-3.0/Kconfig:
        "CONFIG_CNSS2_SSR_DRIVER_DUMP": "y",
        "CONFIG_CNSS_HW_SECURE_DISABLE": "y",
        "CONFIG_CNSS_HW_SECURE_SMEM": "y",
        "CONFIG_CNSS2_SMMU_DB_SUPPORT": "y",
        "CONFIG_CNSS2_QMI": "y",
        "CONFIG_NL80211_TESTMODE": "y",
    }
    if args.disable_panic_on_bug:
        overrides["CONFIG_PANIC_ON_BUG"] = "n"
        overrides["CONFIG_WLAN_WARN_ON_ASSERT"] = "n"
    for item in args.config_override:
        k, v = item.split("=", 1)
        overrides[k] = v

    resolved, module_syms = resolve_kconfig(
        args.kernel_src.resolve(),
        args.kernel_out.resolve(),
        qcacld,
        defconfig,
        overrides,
        kernelversion=args.kernelversion,
    )

    # Also enforce overrides directly in case Kconfig didn't declare a symbol
    for k, v in overrides.items():
        resolved[k] = v

    autoconf_h = qcacld / "configs/ddk_autoconf.h"
    write_ddk_autoconf(autoconf_h, resolved, module_syms, overrides)

    grep_h = qcacld / "configs/ddk_grep_defines.h"
    write_grep_defines(grep_h, args.kernel_src.resolve())

    # Collect sources
    srcs = list(bzl["_fixed_srcs"])
    for cfg_key, cond_map in bzl["_conditional_srcs"].items():
        is_enabled = resolved.get(cfg_key, "n") in ("y", "m")
        if is_enabled and True in cond_map:
            srcs.extend(cond_map[True])
        elif not is_enabled and False in cond_map:
            srcs.extend(cond_map[False])
    srcs.extend(args.extra_src)

    # Deduplicate while preserving order
    seen = set()
    objs = []
    for s in srcs:
        if not s.endswith(".c"):
            continue
        if s in seen:
            continue
        seen.add(s)
        objs.append(s[:-2] + ".o")

    hw = bzl["_chipset_hw_map"][args.chipset]
    ipaths = (
        list(bzl["_chipset_header_map"][args.chipset])
        + list(bzl["_hw_header_map"][hw])
        + list(bzl["_fixed_ipaths"])
        + ["."]
    )

    modname = f"qca_cld3_{args.chipset.replace('-', '_')}"

    kbuild_lines = [
        f"# Auto-generated by gen_ddk_kbuild.py for {modname}",
        f"obj-m := {modname}.o",
        "",
        "ccflags-y += -Wno-format -D__ANDROID_COMMON_KERNEL__",
        "ccflags-y += -DCONFIG_IPA3=1 -DCONFIG_IPA_WDI_UNIFIED_API=1 -DCONFIG_GSI=1 -DCONFIG_CNSS2=1",
        "ccflags-y += -include $(src)/configs/ddk_autoconf.h",
        "ccflags-y += -include $(src)/configs/default_config.h",
        "ccflags-y += -include $(src)/configs/config_to_feature.h",
        "ccflags-y += -include $(src)/configs/ddk_grep_defines.h",
        f"ccflags-y += -I{args.wlan_platform_inc.resolve()}",
        f"ccflags-y += -I{args.dataipa_inc.resolve()}",
        f"ccflags-y += -I{(args.dataipa_inc / 'uapi').resolve()}",
    ]
    for cf in args.extra_cflag:
        kbuild_lines.append(f"ccflags-y += {cf}")
    for ip in ipaths:
        kbuild_lines.append(f"ccflags-y += -I$(src)/{ip}")
    kbuild_lines.append("")
    kbuild_lines.append(f"{modname}-y := \\")
    for i, o in enumerate(objs):
        cont = " \\" if i + 1 < len(objs) else ""
        kbuild_lines.append(f"\t{o}{cont}")

    kbuild_path = qcacld / "Kbuild"
    # Backup original Kbuild once
    orig_kbuild = qcacld / "Kbuild.orig"
    if not orig_kbuild.exists() and kbuild_path.exists():
        kbuild_path.rename(orig_kbuild)
    kbuild_path.write_text("\n".join(kbuild_lines) + "\n")

    print(f"Generated {kbuild_path}: {len(objs)} objects, {len(ipaths)} include paths")
    print(f"  CONFIG_PANIC_ON_BUG={resolved.get('CONFIG_PANIC_ON_BUG', 'n')}")
    print(f"  CONFIG_WLAN_WARN_ON_ASSERT={resolved.get('CONFIG_WLAN_WARN_ON_ASSERT', 'n')}")
    print(f"  CONFIG_FEATURE_MONITOR_MODE_SUPPORT={resolved.get('CONFIG_FEATURE_MONITOR_MODE_SUPPORT', 'n')}")
    print(f"  CONFIG_QCACLD_FEATURE_NAN={resolved.get('CONFIG_QCACLD_FEATURE_NAN', 'n')}")


if __name__ == "__main__":
    main()
