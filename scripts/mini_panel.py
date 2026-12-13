#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最小网页面板：手机点一下，叫醒那台睡着的电脑。

单文件、只用标准库，插在常开的盒子（树莓派 / 路由器 / NAS / 旧笔记本）上就能跑。
它干三件事：

  1. 给电脑端的 pc_agent.py 一个可以轮询的接口（/pc/poll、/pc/report）
  2. 把「唤醒」这个动作转给 ESP32 唤醒棒（/wake）
  3. 提供一个能在手机浏览器里点的页面（/）

配置：同目录放一个 panel.env，或者用环境变量
  ESP_HOST=192.168.1.60       唤醒棒的 IP
  ESP_TOKEN=change-me         唤醒棒的口令，要和固件里一致
  PC_MAC=AA-BB-CC-DD-EE-FF    可选。有的话唤醒时顺手补 3 个魔术包（没坏处）
  PORT=8765                   监听端口

跑起来：python3 mini_panel.py
"""
import json
import os
import socket
import sys
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))


def _env(name, default=""):
    v = os.environ.get(name)
    if v:
        return v.strip()
    p = os.path.join(HERE, "panel.env")
    if os.path.isfile(p):
        for line in open(p, encoding="utf-8"):
            line = line.strip()
            if line.startswith("#") or "=" not in line:
                continue
            k, val = line.split("=", 1)
            if k.strip() == name:
                return val.strip().strip('"').strip("'")
    return default


ESP_HOST = _env("ESP_HOST", "")
ESP_TOKEN = _env("ESP_TOKEN", "")
PC_MAC = _env("PC_MAC", "")
PORT = int(_env("PORT", "8765") or 8765)

STATE = {"last_seen": 0, "host": "", "ip": "", "cmd": None, "report": None}


def esp(path, timeout=6):
    if not ESP_HOST:
        raise RuntimeError("没配 ESP_HOST")
    sep = "&" if "?" in path else "?"
    url = "http://%s%s%stoken=%s" % (ESP_HOST, path, sep, urllib.parse.quote(ESP_TOKEN))
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace").strip()


def magic_packet(mac, times=3):
    """补几发魔术包。Wi-Fi 网卡基本收不到，插网线的机器可能有用，当作兜底。"""
    mac = (mac or "").replace("-", "").replace(":", "")
    if len(mac) != 12:
        return 0
    payload = b"\xff" * 6 + bytes.fromhex(mac) * 16
    sent = 0
    for _ in range(times):
        for port in (9, 7):
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.sendto(payload, ("255.255.255.255", port))
                s.close()
                sent += 1
            except Exception:
                pass
    return sent


PAGE = """<!doctype html><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>叫醒电脑</title>
<style>
 body{font:16px system-ui;background:#111;color:#eee;margin:0;padding:24px;max-width:520px}
 h1{font-size:18px;font-weight:600;margin:0 0 16px}
 .st{color:#8a8;font-size:13px;margin-bottom:18px;white-space:pre-wrap}
 button{width:100%;padding:15px;margin:9px 0;font-size:16px;border:0;border-radius:11px;
        background:#2a2a2a;color:#eee}
 button.main{background:#2f6fed;color:#fff;font-weight:600}
 .tip{color:#777;font-size:12px;line-height:1.7;margin-top:18px}
</style>
<h1>叫醒电脑</h1>
<div class="st" id="st">读取中…</div>
<button class="main" onclick="go('wake')">立即唤醒</button>
<button onclick="go('sleep')">休眠（不亮屏）</button>
<button onclick="go('monitoroff')">关屏（电脑继续跑）</button>
<button onclick="go('lock')">锁屏</button>
<script>
async function go(a){
  const s=document.getElementById('st'); s.textContent='执行中…';
  try{ const r=await fetch('/pc/'+a); s.textContent=await r.text(); }catch(e){ s.textContent='失败: '+e; }
  setTimeout(refresh,1200);
}
async function refresh(){
  try{ const d=await (await fetch('/status')).json();
    s.textContent='电脑：'+(d.online?'在线':'离线')
      +'  最后心跳 '+(d.age_sec<0?'无':d.age_sec+' 秒前')
      +'\\n唤醒棒：'+(d.esp||'未配置')
      +(d.report?('\\n上次唤醒：'+d.report.verdict):'');
  }catch(e){}
}
refresh(); setInterval(refresh,5000);
</script>"""


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, body, ctype="text/plain; charset=utf-8", code=200):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def _j(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8", code)

    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        p = u.path

        if p == "/":
            return self._send(PAGE, "text/html; charset=utf-8")

        if p == "/status":
            age = int(time.time() - STATE["last_seen"]) if STATE["last_seen"] else -1
            return self._j({"online": age >= 0 and age < 20, "age_sec": age,
                            "host": STATE["host"], "ip": STATE["ip"],
                            "esp": ESP_HOST or "", "report": STATE["report"]})

        # 电脑端每 5 秒来一次。这里顺便把下发的命令按「取一次就清掉」处理。
        if p == "/pc/poll":
            STATE["last_seen"] = time.time()
            STATE["host"] = (q.get("host") or [""])[0]
            STATE["ip"] = (q.get("ip") or [""])[0]
            cmd, STATE["cmd"] = STATE["cmd"], None
            return self._j({"cmd": cmd} if cmd else {})

        if p == "/pc/report" and self.command == "GET":
            return self._j({"ok": True})

        if p == "/pc/wake":
            msg, ok = [], False
            try:
                msg.append("唤醒棒: " + esp("/wake"))
                ok = True
            except Exception as e:
                msg.append("唤醒棒失败: %s" % e)
            n = magic_packet(PC_MAC)
            if n:
                msg.append("魔术包 %d 个" % n)
                ok = ok or True
            return self._send(" ｜ ".join(msg))

        if p == "/pc/sleep":
            STATE["cmd"] = "sleep"
            return self._send("已下发休眠，屏幕上应该几秒内变黑")

        if p == "/pc/monitoroff":
            STATE["cmd"] = "monitor_off"
            return self._send("已下发关屏")

        if p == "/pc/lock":
            try:
                return self._send("已锁屏: " + esp("/lock"))
            except Exception as e:
                return self._send("锁屏失败: %s" % e, code=502)

        return self._send("not found", code=404)

    def do_POST(self):
        if urllib.parse.urlparse(self.path).path != "/pc/report":
            return self._send("not found", code=404)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            STATE["report"] = json.loads(self.rfile.read(n).decode("utf-8", "replace"))
        except Exception:
            return self._send("bad json", code=400)
        STATE["last_seen"] = time.time()
        return self._j({"ok": True})


if __name__ == "__main__":
    if not ESP_HOST:
        print("⚠️  没配 ESP_HOST，唤醒按钮会失败（其它功能还能用）", file=sys.stderr)
    print("面板: http://0.0.0.0:%d/   唤醒棒: %s" % (PORT, ESP_HOST or "(未配置)"))
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
