#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 <PV_ROOT>/<name>/ 的分片组装成 mp4（视频重组 + 音频 ADTS 修复 + 合并）。

用法:
  python3 pv_assemble.py <name> <out.mp4> [--keep]

环境变量:
  PV_ROOT   分片根目录 (默认 ./pv_cap)
  PV_WORK   中间产物目录 (默认 ./pv_work)

要点：
  - 音频**不能**直接用重组出的 audio.mp4（其 esds 声明 AOT=5，实际是 LC → 噪声）
  - 必须把 raw AAC 帧重加 LC ADTS 头，交给 ffmpeg 生成正确的 esds
  - 完成后默认删除中间产物与分片（磁盘紧张）；--keep 保留分片
"""
import glob
import os
import shutil
import subprocess
import sys

CAP_ROOT = os.path.abspath(os.environ.get("PV_ROOT", os.path.join(os.getcwd(), "pv_cap")))
WORK_ROOT = os.path.abspath(os.environ.get("PV_WORK", os.path.join(os.getcwd(), "pv_work")))


def box_type(b):
    return b[4:8].decode("latin1", "replace") if len(b) >= 8 else ""


def track_id(moof):
    i = moof.find(b"tfhd")
    return int.from_bytes(moof[i + 8:i + 12], "big") if i > 0 else None


def base_of(moof):
    i = moof.find(b"tfdt")
    if i < 0:
        return None
    ver = moof[i + 4]
    return int.from_bytes(moof[i + 8:i + 16] if ver == 1 else moof[i + 8:i + 12], "big")


def sample_sizes(moof):
    """从 trun 读每个样本的 size（flags 0x0f01: data_offset+dur+size+flags+cto）。"""
    i = moof.find(b"trun")
    p = i + 8
    sc = int.from_bytes(moof[p:p + 4], "big"); p += 4
    p += 4  # data_offset
    out = []
    for _ in range(sc):
        p += 4
        out.append(int.from_bytes(moof[p:p + 4], "big")); p += 4
        p += 4
        p += 4
    return out


def adts(n, sf=3, ch=2, aot=2):
    """sf: 采样率索引(3=48000)；ch: 声道数；aot: 2=LC。"""
    prof = aot - 1
    fl = n + 7
    b = bytearray(7)
    b[0] = 0xFF; b[1] = 0xF1
    b[2] = (prof << 6) | (sf << 2) | ((ch >> 2) & 1)
    b[3] = ((ch & 3) << 6) | ((fl >> 11) & 3)
    b[4] = (fl >> 3) & 0xFF
    b[5] = ((fl & 7) << 5) | 0x1F
    b[6] = 0xFC
    return bytes(b)


def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        print(" ".join(cmd), file=sys.stderr)
        print(r.stderr[-2500:], file=sys.stderr)
        raise SystemExit(f"命令失败: {cmd[0]}")
    return r


def main():
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    name, out = sys.argv[1], sys.argv[2]
    keep = "--keep" in sys.argv

    cap = os.path.join(CAP_ROOT, name)
    files = sorted(glob.glob(os.path.join(cap, "*.bin")))
    if not files:
        raise SystemExit(f"没有分片: {cap}")

    work = os.path.join(WORK_ROOT, name)
    os.makedirs(work, exist_ok=True)

    # ---- 1. 扫描分片（按 moof->mdat 配对，取 tfhd.track_ID 分轨）----
    inits, frags, pending = {}, {1: [], 2: []}, None
    for f in files:
        b = open(f, "rb").read()
        t = box_type(b)
        if t == "ftyp":
            inits[len(b)] = b
        elif t == "moof":
            pending = b
        elif t == "mdat" and pending is not None:
            tid = track_id(pending)
            if tid in frags:
                frags[tid].append((base_of(pending), pending, b))
            pending = None

    if len(inits) < 2:
        raise SystemExit(f"init 段不足: {sorted(inits)}，分片可能不完整")
    if not frags[1] or not frags[2]:
        raise SystemExit(f"轨缺失: video={len(frags[1])} audio={len(frags[2])}")

    audio_init = inits[min(inits)]
    video_init = inits[max(inits)]

    # ---- 2. 视频轨：去重按 tfdt 拼接 ----
    vid = sorted({r[0]: r for r in frags[1]}.values(), key=lambda r: r[0])
    vpath = os.path.join(work, "video.mp4")
    with open(vpath, "wb") as fh:
        fh.write(video_init)
        for _, mo, md in vid:
            fh.write(mo); fh.write(md)

    # ---- 3. 音频轨：raw AAC -> LC ADTS（关键！否则整片噪声）----
    aud = sorted({r[0]: r for r in frags[2]}.values(), key=lambda r: r[0])
    apath = os.path.join(work, "audio_lc.aac")
    n_samp = 0
    with open(apath, "wb") as fh:
        for base, mo, md in aud:
            sizes = sample_sizes(mo)
            pay = md[8:]
            if sum(sizes) != len(pay):
                raise SystemExit(f"音频样本大小不匹配 @ tfdt={base}")
            off = 0
            for sz in sizes:
                fh.write(adts(sz)); fh.write(pay[off:off + sz]); off += sz
            n_samp += len(sizes)

    m4a = os.path.join(work, "audio_lc.m4a")
    run(["ffmpeg", "-y", "-v", "warning", "-i", apath, "-c:a", "copy",
         "-movflags", "+faststart", m4a])

    # ---- 4. 合并 ----
    run(["ffmpeg", "-y", "-v", "warning", "-i", vpath, "-i", m4a,
         "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
         "-movflags", "+faststart", out])

    # ---- 5. 汇报 ----
    p = run(["ffprobe", "-v", "error", "-show_entries",
             "stream=index,codec_type,codec_name,profile,width,height,sample_rate,channels",
             "-show_entries", "format=duration,size",
             "-of", "default=noprint_wrappers=1", out])
    print(f"[{name}] 视频片段 {len(vid)} / 音频片段 {len(aud)} / 音频样本 {n_samp}")
    print(p.stdout.strip())
    print("验收: ffmpeg -y -i out.mp4 -lavfi showspectrumpic=s=1600x700 -frames:v 1 spec.png")

    # ---- 6. 清理 ----
    shutil.rmtree(work, ignore_errors=True)
    if not keep:
        shutil.rmtree(cap, ignore_errors=True)
        print(f"[{name}] 已清理分片目录 {cap}")


if __name__ == "__main__":
    main()
