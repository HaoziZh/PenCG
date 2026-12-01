#!/usr/bin/env python3
"""把 cgmedia.so 里写死的 X6 Pro 管线参数改成这台笔（RK3566）能用的。

只做等长字节替换，代码段不动：
  1) plane-id=76 -> 96       （kmssink 自动选中的就是 96：connector 173 / crtc 65 / plane 96）
  2) force-aspect-ratio=false -> 等长空格（1.14 的 kmssink 没这个属性，gst_parse_launch 会直接报错）
  3) mppvideodec 上的 rotation/ignore-error/max-errors/discard-corrupted-frames
     -> 换成 ! videoflip method=3   （1.10 版 rockchip 插件没有任何属性；旋转用 videoflip 顶）
"""
import sys

SRC = sys.argv[1] if len(sys.argv) > 1 else "media_patch.so"
d = open(SRC, "rb").read()
orig = len(d)
d = bytearray(d)

def sub(old, new, expect=None):
    global d
    n = d.count(old)
    assert n, f"没找到 {old!r}"
    assert len(old) == len(new), f"长度不一致 {old!r}({len(old)}) vs {new!r}({len(new)})"
    if expect is not None:
        assert n == expect, f"{old!r} 出现 {n} 次，预期 {expect}"
    d = bytearray(bytes(d).replace(old, new))
    print(f"  {old[:44]!r} x{n} -> {new[:44]!r}")

sub(b"plane-id=76", b"plane-id=96", 3)
sub(b"force-aspect-ratio=false", b" " * len(b"force-aspect-ratio=false"), 3)

old_rot = b" rotation=270 ignore-error=true max-errors=-1 discard-corrupted-frames=false"
new_rot = b" ! videoflip method=3"
new_rot = new_rot + b" " * (len(old_rot) - len(new_rot))
sub(old_rot, new_rot, 2)

assert len(d) == orig
open(SRC, "wb").write(bytes(d))
print(f"OK {SRC} 长度不变 {len(d)}")
