#!/usr/bin/env python3
"""Verify built qca_cld3_peach_v2.ko ABI against stock-artifacts/stock_ko_abi.json & Module.symvers."""
import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path


def cstring(data: bytes, offset: int = 0) -> str:
    return data[offset:].split(b"\0", 1)[0].decode("utf-8", errors="replace")


def parse_ko(path: Path) -> dict:
    data = path.read_bytes()
    if data[:6] != b"\x7fELF\x02\x01":
        raise ValueError(f"{path}: not little-endian ELF64")
    e_type, e_machine, _, _, _, e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = (
        struct.unpack_from("<HHIQQQIHHHHHH", data, 16)
    )
    if e_type != 1 or e_machine != 183:
        raise ValueError(f"{path}: not AArch64 relocatable module (type={e_type}, machine={e_machine})")
    sections = [
        struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize)
        for i in range(e_shnum)
    ]

    def payload(sec):
        off, sz = sec[4], sec[5]
        return data[off : off + sz]

    shstr = payload(sections[e_shstrndx])
    named = {cstring(shstr, s[0]): s for s in sections}

    modinfo_raw = [
        e.decode("utf-8", errors="replace")
        for e in payload(named[".modinfo"]).split(b"\0")
        if b"=" in e
    ]
    modinfo = {}
    for entry in modinfo_raw:
        k, v = entry.split("=", 1)
        modinfo.setdefault(k, []).append(v)

    comment = payload(named[".comment"]).replace(b"\0", b"\n").decode("utf-8", errors="replace").strip()

    this_mod_sec = named.get(".gnu.linkonce.this_module")
    this_mod_size = this_mod_sec[5] if this_mod_sec else 0
    this_mod_name_offset = -1
    if this_mod_sec:
        tm_bytes = payload(this_mod_sec)
        mod_name = modinfo.get("name", [""])[0].encode("utf-8")
        if mod_name:
            this_mod_name_offset = tm_bytes.find(mod_name + b"\0")

    versions = {}
    if "__versions" in named:
        raw = payload(named["__versions"])
        if len(raw) % 64 != 0:
            raise ValueError(f"{path}: unexpected __versions record size")
        for off in range(0, len(raw), 64):
            crc = struct.unpack_from("<Q", raw, off)[0]
            name = cstring(raw[off + 8 : off + 64])
            if name:
                versions[name] = f"0x{crc:08x}"
    if "__version_ext_names" in named and "__version_ext_crcs" in named:
        raw_names = payload(named["__version_ext_names"]).rstrip(b"\0").split(b"\0")
        raw_crcs = payload(named["__version_ext_crcs"])
        for i, rn in enumerate(raw_names):
            if rn:
                crc = struct.unpack_from("<I", raw_crcs, i * 4)[0]
                versions[rn.decode("utf-8", errors="replace")] = f"0x{crc:08x}"

    undefined = []
    cfi_undef = []
    symbol_sizes = {}
    if ".symtab" in named:
        sec = named[".symtab"]
        raw = payload(sec)
        strtab = payload(sections[sec[6]])
        for off in range(0, len(raw), 24):
            st_name, st_info, _, st_shndx, _, st_size = struct.unpack_from("<IBBHQQ", raw, off)
            name = cstring(strtab, st_name)
            if name and st_shndx == 0 and (st_info >> 4) in (1, 2):
                undefined.append(name)
                if name.startswith("__cfi_"):
                    cfi_undef.append(name)
            if name and st_shndx != 0 and (st_info & 0xF) == 1:  # STT_OBJECT
                base_name = name.split(".", 1)[0]
                if base_name in ("wlan_hdd_cfg80211_ops", "wlan_drv_ops", "pld_pcie_ops"):
                    symbol_sizes.setdefault(base_name, []).append(st_size)

    for k in symbol_sizes:
        symbol_sizes[k] = sorted(symbol_sizes[k])

    return {
        "file": str(path),
        "file_size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "comment": comment,
        "vermagic": modinfo.get("vermagic", [""])[0],
        "name": modinfo.get("name", [""])[0],
        "depends": modinfo.get("depends", [""])[0],
        "this_module_size": this_mod_size,
        "this_module_name_offset": this_mod_name_offset,
        "symbol_sizes": symbol_sizes,
        "versions_count": len(versions),
        "versions": versions,
        "undefined_count": len(set(undefined)),
        "cfi_undefined": sorted(set(cfi_undef)),
        "signature_trailer_present": data.endswith(b"~Module signature appended~\n"),
    }


def load_symvers(path: Path) -> dict[str, str]:
    sv = {}
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) >= 2:
            sv[parts[1]] = f"0x{int(parts[0], 16):08x}"
    return sv


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("ko", type=Path)
    ap.add_argument("--stock-json", type=Path, required=True)
    ap.add_argument("--symvers", type=Path, required=True)
    ap.add_argument("--expected-vermagic", default="")
    ap.add_argument("--ignore-missing-stock", default="", help="Comma-separated OEM-only stock symbols to ignore")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()

    built = parse_ko(args.ko)
    stock = json.loads(args.stock_json.read_text())
    symvers = load_symvers(args.symvers)

    stock_vermagic = ""
    for e in stock["modinfo"]:
        if e.startswith("vermagic="):
            stock_vermagic = e.split("=", 1)[1]
    expected_vermagic = args.expected_vermagic or stock_vermagic
    stock_suffix = stock_vermagic.split(" ", 1)[1] if " " in stock_vermagic else stock_vermagic
    built_suffix = built["vermagic"].split(" ", 1)[1] if " " in built["vermagic"] else built["vermagic"]

    exp_tm_size = stock.get("this_module_size", 1536)
    exp_tm_off = stock.get("this_module_name_offset", 24)
    stock_sym_sizes = stock.get("symbol_sizes", {})
    exp_cfg_ops = stock_sym_sizes.get("wlan_hdd_cfg80211_ops", [1032])
    exp_drv_ops = stock_sym_sizes.get("wlan_drv_ops", [144, 704])
    exp_pld_ops = stock_sym_sizes.get("pld_pcie_ops", [168])

    unknown_syms = sorted(k for k in built["versions"] if k not in symvers)
    crc_mismatches = {
        k: {"built": built["versions"][k], "symvers": symvers[k]}
        for k in built["versions"]
        if k in symvers and built["versions"][k] != symvers[k]
    }
    stock_versions = {k: f"0x{int(v, 16):08x}" for k, v in stock["versions"].items()}
    stock_crc_mismatches = {
        k: {"built": built["versions"][k], "stock": stock_versions[k]}
        for k in built["versions"]
        if k in stock_versions and built["versions"][k] != stock_versions[k]
    }
    extra_vs_stock = sorted(set(built["versions"]) - set(stock_versions))
    ignored_missing = {s.strip() for s in args.ignore_missing_stock.split(",") if s.strip()}
    missing_vs_stock = sorted((set(stock_versions) - set(built["versions"])) - ignored_missing)

    # Expected wlan_drv_ops sizes: global struct pld_driver_ops (144) + static struct net_device_ops (704),
    # plus optional static wlan_mon_drv_ops / AWDL ops if identically named (only wlan_drv_ops has two).
    checks = {
        "vermagic_match": built["vermagic"] == expected_vermagic,
        "vermagic_flags_match": built_suffix == stock_suffix,
        "name_match": built["name"] == "qca_cld3_peach_v2",
        "this_module_size_match": built["this_module_size"] == exp_tm_size,
        "this_module_name_offset_match": built["this_module_name_offset"] == exp_tm_off,
        "zero_unknown_symbols": len(unknown_syms) == 0,
        "zero_symvers_crc_mismatches": len(crc_mismatches) == 0,
        "zero_stock_crc_mismatches": len(stock_crc_mismatches) == 0,
        "zero_cfi_external_symbols": len(built["cfi_undefined"]) == 0,
        "cfg80211_ops_size_match": built["symbol_sizes"].get("wlan_hdd_cfg80211_ops") == exp_cfg_ops,
        "wlan_drv_ops_sizes_match": built["symbol_sizes"].get("wlan_drv_ops") == exp_drv_ops,
        "pld_pcie_ops_size_match": built["symbol_sizes"].get("pld_pcie_ops") == exp_pld_ops,
        "zero_missing_stock_symbols": len(missing_vs_stock) == 0,
    }
    passed = all(checks.values())

    report = {
        "status": "PASS" if passed else "FAIL",
        "checks": checks,
        "built": {k: v for k, v in built.items() if k != "versions"},
        "expected": {
            "vermagic": expected_vermagic,
            "stock_vermagic": stock_vermagic,
            "this_module_size": exp_tm_size,
            "this_module_name_offset": exp_tm_off,
            "symbol_sizes": {
                "wlan_hdd_cfg80211_ops": exp_cfg_ops,
                "wlan_drv_ops": exp_drv_ops,
                "pld_pcie_ops": exp_pld_ops,
            },
            "stock_versions_count": len(stock_versions),
        },
        "unknown_symbols": unknown_syms,
        "symvers_crc_mismatches": crc_mismatches,
        "stock_crc_mismatches": stock_crc_mismatches,
        "extra_symbols_vs_stock_in_symvers": extra_vs_stock,
        "missing_symbols_vs_stock": missing_vs_stock,
    }

    text = json.dumps(report, indent=2) + "\n"
    if args.out:
        args.out.write_text(text)
    print(text, end="")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
