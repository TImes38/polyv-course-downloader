#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把分片目录里的音频分片（track 2）raw AAC 帧重封装成标准 LC ADTS AAC。

为什么需要这一步：
  hls.js 写进 init 的 esds 把音频声明成 AOT=5 (SBR/HE-AAC)，但实际帧是 AAC-LC 48kHz。
  ffmpeg 按 esds 去解会启用 SBR → 整条音轨变成宽带噪声。
  绕开 esds、自己加正确的 LC ADTS 头即可。

用法:
  python3 pv_fix_audio.py [capture_dir] [out.aac] [glob]
  默认 capture_dir=./pv_cap  glob=*.bin
再:
  ffmpeg -y -i out.aac -c:a copy -movflags +faststart audio_lc.m4a
"""
import glob
import os
import sys

CAP = sys.argv[1] if len(sys.argv) > 1 else "pv_cap"
OUT = sys.argv[2] if len(sys.argv) > 2 else "audio_lc.aac"
PAT = sys.argv[3] if len(sys.argv) > 3 else "*.bin"


def box_type(b):
    return b[4:8].decode("latin1", "replace") if len(b) >= 8 else ""


def track_id(moof):
    i = moof.find(b"tfhd")
    return int.from_bytes(moof[i + 8:i + 12], "big") if i > 0 else None


def sample_sizes(moof):
    """从 trun 读每个样本的 size（flags 0x0f01: data_offset+dur+size+flags+cto）。"""
    i = moof.find(b"trun")
    p = i + 8
    sc = int.from_bytes(moof[p:p + 4], "big"); p += 4
    p += 4  # data_offset
    sizes = []
    for _ in range(sc):
        p += 4                          # duration
        sz = int.from_bytes(moof[p:p + 4], "big"); p += 4
        p += 4                          # flags
        p += 4                          # composition time offset
        sizes.append(sz)
    return sizes


def adts(n, sf=3, ch=2, aot=2):
    """sf: 采样率索引(3=48000)；ch: 声道数；aot: 2=LC。"""
    prof = aot - 1                      # ADTS profile 字段 = AOT - 1，LC → 1
    fl = n + 7
    b = bytearray(7)
    b[0] = 0xFF
    b[1] = 0xF1
    b[2] = (prof << 6) | (sf << 2) | ((ch >> 2) & 1)
    b[3] = ((ch & 3) << 6) | ((fl >> 11) & 3)
    b[4] = (fl >> 3) & 0xFF
    b[5] = ((fl & 7) << 5) | 0x1F
    b[6] = 0xFC
    return bytes(b)


def main():
    pending = None
    out = bytearray()
    nfrag = nsamp = 0

    for f in sorted(glob.glob(os.path.join(CAP, PAT))):
        x = open(f, "rb").read()
        t = box_type(x)
        if t == "moof":
            pending = x
        elif t == "mdat" and pending is not None:
            if track_id(pending) == 2:          # 2 = 音频轨
                sizes = sample_sizes(pending)
                payload = x[8:]                 # 跳过 mdat box 头
                if sum(sizes) != len(payload):
                    print(f"  ! {f} 样本大小总和不匹配，跳过", file=sys.stderr)
                else:
                    off = 0
                    for sz in sizes:
                        out += adts(sz)
                        out += payload[off:off + sz]
                        off += sz
                    nfrag += 1
                    nsamp += len(sizes)
            pending = None

    with open(OUT, "wb") as fh:
        fh.write(out)
    print(f"音频片段 {nfrag} 个 / 样本 {nsamp} 个 → {OUT} ({len(out)} 字节)")
    print("下一步: ffmpeg -y -i %s -c:a copy -movflags +faststart audio_lc.m4a" % OUT)


if __name__ == "__main__":
    main()
