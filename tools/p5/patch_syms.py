#!/usr/bin/env python3
"""把 cgmedia.so 里 6 个 GStreamer 1.20+ 符号改指到本机 1.14.4 已有的等价函数。

做法：整份旧 .dynstr 原样保留在文件尾追加的新表开头（保证所有旧偏移仍然有效），
把 DT_STRTAB/DT_STRSZ 指过去，再改 6 条 dynsym 的 st_name。代码段一字节不动。
"""
import struct, sys, shutil

MAP = {
    # 三个 refcount 内联函数：1.20+ 变成真实导出符号，1.14 里还是 static inline
    "gst_caps_unref": "gst_mini_object_unref",
    "gst_buffer_unref": "gst_mini_object_unref",
    "gst_message_unref": "gst_mini_object_unref",
    # appsrc 的三条 1.20+ 限额/水位 API：本机没有，且只在 appsrc 模式下用到
    "gst_app_src_set_leaky_type": "gst_app_src_get_emit_signals",   # 无害 getter 当 no-op
    "gst_app_src_set_max_buffers": "gst_app_src_get_emit_signals",
    "gst_app_src_get_current_level_buffers": "gst_app_src_get_current_level_bytes",
}


def main(path):
    d = bytearray(open(path, "rb").read())
    assert d[:4] == b"\x7fELF" and d[4] == 2 and d[5] == 1, "不是 ELF64 LE"

    e_phoff, = struct.unpack_from("<Q", d, 0x20)
    e_shoff, = struct.unpack_from("<Q", d, 0x28)
    e_phentsize, e_phnum = struct.unpack_from("<HH", d, 0x36)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", d, 0x3A)

    ph = []
    for i in range(e_phnum):
        o = e_phoff + i * e_phentsize
        p_type, p_flags, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_align = struct.unpack_from("<IIQQQQQQ", d, o)
        ph.append(dict(idx=i, type=p_type, flags=p_flags, off=p_offset, vaddr=p_vaddr,
                       filesz=p_filesz, memsz=p_memsz, align=p_align, phdr_off=o))

    sh = []
    for i in range(e_shnum):
        o = e_shoff + i * e_shentsize
        name, typ, flags, addr, off, size, link, info, align, entsize = struct.unpack_from("<IIQQQQIIQQ", d, o)
        sh.append(dict(i=i, name=name, type=typ, addr=addr, off=off, size=size,
                       link=link, info=info, entsize=entsize, shdr_off=o))
    st = sh[e_shstrndx]
    shstr = bytes(d[st["off"]:st["off"] + st["size"]])

    def sname(v):
        e = shstr.index(b"\0", v)
        return shstr[v:e].decode()

    idx = {}
    for s in sh:
        idx[sname(s["name"])] = s

    dynstr = idx[".dynstr"]
    dyn = idx[".dynamic"]
    dynsym = idx[".dynsym"]

    # 找到 DT_STRTAB / DT_STRSZ 在文件里的位置
    strtab_off_file, strsz_off_file = None, None
    for o in range(dyn["off"], dyn["off"] + dyn["size"], 16):
        tag, val = struct.unpack_from("<qQ", d, o)
        if tag == 0:
            break
        if tag == 5:
            strtab_off_file = o + 8
        elif tag == 10:
            strsz_off_file = o + 8
    assert strtab_off_file and strsz_off_file, "找不到 DT_STRTAB/DT_STRSZ"

    old_strtab = struct.unpack_from("<Q", d, strtab_off_file)[0]
    old_strsz = struct.unpack_from("<Q", d, strsz_off_file)[0]
    assert old_strtab == dynstr["addr"], f"DT_STRTAB({old_strtab:x}) != .dynstr.addr({dynstr['addr']:x})"

    old = bytes(d[dynstr["off"]:dynstr["off"] + old_strsz])
    assert old.endswith(b"\0")

    # 需要的新名字（去重）
    newnames = sorted({v for v in MAP.values() if v.encode() not in old})
    add = b"".join(n.encode() + b"\0" for n in newnames)
    newtab = old + add

    # 找覆盖文件末尾的 PT_LOAD 来扩展
    seg = max([p for p in ph if p["type"] == 1], key=lambda p: p["off"] + p["filesz"])
    file_end = len(d)
    # 关键：新表必须落在最后一个 PT_LOAD 的 memsz 之外，否则会顶掉 .bss 的零页
    #（文件尾还夹着 section header 表，本来就不在任何段里）。
    floor = max(file_end, seg["off"] + seg["memsz"])
    new_off = (floor + 0xFFF) & ~0xFFF
    d.extend(b"\0" * (new_off - file_end))
    # ⚠ 关键：段里 [filesz 末尾, memsz 末尾) 是 .bss，加载器按「文件不足部分补零」处理。
    # 我们把 filesz 撑大以后，这段必须真的是 0，否则全局变量（g_mu 之类）一上来就是垃圾，
    # JS 线程一 pthread_mutex_lock 就卡死 → 框架 ANR 自杀。section header 表正好躺在
    # 这段里，运行时用不到，直接抹零。
    data_end = seg["off"] + seg["filesz"]
    d[data_end:new_off] = b"\0" * (new_off - data_end)
    d.extend(newtab)
    new_vaddr = seg["vaddr"] + (new_off - seg["off"])

    # 扩展最后一个 PT_LOAD（p_offset 不变，congruence 不变）
    p = seg
    struct.pack_into("<Q", d, p["phdr_off"] + 32, new_off + len(newtab) - p["off"])  # p_filesz
    struct.pack_into("<Q", d, p["phdr_off"] + 40, max(p["memsz"], new_off + len(newtab) - p["off"]))  # p_memsz

    struct.pack_into("<Q", d, strtab_off_file, new_vaddr)
    struct.pack_into("<Q", d, strsz_off_file, len(newtab))

    # 改 dynsym
    offs = {}
    cursor = 0
    while cursor < len(newtab):
        e = newtab.index(b"\0", cursor)
        offs[newtab[cursor:e].decode()] = cursor
        cursor = e + 1
    # 旧符号名也都在新表里，但偏移是老的；新名字偏移 = 旧长度 + 相对位置
    changed = 0
    for i in range(1, dynsym["size"] // 24):
        o = dynsym["off"] + i * 24
        nm, info, other, shndx, val, size = struct.unpack_from("<IBBHQQ", d, o)
        if not nm or shndx != 0:
            continue
        e = old.index(b"\0", nm)
        name = old[nm:e].decode()
        if name in MAP:
            struct.pack_into("<I", d, o, offs[MAP[name]])
            changed += 1
            print(f"  {name} -> {MAP[name]}")
    assert changed == len(MAP), f"只改到 {changed} 个符号"

    # section header 表已经被抹零（见上），不再同步它是正确做法：
    # 往那段写任何东西都会污染 .bss。

    shutil.copy2(path, path + ".orig")
    open(path, "wb").write(d)
    print(f"OK {path}: {len(d)} bytes, new dynstr @0x{new_off:x} vaddr=0x{new_vaddr:x} size={len(newtab)}")


if __name__ == "__main__":
    main(sys.argv[1])
