#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PC 电源代理（Windows 端）

作用：让一台常开的盒子（树莓派 / 路由器 / NAS / 小主机）上的面板能控制这台电脑睡眠，
并在「不是人按电源键」的唤醒之后自动关掉显示器 —— 做到「醒着，但不亮屏」。

工作方式（刻意做成「出站轮询」：不开入站端口、不动防火墙、不装服务）：
  每 5 秒 GET  <面板>/pc/poll?host=..&ip=..
  面板返回 {"cmd":"sleep"} 就执行 S3 睡眠；顺手把 IP/心跳报上去，
  所以面板能显示在线状态，DHCP 换 IP 也自动跟随。
  醒来后 POST <面板>/pc/report，把「这次是谁叫醒的」告诉面板。

唤醒本身不走本进程：电脑睡着时它也不跑。叫醒靠 ESP32 唤醒棒（见 firmware/），
或者系统自己的 RTC 定时器（本文件的 set_wake_timer）。

配置（环境变量）：
  PC_PANEL   面板地址，如 http://192.168.1.2:8765    必填
  PC_NAME    这台电脑在面板上的名字，默认取主机名

启动：pythonw.exe pc_agent.py   （无窗口，建议放启动文件夹开机自启）
调试：python.exe  pc_agent.py   （有控制台，能看到日志）
"""
import ctypes
from ctypes import wintypes
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def _cfg(name, default=""):
    """先读环境变量，再读脚本同目录的 pc_agent.env（一行一个 KEY=VALUE，# 开头是注释）。

    支持文件是为了「开机自启」时不用先配好环境变量——快捷方式拉起来的进程
    拿不到你在终端里 export 的值，这是最常见的「重启后就不工作了」。
    """
    v = (os.environ.get(name) or "").strip()
    if v:
        return v
    p = os.path.join(HERE, "pc_agent.env")
    if os.path.isfile(p):
        try:
            for line in open(p, encoding="utf-8"):
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, val = line.split("=", 1)
                if k.strip() == name:
                    return val.strip().strip('"').strip("'")
        except Exception:
            pass
    return default


PANEL = _cfg("PC_PANEL").rstrip("/")
PC_NAME = _cfg("PC_NAME") or socket.gethostname()
POLL_SEC = 5
if not PANEL:
    raise SystemExit("没配面板地址：设置环境变量 PC_PANEL，或在脚本同目录建 pc_agent.env，"
                     "写一行 PC_PANEL=http://192.168.1.2:8765")
LOG = os.path.join(HERE, "pc_agent.log")
STATE = os.path.join(HERE, "pc_last_sleep.json")
REPORT_J = os.path.join(HERE, "wake_report.json")
REPORT_T = os.path.join(HERE, "wake_report.txt")


def log(msg):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg)
    try:
        if os.path.exists(LOG) and os.path.getsize(LOG) > 512 * 1024:
            os.replace(LOG, LOG + ".1")
        if sys.stdout is not None:          # pythonw 下 sys.stdout 是 None
            print(line, flush=True)
    except Exception:
        pass
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def local_ip():
    """取本机在局域网里的出口 IP（UDP connect 不会真的发包，只是想拿到路由选中的源地址）。"""
    host = "8.8.8.8"
    try:
        host = urllib.request.urlparse(PANEL).hostname or host
    except Exception:
        pass
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 80))
        return s.getsockname()[0]
    except Exception:
        return ""
    finally:
        s.close()


def poll(ip):
    wake_at = int(_TIMER["at"] or 0)
    url = "%s/pc/poll?host=%s&ip=%s&wake=%d" % (PANEL, PC_NAME, ip, wake_at)
    req = urllib.request.Request(url, headers={"User-Agent": "pc-agent/1.2"})
    with urllib.request.urlopen(req, timeout=8) as r:
        return json.loads(r.read().decode("utf-8"))


def _run(cmd, timeout=25):
    """跑命令，按 GBK 解中文输出（Windows 控制台码页 cp936）。"""
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, timeout=timeout,
                           encoding="gbk", errors="replace")
        return ((p.stdout or "") + (p.stderr or "")).strip()
    except Exception as e:
        return "命令失败: %s" % e


def _save(path, obj):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception as e:
        log("写 %s 失败: %s" % (path, e))
        return False


# ── RTC 定时唤醒：可唤醒定时器（内核对象，不需要管理员，不碰计划任务）──
# fResume=True 是钥匙：到期时由 RTC 把系统从 S3 拉起来；任务计划里那个
#「唤醒计算机运行此任务」底下用的就是这个。句柄必须一直握着，关了就失效。
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_k32.CreateWaitableTimerW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
_k32.CreateWaitableTimerW.restype = wintypes.HANDLE
_k32.SetWaitableTimer.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.LARGE_INTEGER),
                                  wintypes.LONG, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL]
_k32.SetWaitableTimer.restype = wintypes.BOOL
_k32.CancelWaitableTimer.argtypes = [wintypes.HANDLE]
_k32.CancelWaitableTimer.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL
_TIMER = {"h": None, "at": 0.0}


def set_wake_timer(seconds):
    """挂一个能在 S3 下把系统叫醒的定时器，返回醒来时间戳。"""
    h = _k32.CreateWaitableTimerW(None, False, None)
    if not h:
        raise OSError("CreateWaitableTimerW 失败: %d" % ctypes.get_last_error())
    due = wintypes.LARGE_INTEGER(-int(seconds * 10_000_000))   # 负值 = 相对，单位 100ns
    if not _k32.SetWaitableTimer(h, ctypes.byref(due), 0, None, None, True):
        raise OSError("SetWaitableTimer 失败: %d" % ctypes.get_last_error())
    _TIMER["h"] = h
    _TIMER["at"] = time.time() + seconds
    log("已设定时唤醒：%s（%d 秒后）"
        % (time.strftime("%F %T", time.localtime(_TIMER["at"])), seconds))
    log("powercfg -waketimers: %s" % (_run("powercfg -waketimers")[:300] or "(空)"))
    return _TIMER["at"]


def clear_wake_timer():
    """醒来后把定时器真正拆掉：取消 + 关闭句柄。

    只把 _TIMER 置空是不够的 —— 内核对象还在，没到期到点照样会触发，
    等于留了颗哑弹（用户手动唤醒后会误以为定时已经取消）。
    """
    h = _TIMER.get("h")
    if h:
        try:
            _k32.CancelWaitableTimer(h)
            _k32.CloseHandle(h)
            log("定时器已取消并关闭句柄")
        except Exception as e:
            log("关闭定时器失败：%s" % e)
    _TIMER["h"] = None
    _TIMER["at"] = 0.0


def monitor_off():
    """把显示器关掉（不动系统）。醒来后先关屏，动鼠标/键盘才亮。

    ⚠️ 必须用 SendMessageTimeoutW，不能用 SendMessageW：
    后者广播给所有顶层窗口是完全同步的，只要有一个程序没在泵消息（卡死/无响应），
    它就会**无限等**——2026-11-14 实测把 agent 整个卡死，后续取证、上报、
    发 Telegram 全部没执行。SMTO_ABORTIFHUNG + 1 秒超时才是安全的。
    """
    try:
        HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER = 0xFFFF, 0x0112, 0xF170
        SMTO_ABORTIFHUNG = 0x0002
        res = ctypes.c_size_t(0)
        ok = ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2,
            SMTO_ABORTIFHUNG, 1000, ctypes.byref(res))
        return bool(ok)
    except Exception as e:
        log("关显示器失败：%s" % e)
        return False


def snap_before_sleep():
    """睡之前存证：谁被授权唤醒、网卡什么状态、IP 多少。"""
    armed = _run("powercfg -devicequery wake_armed")
    nic = _run('powershell -NoProfile -Command "Get-NetAdapter | Where-Object '
               '{$_.Status -eq \'Up\'} | ForEach-Object { $_.Name + \' | \' + '
               '$_.MacAddress + \' | \' + $_.LinkSpeed }"', timeout=30)
    d = {
        "at": time.time(),
        "at_str": time.strftime("%F %T"),
        "ip": local_ip(),
        "wake_armed": [x for x in armed.splitlines() if x.strip()],
        "nics": [x for x in nic.splitlines() if x.strip()],
    }
    _save(STATE, d)
    log("睡眠前快照：IP=%s · 可唤醒设备 %d 个 · 在线网卡 %d 块"
        % (d["ip"], len(d["wake_armed"]), len(d["nics"])))
    return d


def _is_wireless(src):
    """唤醒源看着像不像无线/网络适配器。别写死某一块网卡的型号，换机器就失效了。"""
    low = (src or "").lower()
    return any(k in low for k in
               ("wireless", "wi-fi", "wifi", "wlan", "802.11", "网络适配器", "无线"))


def forensics_after_sleep(snap, lastwake=None):
    """醒来立刻取证：这次到底是魔术包叫醒的，还是别的东西？"""
    sleep_at = float(snap.get("at") or time.time())
    dur = max(0, time.time() - sleep_at)
    planned = float(_TIMER.get("at") or 0)      # 睡前有没有约定时间

    if lastwake is None:
        lastwake = _run("powercfg /lastwake")
    armed = _run("powercfg -devicequery wake_armed")
    ev = _run('powershell -NoProfile -Command "Get-WinEvent -FilterHashtable '
              '@{LogName=\'System\';ProviderName=\'Microsoft-Windows-Power-Troubleshooter\'} '
              '-MaxEvents 2 | ForEach-Object { $_.TimeCreated.ToString(\'yyyy-MM-dd HH:mm:ss\') '
              '+ \' || \' + ($_.Message -replace \'\\s+\', \' \') }"', timeout=45)
    kp = _run('powershell -NoProfile -Command "Get-WinEvent -FilterHashtable '
              '@{LogName=\'System\';Id=42,107} -MaxEvents 4 | ForEach-Object { '
              '$_.TimeCreated.ToString(\'HH:mm:ss\') + \' #\' + $_.Id + \' \' + '
              '(($_.Message -split \'\\s+\')[0..7] -join \' \') }"', timeout=45)

    # 唤醒源：优先“电源疑难解答”事件里的「唤醒源」，退而求其次看 lastwake 的「类型」
    src = ""
    m = re.search(r"(?:唤醒源|Wake Source)[:：]\s*([^|\r\n]{0,90})", ev)
    if m:
        src = m.group(1).strip().splitlines()[0].strip() if m.group(1).strip() else ""
    if not src:
        m = re.search(r"(?:类型|Type)[:：]\s*([^\r\n|]{0,50})", lastwake)
        if m:
            src = m.group(1).strip()

    low = src.lower()
    if _is_wireless(src):
        # 不少笔记本的唤醒源归属不可靠：外接键盘唤醒、USB 唤醒棒唤醒，都可能被记成
        # 某块无线网卡。所以这里只描述“记到了什么”，不要断言是魔术包。
        verdict = "记录为无线网卡唤醒（本机归属不准，未必真是它）"
    elif "usb" in low or "可扩展主机控制器" in src:
        verdict = "USB 设备唤醒（键盘/鼠标/唤醒棒）"
    elif "电源按钮" in src or "power button" in low:
        verdict = "电源按钮唤醒（人为按了电源键）"
    elif src:
        verdict = "其他唤醒源：%s" % src
    else:
        verdict = "解析不到唤醒源（可能未记录，或没真正进 S3）"

    # 定时唤醒在 Windows 里通常不落设备唤醒源（RTC 不算“设备”）。
    # 兜底判据：时间差 ±60 秒；但**电源按钮/网卡这类明确证据优先**，
    # 不能被时间巧合覆盖（测过一次：差 147 秒还报“定时器唤醒”）。
    gap = int(abs(time.time() - planned)) if planned else 9999
    timed_ok = bool(planned and gap <= 60)
    if timed_ok and "电源按钮" not in src and "power button" not in low \
            and not _is_wireless(src):
        verdict = "定时器唤醒（RTC，与预设时间相差 %d 秒）" % gap

    rep = {
        "at": time.time(),
        "at_str": time.strftime("%F %T"),
        "slept_at": snap.get("at_str"),
        "sleep_sec": int(dur),
        "planned_wake_at": (time.strftime("%F %T", time.localtime(planned)) if planned else None),
        "timed_wake_hit": timed_ok,
        "wake_source": src or "（未能解析）",
        "verdict": verdict,
        "ip_before": snap.get("ip"),
        "ip_after": local_ip(),
        "wake_armed_before": snap.get("wake_armed"),
        "wake_armed_after": armed.splitlines(),
        "nics_before": snap.get("nics"),
        "lastwake": lastwake[:1800],
        "event": ev[:2200],
        "kernel_power": kp[:1200],
    }
    _save(REPORT_J, rep)

    txt = ["=== %s · 睡眠 %d 秒后唤醒 ===" % (rep["at_str"], rep["sleep_sec"]),
           "结论: " + verdict,
           "唤醒源: " + rep["wake_source"],
           "睡前 IP: %s   醒来 IP: %s" % (rep["ip_before"], rep["ip_after"]),
           "", "[powercfg /lastwake]", lastwake, "",
           "[电源疑难解答事件]", ev, "",
           "[Kernel-Power 42/107]", kp]
    try:
        with open(REPORT_T, "w", encoding="utf-8") as f:
            f.write("\n".join(txt))
    except Exception:
        pass

    log("=== 已从睡眠恢复 ===")
    log("结论: %s" % verdict)
    log("唤醒源原始值: %s" % rep["wake_source"])
    clear_wake_timer()        # 先取消 + 关句柄（它自己会把 _TIMER 清空）
                              # 顺序不能反：先置 None 就再也拿不到句柄，旧定时器永远关不掉

    post_report(rep)
    return rep


# 醒来瞬间 Wi-Fi 常常还没连上（2026-12-02 08:30 实测：WinError 10065 主机不可达），
# 一次 POST 失败就把「电脑已唤醒」那条 Telegram 弄丢了。所以：等一会儿重试，
# 还不行就挂着，等主循环下一次 poll 通了再补发。
_PENDING_REPORT = {"rep": None}


def post_report(rep, tries=5, gap=8):
    for i in range(max(1, tries)):
        try:
            data = json.dumps(rep, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(PANEL + "/pc/report", data=data, method="POST")
            req.add_header("Content-Type", "application/json; charset=utf-8")
            with urllib.request.urlopen(req, timeout=12) as r:
                log("诊断报告已上报面板: %s" % r.read().decode(errors="replace")[:60])
            _PENDING_REPORT["rep"] = None
            return True
        except Exception as e:
            if i + 1 >= tries:
                log("上报失败（已试 %d 次，本地已存 wake_report.txt/json，"
                    "等轮询通了自动补发）：%s" % (tries, e))
            else:
                log("上报没通（第 %d/%d 次，%d 秒后重试）：%s"
                    % (i + 1, tries, gap, e))
                time.sleep(gap)
    _PENDING_REPORT["rep"] = rep
    return False


def do_sleep(wake_sec=0):
    """进 S3。与 pc-sleep skill 同一套机制：powrprof.SetSuspendState(0,0,0)。

    wake_sec > 0 时先挂可唤醒定时器，到点自己醒。
    刻意不用 rundll32 powrprof.dll,SetSuspendState 0,1,0 —— 那个第二参落成
    bForce=1，会一起把 bWakeupEventsDisabled 置上，等于禁掉唤醒事件。

    ⚠️ 2026-12-01 补：SetSuspendState 偶尔 2 秒内就返回（睡眠被别的程序/电源
    请求打断，进 S3 没成功）。原逻辑把它当「已经醒来」，接着就把刚挂的定时器
    拆了 —— 机器随后真睡下去，却再没人叫醒它。2026-11-30 22:52 丢掉次日 8:30
    就是这个：睡 2 秒就返回、定时器被 clear、一觉睡到 21:19 才发现。
    所以：返回太快、且唤醒源不是电源键/网卡 → 判定没睡成，保留定时器重试。
    """
    if wake_sec > 0:
        try:
            set_wake_timer(wake_sec)
        except Exception as e:
            log("设定时唤醒失败：%s（照样睡，但不会自动醒）" % e)
    snap = snap_before_sleep()
    log("收到休眠命令 → SetSuspendState(0,0,0) → S3（下一行要等被唤醒才出现）")
    lw = ""
    for attempt in (1, 2, 3):
        t0 = time.time()
        try:
            ctypes.windll.powrprof.SetSuspendState(0, 0, 0)   # 挂到被唤醒才返回
        except Exception as e:
            log("执行休眠失败：%s" % e)
            return
        dur = time.time() - t0
        lw = _run("powercfg /lastwake")
        # 睡眠被系统拒绝时 SetSuspendState 会在几秒内就返回；真进了 S3 再被唤醒，
        # 哪怕只有十几秒（ESP32 唤醒棒 25 秒就按键）也是一次正常唤醒，不能再睡回去。
        # 原门槛是 60 秒，会把棒子的远程唤醒误判成“没睡着”并重新入睡（2026-12-12 实测坑）。
        if "电源按钮" in lw or "Power Button" in lw or dur >= 10:
            break                                   # 真睡了又醒，才算醒来
        log("SetSuspendState 只挂了 %.1f 秒就返回（睡眠被打断），定时器保留，"
            "5 秒后重试第 %d/3 次" % (dur, min(attempt + 1, 3)))
        time.sleep(5)
    # 醒来了。先看是谁叫醒的：不是电源键就立刻关屏，做到「醒着但不亮屏」
    if "电源按钮" not in lw and "Power Button" not in lw:
        monitor_off()
        log("静默唤醒：已关显示器（摇鼠标/按键才亮）")
    forensics_after_sleep(snap, lw)


def main():
    log("agent 启动 · 面板=%s · 设备名=%s · 轮询 %ds" % (PANEL, PC_NAME, POLL_SEC))
    ip = ""
    while True:
        try:
            if not ip:
                ip = local_ip()
            d = poll(ip) or {}
            if _PENDING_REPORT["rep"]:       # 醒来时没发出去的唤醒诊断，网络通了补发
                post_report(_PENDING_REPORT["rep"], tries=1)
            if d.get("cmd") == "sleep":
                do_sleep(int(d.get("wake") or 0))
                time.sleep(20)       # 醒来后别把队列里的旧命令再吃一遍
                ip = local_ip()
            elif d.get("cmd") == "monitor_off":
                # 面板「关屏」按钮：远程把显示器关掉，机器继续跑
                log("收到关屏命令 → SC_MONITORPOWER")
                monitor_off()
                time.sleep(2)
        except Exception as e:
            log("轮询失败（面板不可达？）：%s" % e)
            ip = ""                  # 下次重取，换网络也跟得上
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("手动停止")
