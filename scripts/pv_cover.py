#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统计分片目录下所有分片的 tfdt 覆盖区间，找缺口 / 重复。

用法:
  python3 pv_cover.py [capture_dir] [expected_segments]
    capture_dir  默认 $PV_ROOT 或 ./pv_cap
    expected_segments  预期分片总数（可选；给了才算覆盖率）

结构 (实测):
  media file = moof + mdat
  moof -> mfhd, traf
  traf -> tfhd(track_id), tfdt(ver=1 => baseMediaDecodeTime 8 bytes), trun, sdtp
  init file  = ftyp + moov (含 mdhd timescale)
"""
import glob
import os
import struct
import sys
from collections import defaultdict

SEG_DIR = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PV_ROOT", "pv_cap")
EXPECT = int(sys.argv[2]) if len(sys.argv) > 2 else 0


def boxes(b, off=0, end=None):
    if end is None:
        end = len(b)
    i = off
    while i + 8 <= end:
        size = struct.unpack(">I", b[i:i + 4])[0]
        typ = b[i + 4:i + 8]
        if size < 8:
            break
        yield typ, i, size
        i += size


def parse_media(path):
    """返回 [(track_id, baseMediaDecodeTime), ...]"""
    with open(path, "rb") as f:
        head = f.read(60000)          # moof 很小, 60KB 足够
    out = []
    for t, i, s in boxes(head):
        if t != b"moof":
            continue
        for t2, i2, s2 in boxes(head, i + 8, i + s):
            if t2 != b"traf":
                continue
            tid = None
            base = None
            for t3, i3, s3 in boxes(head, i2 + 8, i2 + s2):
                if t3 == b"tfhd":
                    fl = int.from_bytes(head[i3 + 9:i3 + 12], "big")
                    p = i3 + 12
                    if fl & 0x000001:
                        p += 8
                    if fl & 0x000002:
                        p += 4
                    tid = int.from_bytes(head[p:p + 4], "big")
                elif t3 == b"tfdt":
                    ver = head[i3 + 8]
                    n = 8 if ver == 1 else 4
                    base = int.from_bytes(head[i3 + 12:i3 + 12 + n], "big")
            if tid is not None and base is not None:
                out.append((tid, base))
    return out


def parse_timescales(init_path):
    """从 moov/trak/mdia/mdhd 读 {track_id: timescale}"""
    with open(init_path, "rb") as f:
        b = f.read()
    res = {}

    def walk(off, end):
        for t, i, s in boxes(b, off, end):
            if t == b"trak":
                tkhd_tid = None
                for t2, i2, s2 in boxes(b, i + 8, i + s):
                    if t2 == b"tkhd":
                        ver = b[i2 + 8]
                        p = i2 + 8 + 4 + (8 if ver == 1 else 4)
                        p += 8
                        tkhd_tid = int.from_bytes(b[p:p + 4], "big")
                    elif t2 == b"mdia":
                        for t3, i3, s3 in boxes(b, i2 + 8, i2 + s2):
                            if t3 == b"mdhd":
                                ver = b[i3 + 8]
                                p = i3 + 8 + 4 + (8 if ver == 1 else 4)
                                p += 4 + 4
                                ts = int.from_bytes(b[p:p + 4], "big")
                                if tkhd_tid is not None:
                                    res[tkhd_tid] = ts
            else:
                walk(i + 8, i + s)
    walk(0, len(b))
    return res


def main():
    files = glob.glob(os.path.join(SEG_DIR, "*.bin"))
    inits = [p for p in files if "init" in os.path.basename(p)]
    media = [p for p in files if p not in inits]

    ts_map = {}
    for p in inits:
        try:
            ts_map.update(parse_timescales(p))
        except Exception as e:
            print("  [warn] timescale 解析失败", p, e, file=sys.stderr)
    print("timescale 映射:", ts_map or "(空, 将用默认 90000/48000)")
    if not ts_map:
        ts_map = {1: 90000, 2: 48000}

    per = defaultdict(list)
    tids = set()
    for p in media:
        for tid, base in parse_media(p):
            per[(os.path.basename(p)[0], tid)].append(base)
            tids.add(tid)

    print("\n=== 各轨 覆盖区间 ===")
    print(f"{'轨':<5}{'timescale':<11}{'分片':<7}{'起(s)':<11}{'止(s)':<11}{'时长(s)':<10}")
    for (pre, tid), vals in sorted(per.items()):
        sc = ts_map.get(tid, 90000)
        vals = sorted(set(vals))
        dur = (max(vals) - min(vals)) / sc
        print(f"{tid:<5}{sc:<11}{len(vals):<7}{min(vals)/sc:<11.1f}{max(vals)/sc:<11.1f}{dur:<10.1f}")

    # 覆盖网格
    vid_tid = min(tids) if tids else 1
    covered = set()
    for (pre, tid), vals in per.items():
        if tid != vid_tid:
            continue
        sc = ts_map.get(tid, 90000)
        for v in vals:
            covered.add(int(v / sc / 10))
    have = sorted(covered)
    if EXPECT:
        print(f"\n=== 覆盖率 (视频轨 track_id={vid_tid}) ===")
        print(f"已覆盖格数={len(have)}/{EXPECT} ({len(have)/EXPECT*100:.1f}%)")
    if have:
        print(f"已覆盖范围(格): {have[0]} .. {have[-1]}  (≈{have[0]*10}s .. {have[-1]*10+10}s)")

    if EXPECT:
        missing = [i for i in range(EXPECT) if i not in covered]
        gaps = []
        if missing:
            s = prev = missing[0]
            for m in missing[1:]:
                if m == prev + 1:
                    prev = m
                else:
                    gaps.append((s, prev)); s = prev = m
            gaps.append((s, prev))
        print(f"\n缺口段 ({len(gaps)} 段):")
        for a, b_ in gaps:
            print(f"   {a*10:>6}s ~ {b_*10+10:>6}s   ({b_-a+1} 格)")

    dups = 0
    for (pre, tid), vals in per.items():
        n = len(vals) - len(set(vals))
        if n:
            print(f"   {pre} track{tid}: {n} 个重复")
            dups += n
    print(f"\n重复总计: {dups}")


if __name__ == "__main__":
    main()
