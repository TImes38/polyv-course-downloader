#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Polyv 采集中枢：分片落盘 + playsafe token 代理 + 触发组装。

环境变量:
  PV_ROOT      分片根目录          (默认 ./pv_cap)
  PV_PORT      监听端口            (默认 8799)
  PV_API       默认 playback-details 接口 (可被 POST /token 的 api 字段覆盖)
  PV_ASSEMBLE  组装脚本路径        (默认与本脚本同目录的 pv_assemble.py)
  PV_PYTHON    运行组装脚本的解释器 (默认当前解释器)

接口:
  POST /seg/<name>/<seq>   body=原始字节 -> <PV_ROOT>/<name>/<seq>.bin
  GET  /_stat              -> 各视频的分片数/字节
  GET  /_jobs              -> 组装任务状态
  GET  /_reset/<name>      -> 清空某视频的分片目录
  POST /token              body=JSON{ssoId,tKn,assetId,propertyId,uMediaId[,api,courseId,vId,lng]}
                             服务端代取 playsafe token（避开浏览器 CORS，凭据不进模型上下文）
  POST /done/<name>        body=输出 mp4 路径(可选) -> 触发组装
"""
import json
import os
import re
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.environ.get("PV_ROOT", os.path.join(os.getcwd(), "pv_cap")))
PORT = int(os.environ.get("PV_PORT", "8799"))
API = os.environ.get("PV_API", "")
ASSEMBLE = os.path.abspath(os.environ.get("PV_ASSEMBLE", os.path.join(HERE, "pv_assemble.py")))
PYTHON = os.environ.get("PV_PYTHON", sys.executable)
os.makedirs(ROOT, exist_ok=True)

_lock = threading.Lock()
_stat = {}  # name -> {"count": int, "bytes": int}
_jobs = {}  # name -> {"state":..., "out":..., "log":...}
NAMES = set()


def assemble_async(name, out):
    """后台组装：分片 -> mp4（组装脚本自己会在成功后删分片）。"""
    with _lock:
        if _jobs.get(name, {}).get("state") == "running":
            return
        _jobs[name] = {"state": "running", "out": out, "log": ""}

    def run():
        try:
            env = dict(os.environ, PV_ROOT=ROOT)
            p = subprocess.run(
                [PYTHON, ASSEMBLE, name, out],
                capture_output=True, text=True, timeout=7200, env=env,
            )
            log = (p.stdout or "") + (p.stderr or "")
            with _lock:
                _jobs[name] = {"state": "ok" if p.returncode == 0 else "fail",
                               "out": out, "log": log[-1500:]}
        except Exception as e:
            with _lock:
                _jobs[name] = {"state": "error", "out": out, "log": str(e)[:500]}

    threading.Thread(target=run, daemon=True).start()


def api_token(payload):
    api = payload.get("api") or API
    if not api:
        raise ValueError("缺少 API 地址：设置环境变量 PV_API 或在 /token payload 里给 api")
    params = {
        "assetId": payload["assetId"],
        "propertyId": payload["propertyId"],
        "uMediaId": payload["uMediaId"],
        "ssoId": payload["ssoId"],
        "tKn": payload["tKn"],
    }
    for k in ("courseId", "vId", "lng"):
        if payload.get(k):
            params[k] = payload[k]
    url = api + ("&" if "?" in api else "?") + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Methods", "POST,GET,OPTIONS")

    def _send(self, code, body=b"", ctype="text/plain"):
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_OPTIONS(self):
        self._send(204)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        if p == "/_stat":
            return self._send(200, json.dumps(_stat).encode(), "application/json")
        if p == "/_jobs":
            return self._send(200, json.dumps(_jobs).encode(), "application/json")
        if p.startswith("/_reset/"):
            name = re.sub(r"[^0-9A-Za-z_.-]", "_", p[len("/_reset/"):]) or "x"
            d = os.path.join(ROOT, name)
            n = 0
            if os.path.isdir(d):
                for f in os.listdir(d):
                    os.remove(os.path.join(d, f))
                    n += 1
            with _lock:
                _stat.pop(name, None)
            return self._send(200, f"cleared {n}".encode())
        return self._send(404)

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n) if n else b""

        if p == "/token":
            try:
                payload = json.loads(data.decode("utf-8"))
                res = api_token(payload)
                return self._send(200, json.dumps(res).encode(), "application/json")
            except Exception as e:
                return self._send(502, json.dumps({"error": str(e)}).encode(),
                                  "application/json")

        m = re.match(r"^/done/([^/]+)$", p)
        if m:
            name = re.sub(r"[^0-9A-Za-z_.-]", "_", m.group(1)) or "x"
            out = data.decode("utf-8").strip() or os.path.join(os.getcwd(), name + ".mp4")
            assemble_async(name, out)
            return self._send(200, json.dumps({"queued": name, "out": out}).encode(),
                              "application/json")

        m = re.match(r"^/seg/([^/]+)/(.+)$", p)
        if m:
            name = re.sub(r"[^0-9A-Za-z_.-]", "_", m.group(1)) or "x"
            seq = re.sub(r"[^0-9A-Za-z_.-]", "_", m.group(2)) or "blob"
            d = os.path.join(ROOT, name)
            os.makedirs(d, exist_ok=True)
            with _lock:
                with open(os.path.join(d, seq + ".bin"), "wb") as f:
                    f.write(data)
                s = _stat.setdefault(name, {"count": 0, "bytes": 0})
                s["count"] += 1
                s["bytes"] += len(data)
                NAMES.add(name)
            return self._send(200, f"ok {len(data)}".encode())

        return self._send(404)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    print(f"listening 127.0.0.1:{PORT} -> {ROOT}", flush=True)
    if not API:
        print("提示: 未设置 PV_API，需在 /token payload 里带 api 字段", flush=True)
    srv.serve_forever()
