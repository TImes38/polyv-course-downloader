# Polyv PlaySafe 课程视频离线下载 — 方法记录

## 结论先行

保利威 PlaySafe（`player:"pvts"`）的 AES 变体**没有也不需要攻破**。
正确做法是在浏览器里**自己拉起播放器**，在 `SourceBuffer.appendBuffer` 上挂钩子，
直接截获播放器**解密后的 fMP4 明文**，再重组成 MP4。

一次真实案例：某在线课程 LMS（已完成状态）**20 个视频 / 12.81 小时**全部下载成功，
按 4 倍速采集，约 3~4 小时机器时间。

---

## 1. 技术画像

| 项 | 形态 |
|---|---|
| 播放器 | `player.polyv.net` 的 `polyvPlayer`，DRM 类型 `pvts`（PlaySafe） |
| 索引 | `hls.videocc.net/.../xxx.pdx` → 加密 JSON `{"version":"0","body":"<hex>"}` |
| 密钥 | `hls.videocc.net/playsafe/.../xxx_N.key` |
| 分片 | `wsty-dts.videocc.net/.../xxx_N_M.ts`（顺序编号，N=码率档） |
| 渲染 | `<video>` 用 `blob:` → MSE，分片由 JS 解密后喂给 `SourceBuffer` |
| 加密 | **私有 AES 变体**，纯 JS（无 wasm），密钥派生随版本变化 |

### 已知的 PlaySafe 逆向细节（供理解，不必用来解密）

- `.pdx` 索引的 key/iv 由 `md5(vid)` 派生：前 16 字符 = AES key、后 16 = IV；解出后是 base64 的 JSON。
- 其中 `seed_const`（= `2 * hls.config.minSeekHole`）、时长、码率档位可见。
- 服务端返回的 key 会经过一层**字节两两交换**（`swapPairs`）等变换；播放器内部有自实现的 AES 表（标准 S-box）。
- **这些细节随版本变化，硬解不可靠** —— 本项目穷举了 CBC/CFB/OFB/CTR/ECB × 多种 key/IV 组合，**全部失败**，且失败判据还一度用错。

> 经验：不要试图复刻它的解密。**直接拿播放器的输出**。

---

## 2. 一个致命的判据错误（务必避免）

保利威的分片经 hls.js **transmux** 后交给 `SourceBuffer`，格式是 **fMP4（`moof`+`mdat`）**，不是 MPEG-TS。

如果拿 **TS 同步头 `0x47`** 当"解密成功"的判据，会**永远判失败**——于是误以为密钥不对，继续穷举 AES，白费大量时间。
（本项目正是踩了这个坑：`appendBuffer` 钩子早已拿到明文，却因为用 `0x47` 判而以为没成功。）

**正确判据**：一个 append 的块开头应是 `....moof`（或 `....ftyp`，即 init segment）。

---

## 3. 正确路径（五步）

### 3.1 找播放许可 API

在 LMS 页面 DevTools → Network 里找形如 `playback-details` 的请求，返回：

```json
{ "player": "pvts", "vURL": "<playsafe token>" }
```

- **域名可能与课程页不同**（本案例 API 在 `.com`、课程页在 `.cn`），以浏览器实际请求为准。
- 需要的鉴权值在 `localStorage` 某键里（本案例 `ieoToken` = `{token, timeStamp, ssoId}`）。
- token 短时效（分钟级），**每次开播前重新取**；可以让本地的 `/token` 端点代取（避开 CORS）。

### 3.2 采集中枢（`pv_hub.py`）

```bash
PV_ROOT="$PWD/pv_cap" PV_API="<playback-details 接口>" python3 scripts/pv_hub.py
```

### 3.3 浏览器采集队列（`pv_auto_queue.js`）

先设 `window.__PV_CONFIG`，再注入。它挂钩 `appendBuffer`、落盘、建播放器、锁倍速、播完自动组装。

**播放器必须在 LMS 域名下创建**（token 与域名绑定）；`vid` 必须带 DRM 后缀（本案例 `_4`，不带报 `#003`）。

### 3.4 组装（`pv_assemble.py`）

视频轨去重拼接 + 音频 ADTS 重建 + ffmpeg 合并 + 验收，成功后删分片。

### 3.5 验收

频谱图是**唯一可靠**的音频判据（见下节）。

---

## 4. 音频问题：为什么"画面好、声音是噪声"

**症状**：画面正常，声音是"噪点 / 听不清"的宽带噪声。

**根因**：hls.js 写进 init 的 `esds` 把音频声明成 **AOT=5（SBR / HE-AAC）**，但实际帧是 **AAC-LC 48 kHz**：

```
... 05 04 29 91 88 00 06 01 02
       ^^^^^^^^^^^ ASC = AOT 5  ← 错，实际是 LC
```

ffmpeg 按声明启用 SBR 解码器去解 LC 帧 ⇒ 产出覆盖 0–23 kHz 的宽带噪声。

**怎么确认是 LC 而非 HE-AAC**：

- `trun.dur = 1024` + timescale 48000 ⇒ 1024 样本/帧（HE-AAC 应为 2048）
- 强制按 LC 解码后测基频 **F0 ≈ 148 Hz**（成年男声正常值；若被 2 倍速会变 ~296 Hz）

**正确做法**：绕开 esds，把每个音频样本（raw AAC 帧）**重加正确的 LC ADTS 头**再封装
（`pv_fix_audio.py` / `pv_assemble.py` 的 `adts()`）。

**绝不要直接改 init 里的 esds 字节**：esds 缩短会让父 box（`stsd`/`mp4a`/`stbl`）的 size 失配 → box 解析错位 → 一帧都解不出来。

**验收命令**：

```bash
ffmpeg -i out.mp4 -lavfi "showspectrumpic=s=1600x700" -frames:v 1 spec.png
```

判读：语音在 **15–16 kHz 以上应显著衰减**；若能量铺满到 20+ kHz 就是坏的。
**`ffprobe` 的 `profile=LC` 不可靠** —— 坏版本它也报 LC，必须看图。

---

## 5. 分片结构（重组依赖）

- init 段 = `ftyp` + `moov`（本案例音频 init 630B / 视频 init 729B，可按 size 或 `hdlr` 的 `soun`/`vide` 区分）
- media 段 = `moof` 紧跟 `mdat`
- `tfhd.track_ID`：**1 = 视频**（~1 MB/片）、**2 = 音频**（~158 KB/片）
- `tfdt` 是 **ver=1 的 8 字节** baseMediaDecodeTime（读 4 字节是错位根因）
- 按 `tfdt` 排序去重后拼接；timescale 通常 视频 90000 / 音频 48000，每片约 10s
- `trun` flags `0x0f01`：data_offset + 每样本 duration/size/flags/cto

重组出来是两轨独立 fMP4，再 `ffmpeg -map 0:v:0 -map 1:a:0 -c copy` 合并。

---

## 6. 批量采集的坑

1. **队列竞态**：`onEnded` 必须**先置哨兵再 await**（详见 `pv_auto_queue.js` v4 注释），否则会重入丢数据。
2. **采集中枢被后台超时杀掉**：分片会在浏览器内存待发队列堆积；重启服务后**自动补发**（只丢重启瞬间少量分片且会重试）。长视频在超时前主动重启服务。
3. **倍速别太高**：8x 会让 hls.js 为追进度**丢弃分片**（实测 26 个分片横跨 2130s）；用 4~5x。太高还会触发"网络环境较差"暂停。
4. **不要 patch `currentTime`**：触发防篡改 #016。seek 到远处也会被硬限制 —— 只能从头自然播。
5. **LMS 的 duration 字段有 ±2% 误差**：不要凭它判断丢片。
   判定丢片看**成品时间戳连续性**：
   ```bash
   ffprobe -v error -select_streams v -show_entries packet=pts_time -of csv=p=0 out.mp4
   ```
   若 0 处 >0.5s 的跳跃、且分片数 = 时长/10 × 2 轨 × 2 box，则采集完整，是 LMS 标注不准。

---

## 7. 当 LMS 已"课程完成"

本案例课程完成后，LMS：

1. **服务端重定向** video 页 → 完成页（客户端 `history` 拦截无效）
2. 从课程页**删掉所有播放入口**（模块行在 a11y 树里全是 StaticText）

→ 原有的"进入课程"入口已不存在，**自建播放器是唯一可行路径**。它同时绕开重定向、进度恢复、seek 限制，可从 00:00 播起。

进度恢复的存法（本案例，可参考）：`localStorage` 的 `vdo-player-time`（`{vid: 秒}`）与 `polyvPlayerStorage`（`startTime-<vid>` 键），开播前清掉。

---

## 8. 合规边界

仅用于用户**已购买/已授权**课程的**个人离线复习**。不要把产物再分发。

---

## 复用的最小检查清单

- [ ] 浏览器能停在 LMS 域页面、账号已登录
- [ ] 找到 `playback-details`（或等价）接口 + `localStorage` 鉴权键
- [ ] `vid` 的 DRM 后缀正确（否则 `#003`）
- [ ] `pv_hub.py` 起来了（`GET /_stat` 有响应）
- [ ] 注入队列后 `appendBuffer` 有数据（块头是 `moof`/`ftyp`）
- [ ] 组装后跑频谱图，确认 15 kHz 以上衰减
- [ ] 抽帧确认画面内容正确、时长与课程一致（±2% 内）
