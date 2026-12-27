# Polyv Course Downloader

将**你已购买/已授权**的保利威（Polyv）PlaySafe 保护课程视频，离线备份为可播放的 MP4。

本项目以 Agent Skill 的形式组织：包含完整的操作手册（`SKILL.md`）、技术方法记录（`references/method.md`）以及一组可直接复用的脚本（`scripts/`）。

## 工作原理（简述）

PlaySafe 保护的分片由播放器在浏览器内解密后交给 `SourceBuffer`。本项目**不破解 DRM**，而是：

1. 在 LMS 页面自己拉起 Polyv 播放器（使用课程账号的合法播放许可 token）；
2. 在 `SourceBuffer.prototype.appendBuffer` 上挂钩子，截获播放器**已解密**的 fMP4 明文；
3. POST 到本地采集服务落盘；
4. 按 `tfdt` 重组视频轨，音频走 ADTS（AAC-LC）重建，再用 `ffmpeg` 合成 MP4；
5. 用频谱图验收音频（15–16 kHz 以上应显著衰减）。

## 目录结构

```
SKILL.md                  完整流程（五步）与关键坑位
references/method.md      技术细节、判定方法、排障记录
scripts/pv_hub.py         本地采集中枢：分片落盘、token 代理、触发组装
scripts/pv_auto_queue.js  浏览器侧自动队列：appendBuffer 钩子 + 批量播放
scripts/pv_assemble.py    重组 fMP4 + 音频 ADTS 重建 + ffmpeg 合并 + 验收
scripts/pv_cover.py       按 tfdt 检查分片缺口
scripts/pv_fix_audio.py   音频修复辅助脚本
```

## 前置条件

- 已登录目标课程账号的浏览器（Chrome + CDP，或手动操作控制台）
- `ffmpeg` / `ffprobe`
- `python3`
- 部分脚本需要 `cryptography`（建议使用虚拟环境）：

```bash
python3 -m venv .venv && .venv/bin/pip install cryptography
```

## 快速开始

详细步骤（含参数位置、常见错误码与排障）见 [`SKILL.md`](SKILL.md)，这里只列主干：

1. **获取播放许可 token**：在 LMS 页面 Network 中定位 `playback-details` 接口，找到 `vURL`。
2. **启动本地采集中枢**：

   ```bash
   PV_ROOT="$PWD/pv_cap" PV_API="<playback-details 接口>" python3 scripts/pv_hub.py
   ```

3. **注入采集队列**：在 LMS 域页面先设置 `window.__PV_CONFIG`（`pid`、`prop`、`list` 等），再粘贴 `scripts/pv_auto_queue.js`。
4. **自动组装**：播放结束后 `POST /done/<name>` 会自动重组 MP4；也可手动运行：

   ```bash
   python3 scripts/pv_assemble.py <name> <out.mp4> [--keep]
   ```

5. **验收**：用频谱图确认音频正常。

## 适配新课程

`SKILL.md` 末尾列出了需要按课程/平台修改的变量（LMS API 路径、`pid`、`propertyId`、鉴权键名、`vid` 后缀、课程清单等）。所有仓库内配置均为占位符，不包含任何真实账号或凭据。

## 合规与免责声明

- 本项目**仅用于用户本人已购买或已获授权课程的个人离线复习/备份**。
- 请勿分发下载得到的课程视频或用于任何商业用途。
- 使用本项目需遵守你所在平台的服务条款及当地法律法规；使用者自行承担全部责任。
- 本项目不提供、不协助破解 DRM，也不包含任何平台账号凭据或课程内容。

## License

[MIT](LICENSE)
