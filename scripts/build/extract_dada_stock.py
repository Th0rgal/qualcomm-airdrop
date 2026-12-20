#!/usr/bin/env python3
"""Extract stock Xiaomi 15 (dada OS3.0.307.0.WOCCNXM) kernel/WLAN artifacts via HTTP Range."""
import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import urllib.request
import zlib
from pathlib import Path

ROM_URL = (
    "https://sourceforge.net/projects/xiaomi-eu-multilang-miui-roms/files/"
    "xiaomi.eu/HyperOS-STABLE-RELEASES/HyperOS3.0/"
    "xiaomi.eu_DADA_OS3.0.307.0.WOCCNXM_16_3b302ef743.zip/download"
)
UA = "Wget/1.21.4"


def resolve_rom_url(url: str) -> tuple[str, int]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        final_url = r.geturl()
        cr = r.headers["Content-Range"]
        total = int(cr.split("/")[-1])
    return final_url, total


def read_zip_directory(final_url: str, total: int) -> dict[str, dict]:
    tail = min(262144, total)
    req = urllib.request.Request(
        final_url, headers={"User-Agent": UA, "Range": f"bytes={total - tail}-{total - 1}"}
    )
    data = urllib.request.urlopen(req, timeout=30).read()
    eocd = data.rfind(b"PK\x05\x06")
    z64 = data.rfind(b"PK\x06\x06", 0, eocd)
    if z64 != -1:
        _, _, _, _, _, _, _, _, cd_size, cd_off = struct.unpack_from("<4sQHHIIQQQQ", data, z64)
    else:
        _, _, _, _, _, cd_size, cd_off, _ = struct.unpack_from("<4sHHHHIIH", data, eocd)

    req_cd = urllib.request.Request(
        final_url, headers={"User-Agent": UA, "Range": f"bytes={cd_off}-{cd_off + cd_size - 1}"}
    )
    cd = urllib.request.urlopen(req_cd, timeout=30).read()
    entries = {}
    pos = 0
    while pos < len(cd) and cd[pos : pos + 4] == b"PK\x01\x02":
        _, _, _, _, comp, _, _, crc, csz, usz, nlen, elen, clen, _, _, _, lhoff = struct.unpack_from(
            "<4sHHHHHHIIIHHHHHII", cd, pos
        )
        name = cd[pos + 46 : pos + 46 + nlen].decode("utf-8", "replace")
        extra = cd[pos + 46 + nlen : pos + 46 + nlen + elen]
        ep = 0
        while ep + 4 <= len(extra):
            eid, esz = struct.unpack_from("<HH", extra, ep)
            if eid == 1:
                vals = extra[ep + 4 : ep + 4 + esz]
                vp = 0
                if usz == 0xFFFFFFFF and vp + 8 <= len(vals):
                    usz = struct.unpack_from("<Q", vals, vp)[0]
                    vp += 8
                if csz == 0xFFFFFFFF and vp + 8 <= len(vals):
                    csz = struct.unpack_from("<Q", vals, vp)[0]
                    vp += 8
                if lhoff == 0xFFFFFFFF and vp + 8 <= len(vals):
                    lhoff = struct.unpack_from("<Q", vals, vp)[0]
                    vp += 8
            ep += 4 + esz
        entries[name] = {"comp": comp, "csz": csz, "usz": usz, "lhoff": lhoff}
        pos += 46 + nlen + elen + clen
    return entries


def get_data_offset(final_url: str, lhoff: int) -> int:
    req = urllib.request.Request(
        final_url, headers={"User-Agent": UA, "Range": f"bytes={lhoff}-{lhoff + 255}"}
    )
    hdr = urllib.request.urlopen(req, timeout=30).read()
    _, _, _, _, _, _, _, _, _, nlen, elen = struct.unpack_from("<4sHHHHHIIIHH", hdr, 0)
    return lhoff + 30 + nlen + elen


def download_zip_entry(final_url: str, entry: dict, dst: Path):
    doff = get_data_offset(final_url, entry["lhoff"])
    csz = entry["csz"]
    req = urllib.request.Request(
        final_url, headers={"User-Agent": UA, "Range": f"bytes={doff}-{doff + csz - 1}"}
    )
    dec = zlib.decompressobj(-15) if entry["comp"] == 8 else None
    with urllib.request.urlopen(req, timeout=180) as resp, open(dst, "wb") as fh:
        while True:
            chunk = resp.read(1048576)
            if not chunk:
                break
            fh.write(dec.decompress(chunk) if dec else chunk)
        if dec:
            fh.write(dec.flush())


def stream_sparse_partition(
    final_url: str, entry: dict, start_block: int, num_blocks: int, dst: Path
):
    doff = get_data_offset(final_url, entry["lhoff"])
    csz = entry["csz"]
    target_start = start_block * 4096
    target_len = num_blocks * 4096
    target_end = target_start + target_len

    req = urllib.request.Request(
        final_url, headers={"User-Agent": UA, "Range": f"bytes={doff}-{doff + csz - 1}"}
    )
    dec = zlib.decompressobj(-15)
    buf = bytearray()
    state = "FHDR"
    logical = 0
    ctype = cblks = crem = 0

    with open(dst, "wb") as out_f:
        out_f.truncate(target_len)
        with urllib.request.urlopen(req, timeout=300) as resp:
            while logical < target_end:
                chunk = resp.read(1048576)
                if not chunk:
                    break
                buf.extend(dec.decompress(chunk))
                while True:
                    if state == "FHDR":
                        if len(buf) < 28:
                            break
                        _, _, _, fhdr_sz, _, _, _, _, _ = struct.unpack_from("<IHHHHIIII", buf, 0)
                        del buf[:fhdr_sz]
                        state = "CHDR"
                    elif state == "CHDR":
                        if len(buf) < 12:
                            break
                        ctype, _, cblks, ctotal = struct.unpack_from("<HHII", buf, 0)
                        del buf[:12]
                        if ctype == 0xCAC1:
                            crem = ctotal - 12
                            state = "RAW"
                        elif ctype == 0xCAC2:
                            state = "FILL"
                        elif ctype == 0xCAC3:
                            logical += cblks * 4096
                            if logical >= target_end:
                                break
                        elif ctype == 0xCAC4:
                            crem = 4
                            state = "SKIP"
                    elif state == "FILL":
                        if len(buf) < 4:
                            break
                        fill_val = bytes(buf[:4])
                        del buf[:4]
                        plen = cblks * 4096
                        s = max(logical, target_start)
                        e = min(logical + plen, target_end)
                        if e > s and fill_val != b"\x00\x00\x00\x00":
                            out_f.seek(s - target_start)
                            out_f.write(fill_val * ((e - s) // 4))
                        logical += plen
                        state = "CHDR"
                        if logical >= target_end:
                            break
                    elif state == "SKIP":
                        if len(buf) < crem:
                            break
                        del buf[:crem]
                        state = "CHDR"
                    elif state == "RAW":
                        if not buf:
                            break
                        take = min(len(buf), crem)
                        s = max(logical, target_start)
                        e = min(logical + take, target_end)
                        if e > s:
                            out_f.seek(s - target_start)
                            out_f.write(buf[s - logical : e - logical])
                        del buf[:take]
                        logical += take
                        crem -= take
                        if crem == 0:
                            state = "CHDR"
                            if logical >= target_end:
                                break


def parse_lp_partitions(final_url: str, super0_entry: dict) -> dict[str, tuple[int, int]]:
    doff = get_data_offset(final_url, super0_entry["lhoff"])
    req = urllib.request.Request(
        final_url, headers={"User-Agent": UA, "Range": f"bytes={doff}-{doff + 262143}"}
    )
    out = zlib.decompressobj(-15).decompress(urllib.request.urlopen(req, timeout=30).read())
    _, _, _, fhdr_sz, chdr_sz, blk_sz, _, _, _ = struct.unpack_from("<IHHHHIIII", out, 0)
    pos = fhdr_sz
    logical = 0
    raw_super = bytearray(131072)
    while pos + chdr_sz <= len(out) and logical < 131072:
        ctype, _, cblks, ctotal = struct.unpack_from("<HHII", out, pos)
        payload = out[pos + chdr_sz : pos + ctotal]
        plen = cblks * blk_sz
        if ctype == 0xCAC1:
            end = min(131072, logical + len(payload))
            if end > logical:
                raw_super[logical:end] = payload[: end - logical]
        logical += plen
        pos += ctotal
    idx = raw_super.find(b"0PLA")
    assert idx != -1, "LpMetadataHeader not found"
    _, _, _, hsz = struct.unpack_from("<IHHI", raw_super, idx)
    p_off, p_num, p_esz = struct.unpack_from("<III", raw_super, idx + 80)
    e_off, e_num, e_esz = struct.unpack_from("<III", raw_super, idx + 92)
    tbase = idx + hsz
    extents = [
        struct.unpack_from("<QIQI", raw_super, tbase + e_off + i * e_esz) for i in range(e_num)
    ]
    parts = {}
    for i in range(p_num):
        raw_name, _, first_ext, num_ext, _ = struct.unpack_from(
            "<36sIIII", raw_super, tbase + p_off + i * p_esz
        )
        pname = raw_name.split(b"\x00", 1)[0].decode("utf-8", "replace")
        if num_ext == 1:
            num_sec, _, phys_sec, _ = extents[first_ext]
            parts[pname] = (phys_sec // 8, num_sec // 8)
    return parts


def find_chunk_for_block(final_url: str, entries: dict, target_blk: int) -> tuple[str, dict]:
    chunks = []
    for k, v in entries.items():
        if k.startswith("images/super.img."):
            doff = get_data_offset(final_url, v["lhoff"])
            buf = urllib.request.urlopen(
                urllib.request.Request(final_url, headers={"User-Agent": UA, "Range": f"bytes={doff}-{doff + 4095}"}),
                timeout=30,
            ).read()
            out = zlib.decompressobj(-15).decompress(buf)
            _, _, _, fhdr_sz, _, _, _, _, _ = struct.unpack_from("<IHHHHIIII", out, 0)
            ctype, _, cblks, _ = struct.unpack_from("<HHII", out, fhdr_sz)
            start_blk = cblks if ctype == 0xCAC3 else 0
            chunks.append((start_blk, k, v))
    chunks.sort()
    chosen = None
    for sblk, k, v in chunks:
        if sblk <= target_blk:
            chosen = (k, v)
    assert chosen is not None
    return chosen


def parse_kallsyms_from_arm64_image(img: bytes) -> dict[str, int]:
    """Locate Linux 6.x kallsyms tables in an uncompressed ARM64 Image."""
    # Find kallsyms_token_table: ASCII strings for tokens separated by NUL, preceded by kallsyms_markers.
    # Specifically, look for the exact ASCII sequence b"0\x001\x002\x003\x004\x005\x006\x007\x008\x009\x00"
    # or search kallsyms_token_index: 256 increasing uint16 offsets starting at 0!
    # Even simpler: find "kallsyms_token_table" or typical ASCII token table after markers.
    # On Linux 6.6 ARM64 Image, kernel text is mapped at VA = kimage_vaddr (typically 0xffffffc080000000).
    # kallsyms_offsets is an array of int32 (relative to kallsyms_relative_base) OR uint64 addresses.
    # Linux 6.6 uses CONFIG_KALLSYMS_BASE_RELATIVE=y:
    #   kallsyms_offsets[] (int32, 8-byte aligned), followed by kallsyms_relative_base (uint64),
    #   kallsyms_num_syms (uint32/uint64, 8-byte aligned), kallsyms_names[], kallsyms_markers[],
    #   kallsyms_token_table[], kallsyms_token_index[256].
    # Let's locate kallsyms_token_index first: 256 strictly increasing uint16s starting with 0x0000,
    # where entry[i] - entry[i-1] <= 32 and entry[255] < 4096.
    n = len(img)
    candidates = []
    # Scan 8-byte aligned positions in the second half of Image
    start_scan = (n // 3) & ~7
    for off in range(start_scan, n - 512, 8):
        if img[off : off + 2] != b"\x00\x00":
            continue
        vals = struct.unpack_from("<256H", img, off)
        ok = True
        for i in range(1, 256):
            diff = vals[i] - vals[i - 1]
            if diff <= 0 or diff > 32:
                ok = False
                break
        if ok and vals[255] < 4096:
            # Verify preceding bytes look like NUL-terminated ASCII token table
            # Check backwards up to 4096 bytes for the start of token_table
            # token_table ends with vals[255] + len(last_token) + 1 aligned to 8
            # Let's check if the ASCII region right before `off` has printable tokens
            tok_end = off
            # Find where token_table starts: walk back until non-ASCII or align check
            # Actually token_table[0] starts at some 8-byte aligned offset `tt` where
            # `tt + vals[255] < off` and `off - (tt + vals[255]) <= 32` and `img[tt + vals[k] - 1] == 0` for all k>=1!
            for tt in range(max(0, off - 4096), off, 8):
                if tt + vals[255] >= off:
                    continue
                if all(img[tt + v - 1] == 0 for v in vals[1:32]):
                    # Verify last token ends with NUL before padding to `off`
                    end_nul = img.find(b"\x00", tt + vals[255])
                    if end_nul != -1 and ((end_nul + 8) & ~7) == off:
                        candidates.append((tt, off, vals))
                        break
    assert candidates, "Could not locate kallsyms_token_table/index in Image"
    tt_off, ti_off, tok_idx = candidates[-1]
    tokens = [
        img[tt_off + tok_idx[i] : img.find(b"\x00", tt_off + tok_idx[i])].decode("ascii", "replace")
        for i in range(256)
    ]

    offs_off = ti_off + 512
    markers_off = None
    num_syms = None
    names_off = None
    for mo in range(tt_off - 8, max(0, tt_off - 8192), -8):
        m0, m1, m2 = struct.unpack_from("<III", img, mo)
        if m0 == 0 and 1500 <= m1 <= 5000 and 1500 <= (m2 - m1) <= 5000:
            cnt = (tt_off - mo) // 4
            mvals = struct.unpack_from(f"<{cnt}I", img, mo)
            last_marker = max(mvals)
            valid = sum(1 for x in mvals if x > 0) + 1
            scan_start = max(0, (mo - last_marker - 8192) & ~7)
            scan_end = min(mo, (mo - last_marker + 16) & ~7)
            for no in range(scan_start, scan_end, 8):
                ns = struct.unpack_from("<Q", img, no)[0]
                if (valid - 1) * 256 < ns <= valid * 256:
                    rb_off = offs_off + ((ns * 4 + 7) & ~7)
                    if rb_off + 8 <= n:
                        rel_base = struct.unpack_from("<Q", img, rb_off)[0]
                        if (rel_base >> 32) == 0xFFFFFFC0:
                            markers_off = mo
                            num_syms = ns
                            names_off = no + 8
                            break
            if markers_off is not None:
                break
    assert markers_off is not None, "Could not locate kallsyms_markers/names"

    rel_base_off = offs_off + ((num_syms * 4 + 7) & ~7)
    rel_base = struct.unpack_from("<Q", img, rel_base_off)[0]
    offs = struct.unpack_from(f"<{num_syms}i", img, offs_off)
    print(f"kallsyms: num_syms={num_syms} rel_base=0x{rel_base:x} offs_off=0x{offs_off:x}")

    syms = {}
    p = names_off
    for i in range(num_syms):
        slen = img[p]
        p += 1
        if slen & 0x80:
            slen = (slen & 0x7F) | (img[p] << 7)
            p += 1
        comp = img[p : p + slen]
        p += slen
        name = "".join(tokens[b] for b in comp)
        sym_name = name[1:]
        if sym_name not in syms and offs[i] >= 0:
            syms[sym_name] = offs[i]
    return syms


def extract_vmlinux_symvers(img: bytes) -> dict[str, tuple[str, str, str]]:
    """Return {sym: (crc_hex, export_type, ns)} from uncompressed ARM64 Image."""
    syms = parse_kallsyms_from_arm64_image(img)
    required = [
        "__start___ksymtab",
        "__stop___ksymtab",
        "__start___ksymtab_gpl",
        "__stop___ksymtab_gpl",
        "__start___kcrctab",
        "__start___kcrctab_gpl",
    ]
    for r in required:
        assert r in syms, f"Missing {r} in kallsyms"

    # Determine VA<->file offset delta using _text / __start_rodata vs Image layout
    # `offs[i] - min_off` already gives file offset if _head is at 0! Verify:
    # `linux_banner` in kallsyms should match img[syms['linux_banner'] : ...].startswith(b'Linux version')
    lb_off = syms["linux_banner"]
    assert img[lb_off : lb_off + 13] == b"Linux version", f"Offset check failed at 0x{lb_off:x}: {img[lb_off:lb_off+32]}"

    out = {}
    for kind, kstart, kstop, cstart in [
        ("EXPORT_SYMBOL", "__start___ksymtab", "__stop___ksymtab", "__start___kcrctab"),
        ("EXPORT_SYMBOL_GPL", "__start___ksymtab_gpl", "__stop___ksymtab_gpl", "__start___kcrctab_gpl"),
    ]:
        ks = syms[kstart]
        ke = syms[kstop]
        cs = syms[cstart]
        count = (ke - ks) // 12
        for idx in range(count):
            entry_off = ks + idx * 12
            val_off, name_off, ns_off = struct.unpack_from("<iii", img, entry_off)
            name_abs = (entry_off + 4) + name_off
            sname = img[name_abs : img.find(b"\x00", name_abs)].decode("utf-8", "replace")
            ns = ""
            if ns_off != 0:
                ns_abs = (entry_off + 8) + ns_off
                ns = img[ns_abs : img.find(b"\x00", ns_abs)].decode("utf-8", "replace")
            crc = struct.unpack_from("<I", img, cs + idx * 4)[0]
            out[sname] = (f"0x{crc:08x}", kind, ns)
    return out


def cstring(data: bytes, offset: int = 0) -> str:
    return data[offset:].split(b"\0", 1)[0].decode("utf-8", errors="replace")


def parse_ko_exports(ko_path: Path) -> dict[str, tuple[str, str, str]]:
    data = ko_path.read_bytes()
    e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<QIHHHHHH", data, 40)
    sections = [
        struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize) for i in range(e_shnum)
    ]

    def payload(sec):
        return data[sec[4] : sec[4] + sec[5]]

    shstr = payload(sections[e_shstrndx])
    named = {cstring(shstr, s[0]): s for s in sections}

    crcs = {}
    if ".symtab" in named:
        sec = named[".symtab"]
        raw = payload(sec)
        strtab = payload(sections[sec[6]])
        for off in range(0, len(raw), 24):
            st_name, st_info, _, st_shndx, st_value, _ = struct.unpack_from("<IBBHQQ", raw, off)
            name = cstring(strtab, st_name)
            if name.startswith("__crc_"):
                if st_shndx == 0xFFF1:
                    crcs[name[6:]] = st_value & 0xFFFFFFFF
                elif 0 < st_shndx < len(sections):
                    sec_data = payload(sections[st_shndx])
                    if st_value + 4 <= len(sec_data):
                        crcs[name[6:]] = struct.unpack_from("<I", sec_data, st_value)[0]

    out = {}
    mod_name = ko_path.stem
    if ".modinfo" in named:
        for e in payload(named[".modinfo"]).split(b"\0"):
            if e.startswith(b"name="):
                mod_name = e[5:].decode("utf-8", "replace")
                break

    for sname, crc in crcs.items():
        out[sname] = (f"0x{crc:08x}", f"lib/modules/{mod_name}", "EXPORT_SYMBOL")

    if not out and ".symtab" in named:
        symtab_raw = payload(named[".symtab"])
        for rela_name, csec_name, kind in [
            (".rela__ksymtab", "__kcrctab", "EXPORT_SYMBOL"),
            (".rela__ksymtab_gpl", "__kcrctab_gpl", "EXPORT_SYMBOL_GPL"),
        ]:
            if rela_name in named and csec_name in named:
                c_raw = payload(named[csec_name])
                rela_raw = payload(named[rela_name])
                for off in range(0, len(rela_raw), 24):
                    r_offset, r_info, r_addend = struct.unpack_from("<QQq", rela_raw, off)
                    if r_offset % 12 == 4:
                        idx = r_offset // 12
                        sym_idx = r_info >> 32
                        _, _, _, st_shndx, st_value, _ = struct.unpack_from(
                            "<IBBHQQ", symtab_raw, sym_idx * 24
                        )
                        if 0 < st_shndx < len(sections) and (idx + 1) * 4 <= len(c_raw):
                            target_data = payload(sections[st_shndx])
                            sname = cstring(target_data, st_value + r_addend)
                            crc = struct.unpack_from("<I", c_raw, idx * 4)[0]
                            out[sname] = (f"0x{crc:08x}", f"lib/modules/{mod_name}", kind)
    return out


def extract_stock_ko_abi(ko_path: Path) -> tuple[dict, str]:
    data = ko_path.read_bytes()
    e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<QIHHHHHH", data, 40)
    sections = [
        struct.unpack_from("<IIQQQQIIQQ", data, e_shoff + i * e_shentsize) for i in range(e_shnum)
    ]

    def payload(sec):
        return data[sec[4] : sec[4] + sec[5]]

    shstr = payload(sections[e_shstrndx])
    named = {cstring(shstr, s[0]): s for s in sections}

    modinfo = [
        e.decode("utf-8", errors="replace")
        for e in payload(named[".modinfo"]).split(b"\0")
        if b"=" in e
    ]
    comment = payload(named[".comment"]).replace(b"\0", b"\n").decode("utf-8", errors="replace").strip()

    this_mod_sec = named.get(".gnu.linkonce.this_module")
    this_mod_size = this_mod_sec[5] if this_mod_sec else 0
    this_mod_name_offset = -1
    if this_mod_sec:
        tm_bytes = payload(this_mod_sec)
        for e in modinfo:
            if e.startswith("name="):
                mname = e.split("=", 1)[1].encode("utf-8")
                this_mod_name_offset = tm_bytes.find(mname + b"\0")
                break

    versions = {}
    if "__versions" in named:
        raw = payload(named["__versions"])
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

    symbol_sizes = {}
    if ".symtab" in named:
        sec = named[".symtab"]
        raw = payload(sec)
        strtab = payload(sections[sec[6]])
        for off in range(0, len(raw), 24):
            st_name, st_info, _, st_shndx, _, st_size = struct.unpack_from("<IBBHQQ", raw, off)
            name = cstring(strtab, st_name)
            if name and st_shndx != 0 and (st_info & 0xF) == 1:
                base_name = name.split(".", 1)[0]
                if base_name in ("wlan_hdd_cfg80211_ops", "wlan_drv_ops", "pld_pcie_ops"):
                    symbol_sizes.setdefault(base_name, []).append(st_size)
    for k in symbol_sizes:
        symbol_sizes[k] = sorted(symbol_sizes[k])

    abi_json = {
        "file_size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "comment": comment,
        "modinfo": modinfo,
        "versions": versions,
        "this_module_size": this_mod_size,
        "this_module_name_offset": this_mod_name_offset,
        "symbol_sizes": symbol_sizes,
    }
    txt_lines = [
        "# Stock Xiaomi 15 (dada OS3.0.307.0.WOCCNXM) qca_cld3_peach_v2.ko ABI Reference",
        f"file_size={len(data)}",
        f"sha256={abi_json['sha256']}",
        "",
        "[.comment]",
        comment,
        "",
        "[.modinfo]",
        *modinfo,
        "",
        f"[.gnu.linkonce.this_module] size={this_mod_size}",
        f"name_offset={this_mod_name_offset}",
        "",
        "[symbol_sizes]",
        json.dumps(symbol_sizes),
    ]
    return abi_json, "\n".join(txt_lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--work-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    work = args.work_dir.resolve()
    out = args.out_dir.resolve()
    raw_dir = work / "stock-raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)

    print("[1/6] Resolving ROM URL & central directory...")
    final_url, total = resolve_rom_url(ROM_URL)
    entries = read_zip_directory(final_url, total)

    boot_img = raw_dir / "boot.img"
    if not boot_img.exists():
        print("[2/6] Downloading images/boot.img (~15 MB compressed)...")
        download_zip_entry(final_url, entries["images/boot.img"], boot_img)

    print("[2b] Extracting Image, IKCONFIG, and vmlinux CRCs from boot.img...")
    boot_bytes = boot_img.read_bytes()
    _, ksize, _, _, _ = struct.unpack_from("<8sIIII", boot_bytes, 0)
    kimg = boot_bytes[4096 : 4096 + ksize]
    ik_s = kimg.find(b"IKCFG_ST")
    ik_e = kimg.find(b"IKCFG_ED", ik_s)
    ik_cfg = gzip.decompress(kimg[ik_s + 8 : ik_e])
    (out / "boot_ikconfig.config").write_bytes(ik_cfg)
    for m in re.finditer(rb"Linux version 6\.6\.[0-9]+[^\x00\n]+", kimg):
        banner = m.group(0).decode("utf-8", "replace")
        (out / "kernel_banner.txt").write_text(banner + "\n")
        print("  Banner:", banner)
        break

    vmlinux_syms = extract_vmlinux_symvers(kimg)
    print(f"  Extracted {len(vmlinux_syms)} vmlinux exported symbols from boot.img")

    vboot_img = raw_dir / "vendor_boot.img"
    if not vboot_img.exists():
        print("[3/6] Downloading images/vendor_boot.img (~28 MB compressed)...")
        download_zip_entry(final_url, entries["images/vendor_boot.img"], vboot_img)

    vboot_unpacked = raw_dir / "vendor_boot_ramdisk"
    if not vboot_unpacked.exists():
        print("[3b] Unpacking vendor_boot ramdisk (LZ4 + CPIO)...")
        vb = vboot_img.read_bytes()
        _, _, page_sz, _, _, rsize = struct.unpack_from("<8sIIIII", vb, 0)
        off = ((2128 + page_sz - 1) // page_sz) * page_sz
        ramdisk_lz4 = raw_dir / "vendor_boot_ramdisk.lz4"
        ramdisk_lz4.write_bytes(vb[off : off + rsize])
        ramdisk_cpio = raw_dir / "vendor_boot_ramdisk.cpio"
        with open(ramdisk_cpio, "wb") as cf:
            subprocess.run(["lz4", "-dc", str(ramdisk_lz4)], stdout=cf, check=True)
        vboot_unpacked.mkdir(parents=True, exist_ok=True)
        with open(ramdisk_cpio, "rb") as cf:
            subprocess.run(["cpio", "-idm", "--quiet"], cwd=str(vboot_unpacked), stdin=cf, check=True)

    print("[4/6] Parsing super.img LpMetadata & streaming vendor_dlkm_a...")
    parts = parse_lp_partitions(final_url, entries["images/super.img.0"])
    v_start_blk, v_num_blks = parts["vendor_dlkm_a"]
    print(f"  vendor_dlkm_a: start_blk={v_start_blk} num_blks={v_num_blks}")
    vdlkm_img = raw_dir / "vendor_dlkm_a.erofs"
    if not vdlkm_img.exists():
        cname, centry = find_chunk_for_block(final_url, entries, v_start_blk)
        print(f"  Streaming {cname} for vendor_dlkm_a...")
        stream_sparse_partition(final_url, centry, v_start_blk, v_num_blks, vdlkm_img)

    vdlkm_unpacked = raw_dir / "vendor_dlkm_unpacked"
    if not vdlkm_unpacked.exists():
        print("[4b] Unpacking vendor_dlkm_a.erofs via loop mount...")
        mnt = raw_dir / "_erofs_mnt"
        mnt.mkdir(parents=True, exist_ok=True)
        subprocess.run(["mount", "-o", "loop,ro", "-t", "erofs", str(vdlkm_img), str(mnt)], check=True)
        try:
            subprocess.run(["cp", "-a", f"{mnt}/.", str(vdlkm_unpacked)], check=True)
        finally:
            subprocess.run(["umount", str(mnt)], check=False)

    stock_ko = next(vdlkm_unpacked.rglob("qca_cld3_peach_v2.ko"))
    shutil.copy2(stock_ko, out / "stock_qca_cld3_peach_v2.ko")
    print("  Found stock .ko:", stock_ko)
    for ini in vdlkm_unpacked.rglob("WCNSS_qcom_cfg.ini"):
        shutil.copy2(ini, out / "WCNSS_qcom_cfg.ini")
        print("  Found WCNSS_qcom_cfg.ini:", ini)

    print("[5/6] Generating stock_ko_abi.json & Module.symvers...")
    abi_json, abi_txt = extract_stock_ko_abi(stock_ko)
    (out / "stock_ko_abi.json").write_text(json.dumps(abi_json, indent=2) + "\n")
    (out / "stock_ko_abi.txt").write_text(abi_txt)

    # Collect module exports from vendor_boot + vendor_dlkm
    symvers_rows = {}
    for sname, (crc, kind, ns) in vmlinux_syms.items():
        symvers_rows[sname] = (crc, sname, "vmlinux", kind, ns)

    for ko_dir in [vboot_unpacked, vdlkm_unpacked]:
        for ko in sorted(ko_dir.rglob("*.ko")):
            ex = parse_ko_exports(ko)
            for sname, (crc, modpath, kind) in ex.items():
                symvers_rows[sname] = (crc, sname, modpath, kind, "")

    # Check if any symbol in stock_ko versions or extra AWDL symbols is missing
    needed = set(abi_json["versions"].keys()) | {"dev_close", "kstrtobool"}
    missing = sorted(s for s in needed if s not in symvers_rows)
    if missing:
        print(f"  Missing {len(missing)} symbols after vendor_boot+vendor_dlkm; extracting system_dlkm_a...", missing[:10])
        s_start_blk, s_num_blks = parts["system_dlkm_a"]
        sdlkm_img = raw_dir / "system_dlkm_a.erofs"
        if not sdlkm_img.exists():
            cname, centry = find_chunk_for_block(final_url, entries, s_start_blk)
            stream_sparse_partition(final_url, centry, s_start_blk, s_num_blks, sdlkm_img)
        sdlkm_unpacked = raw_dir / "system_dlkm_unpacked"
        if not sdlkm_unpacked.exists():
            mnt = raw_dir / "_erofs_mnt"
            mnt.mkdir(parents=True, exist_ok=True)
            subprocess.run(["mount", "-o", "loop,ro", "-t", "erofs", str(sdlkm_img), str(mnt)], check=True)
            try:
                subprocess.run(["cp", "-a", f"{mnt}/.", str(sdlkm_unpacked)], check=True)
            finally:
                subprocess.run(["umount", str(mnt)], check=False)
        for ko in sorted(sdlkm_unpacked.rglob("*.ko")):
            ex = parse_ko_exports(ko)
            for sname, (crc, modpath, kind) in ex.items():
                symvers_rows[sname] = (crc, sname, modpath, kind, "")
        missing = sorted(s for s in needed if s not in symvers_rows)

    # Verify CRCs match stock qca_cld3_peach_v2.ko
    mismatches = []
    for sname, scrc in abi_json["versions"].items():
        if sname in symvers_rows and symvers_rows[sname][0] != scrc:
            mismatches.append((sname, symvers_rows[sname][0], scrc))

    with open(out / "Module.symvers", "w") as fh:
        for sname in sorted(symvers_rows):
            crc, sym, mod, kind, ns = symvers_rows[sname]
            fh.write(f"{crc}\t{sym}\t{mod}\t{kind}\t{ns}\n")

    print(f"[6/6] Done! Total symvers={len(symvers_rows)}, missing={len(missing)}, crc_mismatches={len(mismatches)}")
    if missing:
        print("  MISSING SYMBOLS:", missing)
    if mismatches:
        print("  CRC MISMATCHES:", mismatches[:20])
    print("  stock symbol_sizes:", abi_json["symbol_sizes"])
    print("  stock vermagic:", [m for m in abi_json["modinfo"] if m.startswith("vermagic=")])
    print("  stock this_module_size:", abi_json["this_module_size"], "name_offset:", abi_json["this_module_name_offset"])


if __name__ == "__main__":
    main()
