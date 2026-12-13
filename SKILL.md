---
name: esp32-wake-pc
description: 当用户要「远程叫醒一台睡着的 Windows 电脑」而网络唤醒（WoL 魔术包）又不管用/时好时坏时使用；特别适用于只连 Wi-Fi 的笔记本。做法是插一块 ESP32-S3 当「USB HID 键盘唤醒棒」，睡着的电脑收到 USB 远程唤醒信号 + 一次击键后恢复；再配一个常开盒子上跑的小网页面板，手机点一下就醒，并让电脑醒来后保持黑屏（不亮屏）。也用于排查「棒子按了但电脑不醒」「电脑自己莫名醒来」「唤醒后又被睡回去」这类问题。
---

# 远程叫醒一台睡着的电脑（ESP32 USB 唤醒棒）

## 一句话原理

**Wi-Fi 网卡收不到魔术包，但 USB 口在 S3 下还带电、还被主机当作「可唤醒设备」。** 所以别在网络层折腾了，插一块 ESP32-S3 当 USB 键盘：它先发 USB 远程唤醒信号把总线拉起来，再敲一下 ESC，电脑就醒了。

```
手机 → 常开盒子上的小面板 → ESP32 唤醒棒(局域网 HTTP) → USB HID 击键 → 睡着的电脑醒
                                                              ↓
                                              醒来后自动关屏（醒着但不亮屏）
```

## 什么时候用这套，什么时候别用

| 场景 | 该用什么 |
|---|---|
| 台式机、插了网线 | 直接发魔术包就行，**别搞这套** |
| 笔记本只连 Wi-Fi，魔术包时灵时不灵 | ✅ 这套 |
| 电脑支持「休眠 S4」且真的用 S4 睡 | ❌ USB 口断电，棒子也叫不醒；先改成 S3 |
| 想让电脑到点自己醒 | ✅ 优先用电脑自己的可唤醒定时器（`CreateWaitableTimerW`），别让棒子当闹钟 |

## 落地顺序（别跳步，每步都有判据）

### 1. 先确认能不能唤醒，再谈自动化

插上板子（机身原生 USB-A 口），Windows 上查两件事：

```
powercfg /devicequery wake_armed     # 名单里有没有棒子？
```

没有 → 固件没声明远程唤醒，看 `docs/firmware.md` 第一节（要改 Arduino 核心的 `USB.cpp`，`caps` 从 `0x5D` 变 `0x7F`）。

有 → 直接测：让它 60 秒后自动按键，人离开键鼠、别碰电源键，看电脑会不会在 60 秒左右醒。

> 判「是谁唤醒的」**别看 `powercfg /lastwake`**。不少笔记本会把外接键盘、棒子的唤醒都记成无线网卡。唯一可靠判据是**时间对表**：睡了多久、有没有人碰过。

### 2. 把「只有棒子能唤醒」这件事做干净

默认键盘鼠标都能唤醒电脑，手一碰、桌子一晃就醒。要收窄到只剩棒子：

用 WMI 改（`powercfg /devicedisablewake` 改不了单个 HID 设备，它只认重名的设备名，传实例 ID 报 `0x490`）：

```powershell
# 管理员 PowerShell
Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceWakeEnable |
  Where-Object { $_.Enable -eq $true -and $_.InstanceName -notlike 'HID\VID_303A&PID_1001*' } |
  ForEach-Object { Set-CimInstance -InputObject $_ -Property @{Enable=$false} }
```

顺手把无线网卡唤醒也关掉（很多「睡十几秒自己亮」都是它）：

```
powercfg /devicequery wake_armed          # 先看名字里带 Wireless / Wi-Fi / WLAN 的那个
powercfg /devicedisablewake "<无线网卡名>"
```

### 3. 让它醒来后不亮屏

电脑端跑 `scripts/pc_agent.py`（常驻，出站轮询，不开任何入站端口）：醒来后看 `powercfg /lastwake`，**不是电源键叫醒的就立刻关显示器**。

```powershell
$env:PC_PANEL = "http://192.168.1.2:8765"
python .\scripts\pc_agent.py
```

关屏必须用 `SendMessageTimeoutW` + `SMTO_ABORTIFHUNG`，用 `SendMessageW` 会被无响应的窗口卡死整个脚本。

### 4. 面板：手机点一下

常开的盒子上跑 `scripts/mini_panel.py`（单文件、只用标准库），手机打开 `http://<盒子IP>:8765/`，四个按钮：唤醒 / 休眠 / 关屏 / 锁屏。

## 交付物长什么样

```
firmware/wake_dongle/wake_dongle.ino   ESP32 固件（HID 键盘+鼠标 + HTTP 接口）
scripts/pc_agent.py                    Windows 端常驻：远程休眠、醒了自动关屏、取证上报
scripts/mini_panel.py                  常开盒子上的小面板（单文件）
scripts/flash.ps1                      编译 + 烧录（会先检查核心补丁在不在）
scripts/wake.ps1 / wake.sh             命令行触发唤醒
docs/hardware.md                       插哪个口、怎么判断插对了
docs/firmware.md                       三个必改细节 + 烧录 + HTTP 接口表
docs/windows.md                        谁能唤醒、关网卡、关屏、睡眠门槛
docs/panel.md                          面板协议，接进自己面板时看
docs/pitfalls.md                       15 个坑，每条「现象→病因→处置」
```

## 排查：电脑不醒时按这个顺序查

别猜，五个层面各有一个判据：

1. **固件描述符**：设备电源能力 `caps` 是 `0x7F` 吗（不是 `0x5D`）？
2. **Windows 授权**：`powercfg /devicequery wake_armed` 里有棒子吗？
3. **物理链路**：睡一觉后棒子 `/status` 的 `uptime_s` 是连续的吗（没重启）？插的是机身口还是扩展坞？
4. **时序**：睡下后按一下，隔多久醒？—— 时间对表，能区分是它叫醒的还是别的东西叫醒的。
5. **agent 逻辑**：是不是醒了又被睡回去（"睡不满 N 秒当没睡成"这类规则会误伤）？

详细条目见 `docs/pitfalls.md`。

## 两条硬约束

- **棒子是唯一的远程入口**。电脑睡着时，棒子掉线/线松了，就只能人回来按电源键。所以那根线别拔、棒子别断电。
- **这套东西的口令只防误触，不是安全机制**。HTTP 明文、没有限速，绝对不要把 80 端口映射到公网。要外网用，套一层 Tailscale / WireGuard 再访问面板。
