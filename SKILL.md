---
name: polyv-course-downloader
description: "Download Polyv (保利威) PlaySafe-protected course videos for offline viewing WITHOUT breaking DRM. Use when the user wants to save or archive videos from an online course/LMS whose player is Polyv — signs include player.polyv.net, player scripts, hls.videocc.net, .pdx index/segments, playsafe / pvts tokens, or an encrypted HLS student player. Captures the player's own decrypted output with a SourceBuffer hook, then assembles MP4 (with the mandatory AAC-LC audio rebuild). Trigger phrases: 下载保利威视频, 保存课程视频, Polyv 视频下载, 离线课程视频, 下架前备份课程."
---

# Polyv PlaySafe 课程视频离线下载

把保利威（Polyv）加密的课程视频下载成可离线播放的 MP4。

## 核心思路（最重要，先读）

**不要试图破解 DRM。** 保利威 PlaySafe 分片是私有 AES 变体，密钥派生在 minified JS 里、随版本变化，硬解几乎必败（本项目实测：穷举 AES 模式/密钥组合全部失败）。

**正确做法**：在浏览器里自己拉起一个 Polyv 播放器，在 `SourceBuffer.prototype.appendBuffer` 上挂钩子，**直接截获播放器解密后的 fMP4 明文**，POST 到本地服务落盘，再重组成 MP4。播放器自己解好给我们，加密细节完全不用管。

产物形态：**分片是 fMP4（moof+mdat，双轨交替：track 1=视频、track 2=音频）**，不是 TS —— 判断解密是否成功时不要用 TS 同步头 `0x47` 当判据（那是错误的判据，会导致"以为失败其实成功"）。

## 前置条件

- 目标课程**账号已登录**的浏览器（Chrome + CDP 可连，或手动操作）
- `ffmpeg` / `ffprobe` / `python3` / `node`
- 建议独立 venv（本项目用 `python3 -m venv .venv && .venv/bin/pip install cryptography`，部分脚本需要）

## 五步流程

### 1. 拿到播放许可（token）

在 LMS 页面的浏览器控制台里，找出"继续播放/播放许可"的网络请求，通常形如：

```
GET {LMS_BASE}/api/.../media/playback-details?assetId=..&propertyId=..&uMediaId=..&courseId=..
→ { "player": "pvts", "vURL": "<playsafe token>" }
```

定位方法：DevTools Network 里过滤 `playback` / `playsafe` / `polyv`；或搜页面 JS chunk 里的 URL 常量。
**易踩坑**：API 域名常与课程域名**不同**（本项目 API 在 `.com`，课程页在 `.cn`）——以浏览器里**实际发出的请求**为准，不要猜。

token 有效期短（分钟级），每次开播前重新取。取 token 需要的鉴权值（如 `ssoId`/`tKn`）通常在 `localStorage` 的某个键里（本项目是 `ieoToken`）。

### 2. 启动本地采集中枢

```bash
PV_ROOT="$PWD/pv_cap" PV_PORT=8799 python3 scripts/pv_hub.py
```

提供：`POST /seg/<name>/<seq>`（落盘）、`POST /token`（服务端代取 playsafe，避开 CORS 且凭据不进模型上下文）、`GET /_stat`、`GET /_jobs`、`POST /done/<name>`（触发组装）。

### 3. 在 LMS 域页面注入采集队列

编辑 `scripts/pv_auto_queue.js` 顶部常量（或运行时设 `window.__PV_CONFIG`）：

```js
const CFG = window.__PV_CONFIG || {
  hub:  'http://127.0.0.1:8799',
  pid:  '<polyv pid>',
  prop: '<propertyId>',
  list: [ { n:'shard-name', a:'<assetId/vid>', u:'<uMediaId>', d:时长, o:'输出.mp4' }, ... ],
};
```

注入脚本后它会：挂钩 `appendBuffer` → 每 1.5s POST 落盘 → 建播放器（`vid` 必须带 DRM 后缀，本项目是 `_4`）→ 设 `playbackRate=4` → `ended` 后排空并 POST `/done` → 自动下一个。

**播放器必须在 LMS 域名下创建**（token 与域名绑定）。用一个固定覆盖层 `#pvbox` 承载，不要碰 `video.currentTime`。

### 4. 组装

`POST /done/<name>` 会自动跑 `scripts/pv_assemble.py`（重组视频轨 + 音频 ADTS 重建 + ffmpeg 合并 + 验收 + 成功后删分片）。

手动：`python3 scripts/pv_assemble.py <name> <out.mp4> [--keep]`

### 5. 验收（必须做）

```bash
ffmpeg -y -i out.mp4 -lavfi "showspectrumpic=s=1600x700" -frames:v 1 spec.png
```

看频谱图：**语音在 15–16 kHz 以上应显著衰减**；若能量铺满到 20+ kHz 就是坏音频（见下方坑 1）。**不要只信 `ffprobe` 的 `profile=LC`** —— 坏版本它照样报 LC。

## 五个必须知道的坑

1. **音频必须走 ADTS 重建，否则整片是宽带噪声。**
   hls.js 写进 init 的 `esds` 把音频声明成 AOT=5（SBR/HE-AAC），但实际帧是 **AAC-LC 48kHz**；ffmpeg 按声明解 → 噪声。
   判据：`trun.dur=1024` + timescale 48000 ⇒ LC 语义（HE-AAC 应为 2048）。
   做法：**绕开 esds**，把每个音频样本（raw AAC）重加 LC ADTS 头再封装（`pv_assemble.py` 的 `adts()`）。
   **绝不要直接改 init 里的 esds 字节** —— 缩短会让父 box size 失配、解析错位、一帧都解不出。

2. **绝不要 patch `video.currentTime`。** 会触发保利威防篡改（#016「跑马灯被篡改」，界面常显示成"视频禁止在小窗口播放"，但官方错误码表里没有"小窗口"这一项）。只挂 `appendBuffer` + 锁倍速是安全组合。同理 seek 到远处会被硬限制——**只能让它从头自然播**。

3. **`vid` 必须带 DRM 后缀**（本项目 `_4`）。去掉后缀播放器报 `#003 视频暂时无法播放`。旧版 `polyvPlayer` SDK 不支持 `pvts` DRM。

4. **队列脚本有竞态陷阱**：`onEnded` 必须**先置哨兵**（如 `cur='FINISHING'`）**再** `await` 排空待发数据，否则 5s 轮询会用旧 idx 重入、重置未发送队列 → 丢数据。排空超时应 **HALT 保数据**而不是丢弃。

5. **采集中枢会被后台任务超时杀掉**（本项目 2h 上限）。分片在浏览器内存待发队列里堆积，重启服务后**会自动补发**（只丢重启瞬间的少量分片且会重试）。定期检查 `GET /_stat`；长视频要在超时前主动重启服务。

## 关键判据与结构（重组依赖）

- init 段：`ftyp` + `moov`，本项目音频 init ~630B / 视频 init ~729B（按 size 大小区分：小的音频、大的视频；稳一点按 `moov/trak/mdia/hdlr` 的 `soun`/`vide`）
- media 段：`moof` 紧跟 `mdat`；`tfhd.track_ID`：**1=视频（~1MB/片）、2=音频（~158KB/片）**
- `tfdt` 是 **ver=1 的 8 字节** baseMediaDecodeTime（读 4 字节是错的根因）
- 按 `tfdt` 排序去重后拼接；timescale 通常视频 90000 / 音频 48000，每片约 10s
- 覆盖完整性用 `scripts/pv_cover.py`（按 tfdt 找缺口）

## 适配新课程时改什么

| 变量 | 说明 |
|---|---|
| LMS base / API 路径 | 从浏览器实际请求里抄（域名可能与课程页不同） |
| `pid` | Polyv 播放器 id（`propertyId` 里的 `xxx_pvts` 通常也有） |
| `propertyId` | `playback-details` 的参数 |
| 鉴权键名 | `localStorage` 里存 sso/token 的键（本项目 `ieoToken`） |
| `vid` 后缀 | DRM 后缀（本项目 `_4`），不对会报 `#003` |
| 课程清单 | 从 LMS 数据 API 导出（本项目 `use-step-data`），拿到每个视频的 `assetId` + `uMediaId` + 时长 |

更完整的方法记录（含真实参数样例、失败尝试、判定流程）见 `references/method.md`。

## 边界

- 仅用于用户**已购买/已授权**的课程，做个人离线复习。
- LMS 已"课程完成"时可能**服务端重定向**并**删掉播放入口**——此时自建播放器是唯一可行路径（本项目即如此）。
- 占位 asset id（如 `REPLACE_WITH_ACTUAL_POLYV_ASSET_ID`）无真实视频，抓不到。
