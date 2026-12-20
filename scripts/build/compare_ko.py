#!/usr/bin/env python3
"""Compare a rebuilt .ko against the stock module (or a committed stock receipt).

Verifies everything that decides whether a rebuilt kernel module is a faithful
reproduction of stock:

  - ELF section table  - same sections at the same sizes (code/data parity)
  - .modinfo           - vermagic, module name, depends, ...
  - __versions         - the CONFIG_MODVERSIONS import CRC map; a single CRC
                         mismatch makes the kernel refuse to load the module
  - symbol profile     - symbol counts by bind/type (catches packaging strips)
  - .comment           - compiler identity

SHA-256 is reported, but byte-exactness is NOT required: ThinLTO-promoted
symbol names (.str.N.llvm.<hash>) embed a build-path-derived module hash and
are not reproducible across build machines (name-only differences, no
functional effect). Parity, not bit-exactness, is the pass criterion.

Usage:
  compare_ko.py BUILT.ko STOCK.ko               # built vs stock, directly
  compare_ko.py --emit-receipt R.json STOCK.ko  # write a receipt from stock
  compare_ko.py --receipt R.json BUILT.ko       # verify a build vs receipt

Exit 0 = parity on all compared aspects, 1 = differences found.
"""
import argparse
import hashlib
import json
import struct
import sys
from collections import Counter
from pathlib import Path

STB = {0: "LOCAL", 1: "GLOBAL", 2: "WEAK"}
STT = {0: "NOTYPE", 1: "OBJECT", 2: "FUNC", 3: "SECTION", 4: "FILE"}


def cstr(data, off=0):
    return data[off:].split(b"\0", 1)[0].decode("utf-8", "replace")


def parse_ko(path):
    data = Path(path).read_bytes()
    if data[:6] != b"\x7fELF\x02\x01":
        raise SystemExit(f"{path}: not a little-endian ELF64 file")
    e_shoff = struct.unpack_from("<Q", data, 40)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 58)
    secs = [struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize)
            for i in range(e_shnum)]
    shstr = data[secs[e_shstrndx][4]:secs[e_shstrndx][4] + secs[e_shstrndx][5]]
    named = {cstr(shstr, s[0]): s for s in secs}

    out = {
        "path": str(path),
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
        "sections": {name: s[5] for name, s in named.items()},
    }

    modinfo = []
    if ".modinfo" in named:
        s = named[".modinfo"]
        modinfo = sorted(e.decode("utf-8", "replace")
                         for e in data[s[4]:s[4] + s[5]].split(b"\0") if e)
    out["modinfo"] = modinfo

    versions = {}
    if "__versions" in named:
        s = named["__versions"]
        blob = data[s[4]:s[4] + s[5]]
        entsize = s[9] or 64
        for i in range(len(blob) // entsize):
            (crc,) = struct.unpack_from("<Q", blob, i * entsize)
            name = cstr(blob, i * entsize + 8)
            if name:
                versions[name] = f"0x{crc:08x}"
    out["versions"] = versions

    comment = ""
    if ".comment" in named:
        s = named[".comment"]
        comment = cstr(data[s[4]:s[4] + s[5]])
    out["comment"] = comment

    profile = Counter()
    if ".symtab" in named and ".strtab" in named:
        st = named[".symtab"]
        entsize = st[9] or 24
        for i in range(st[5] // entsize):
            off = st[4] + i * entsize
            nm, info = struct.unpack_from("<IB", data, off)
            if not nm:
                continue  # null symbol
            bind, typ = info >> 4, info & 0xF
            profile[f"{STB.get(bind, bind)} {STT.get(typ, typ)}"] += 1
    out["symbol_profile"] = dict(sorted(profile.items()))
    return out


def compare(built, stock, stock_label):
    ok = True
    print(f"built: {built['path']}  sha256={built['sha256']}")
    print(f"{stock_label}: {stock.get('path', '<receipt>')}  sha256={stock['sha256']}")
    if built["sha256"] == stock["sha256"]:
        print("SHA-256: IDENTICAL — bit-exact reproduction")
        return 0
    print("SHA-256: different — structural comparison:")

    bs, ss = set(built["sections"]), set(stock["sections"])
    if bs - ss:
        print(f"  sections only in built: {sorted(bs - ss)}")
        ok = False
    if ss - bs:
        print(f"  sections only in stock: {sorted(ss - bs)}")
        ok = False
    mismatches = [n for n in sorted(bs & ss) if built["sections"][n] != stock["sections"][n]]
    for name in mismatches:
        print(f"  section {name}: size built={built['sections'][name]} stock={stock['sections'][name]}")
    print(f"  sections compared: {len(bs & ss)}, size mismatches: {len(mismatches)}")
    if mismatches:
        ok = False

    bm, sm = set(built["modinfo"]), set(stock["modinfo"])
    if bm - sm:
        print(f"  modinfo only in built: {sorted(bm - sm)}")
        ok = False
    if sm - bm:
        print(f"  modinfo only in stock: {sorted(sm - bm)}")
        ok = False
    if not (bm ^ sm):
        print(f"  modinfo: identical ({len(bm)} entries)")

    bv, sv = built["versions"], stock["versions"]
    only_b = set(bv) - set(sv)
    only_s = set(sv) - set(bv)
    crc_diff = {k for k in set(bv) & set(sv) if bv[k] != sv[k]}
    print(f"  __versions: built={len(bv)} stock={len(sv)} "
          f"only-built={len(only_b)} only-stock={len(only_s)} crc-mismatch={len(crc_diff)}")
    if only_b:
        print(f"    only in built: {sorted(only_b)[:10]}{' ...' if len(only_b) > 10 else ''}")
    if only_s:
        print(f"    only in stock: {sorted(only_s)[:10]}{' ...' if len(only_s) > 10 else ''}")
    if crc_diff:
        print(f"    crc mismatches: {sorted(crc_diff)[:10]}{' ...' if len(crc_diff) > 10 else ''}")
    if only_b or only_s or crc_diff:
        ok = False

    if built["symbol_profile"] != stock["symbol_profile"]:
        print("  symbol profile differs:")
        for key in sorted(set(built["symbol_profile"]) | set(stock["symbol_profile"])):
            b, s = built["symbol_profile"].get(key, 0), stock["symbol_profile"].get(key, 0)
            if b != s:
                print(f"    {key}: built={b} stock={s}")
        ok = False
    else:
        print(f"  symbol profile: identical ({sum(built['symbol_profile'].values())} symbols)")

    if built["comment"] != stock["comment"]:
        print(f"  .comment differs:\n    built: {built['comment']}\n    stock: {stock['comment']}")
        ok = False
    elif built["comment"]:
        print(f"  .comment: identical ({built['comment'][:58]}...)")

    print("VERDICT:", "STRUCTURALLY IDENTICAL (byte diffs only)" if ok else "STRUCTURAL DIFFERENCES")
    return 0 if ok else 1


def emit_receipt(ko_path, out_path):
    parsed = parse_ko(ko_path)
    receipt = {
        "_description": ("Stock kernel-module ABI receipt, generated by "
                         "scripts/build/compare_ko.py --emit-receipt. Verify a "
                         "rebuild with: compare_ko.py --receipt <this file> BUILT.ko"),
        "sha256": parsed["sha256"],
        "size": parsed["size"],
        "sections": parsed["sections"],
        "modinfo": parsed["modinfo"],
        "versions": parsed["versions"],
        "symbol_profile": parsed["symbol_profile"],
        "comment": parsed["comment"],
    }
    Path(out_path).write_text(json.dumps(receipt, indent=1, sort_keys=True) + "\n")
    print(f"receipt: {out_path}")
    print(f"  sha256={parsed['sha256']}  sections={len(parsed['sections'])}  "
          f"modinfo={len(parsed['modinfo'])}  versions={len(parsed['versions'])}  "
          f"symbols={sum(parsed['symbol_profile'].values())}")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--receipt", metavar="R.json",
                   help="verify the KO against this committed stock receipt")
    p.add_argument("--emit-receipt", metavar="R.json", dest="emit",
                   help="write a stock receipt from the KO")
    p.add_argument("kos", nargs="+", metavar="KO",
                   help="BUILT.ko STOCK.ko (compare), or one KO with --receipt/--emit-receipt")
    args = p.parse_args()

    if args.emit and args.receipt:
        p.error("--emit-receipt and --receipt are mutually exclusive")
    if args.emit:
        if len(args.kos) != 1:
            p.error("--emit-receipt takes exactly one KO")
        emit_receipt(args.kos[0], args.emit)
        return 0
    if args.receipt:
        if len(args.kos) != 1:
            p.error("--receipt takes exactly one KO")
        receipt = json.loads(Path(args.receipt).read_text())
        receipt["path"] = args.receipt
        return compare(parse_ko(args.kos[0]), receipt, "receipt")
    if len(args.kos) != 2:
        p.error("compare mode takes exactly two KOs: BUILT.ko STOCK.ko")
    return compare(parse_ko(args.kos[0]), parse_ko(args.kos[1]), "stock")


if __name__ == "__main__":
    sys.exit(main())
