# Windows 这一侧：谁能唤醒、醒来干什么

棒子只是「按了一下键盘」。真正决定电脑醒不醒、醒了亮不亮屏的，是 Windows 这边三处设置和一个常驻脚本。

## 一、确认你的电脑睡的是 S3，不是 S0

```
powercfg /a
```

- 出现「待机 (S3)」→ 好，USB 设备可以唤醒，这套方案成立
- 只有「新式待机 (S0 低电量空闲)」→ 也可以，但「连 S3 时钟都停」的那套现象不同，实测方法仍适用
- 支持「休眠 (S4)」→ 睡太深，USB 口断电，棒子叫不醒；别用休眠

## 二、只让唤醒棒能唤醒（别让键鼠动一下就醒）

问题是：键盘鼠标本身就是「可唤醒设备」，手一碰、猫一踩、桌子一晃，电脑就醒了。要的是**只有棒子能叫醒它**。

### 先看现在谁有这个权力

```
powercfg /devicequery wake_armed
```

```
HID Keyboard Device
HID Keyboard Device (001)
HID Keyboard Device (004)
HID-compliant mouse (004)
HID Keyboard Device (008)
```

一堆重名的 `HID Keyboard Device`——这就是麻烦所在。

### 关键坑：`powercfg /devicedisablewake` 改不了单个 HID 设备

它只认设备名，而 HID 设备全都叫同一个名字；传设备实例 ID 会失败：

```
powercfg /devicedisablewake "HID\VID_046D&PID_C53F&MI_00\7&..."
→ 无法执行操作。出现了意外错误(0x490): 找不到元素。
```

（顺带说明：**根集线器也永远报 0x490**，因为根集线器本来就不在可单独设置的名单里——普通笔记本都这样，别把它当成「主板不支持 USB 唤醒」的证据。）

### 正解：用 WMI 按设备实例改

用管理员 PowerShell。先看清谁开着：

```powershell
Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceWakeEnable |
  Where-Object { $_.Enable -eq $true } |
  Select-Object @{n='Inst';e={$_.InstanceName}} | Format-Table -AutoSize
```

再只保留棒子（VID 换成你的板子，ESP32-S3 官方开发板是 `VID_303A`）：

```powershell
Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceWakeEnable |
  Where-Object { $_.Enable -eq $true -and $_.InstanceName -notlike 'HID\VID_303A&PID_1001*' } |
  ForEach-Object { Set-CimInstance -InputObject $_ -Property @{Enable=$false} }
```

改完复核，名单应该只剩两根（棒子的键盘 + 鼠标）：

```
HID Keyboard Device (004)
HID-compliant mouse (004)
```

要恢复某个设备：

```powershell
$o = Get-CimInstance -Namespace root\wmi -ClassName MSPower_DeviceWakeEnable |
     Where-Object { $_.InstanceName -like 'HID\VID_046D*' }
Set-CimInstance -InputObject $o -Property @{Enable=$true}
```

> 代价要讲清楚：这么改以后，**外接键盘、鼠标、触摸板都叫不醒电脑**，只能靠棒子或电源键。这正是想要的效果，但要记得棒子是唯一远程入口。

## 三、关掉无线网卡唤醒（否则会莫名自己醒）

如果出现过「刚睡下十几秒自己就亮了」，先怀疑网卡。先查出网卡名：

```powershell
# 看网卡名字
Get-NetAdapter | Select-Object Name,InterfaceDescription,Status | Format-Table -AutoSize
# 看现在谁有唤醒权
powercfg /devicequery wake_armed
```

然后按名字关掉（名字里有 `Wireless` / `Wi-Fi` / `WLAN` 的那个）：

```
powercfg /devicedisablewake "<你的无线网卡名>"
```

例：`powercfg /devicedisablewake "Intel(R) Wi-Fi 6 AX201 160MHz"`
（名字只是举例，你的可能是 AX200 / AX211 / MediaTek MT7921 / Realtek 8822CE 等等。）

这条不是可选项。装过一堆软件的笔记本上，网卡被无关的网络流量唤醒太常见；Wi-Fi 网卡又基本收不到魔术包，留着它只有副作用。

想恢复：

```
powercfg /deviceenablewake "<同一个名字>"
```

## 四、醒来之后自动关屏

目标状态是「机器醒了、随时能远程用，但屏幕黑着，别在半夜把屋里照亮」。

```python
# 只能这么发，带超时
HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER = 0xFFFF, 0x0112, 0xF170
SMTO_ABORTIFHUNG = 0x0002
SendMessageTimeoutW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2,
                    SMTO_ABORTIFHUNG, 1000, byref(res))
```

⚠️ **别用 `SendMessageW`**。它是同步广播：只要有一个程序没在泵消息（卡死、弹了个无响应的框），它就会无限等下去，把整个脚本卡死。实测踩过：一次关屏把 agent 卡住，后面的取证、上报全没执行。

判断「要不要关屏」的规则：醒来后看 `${powercfg /lastwake}`，**不含「电源按钮」才关**。人按电源键是自己在电脑前，屏幕该亮。

## 五、pc_agent.py：让它能远程睡、醒了自动关屏

`scripts/pc_agent.py` 是常驻脚本，做的事：

- 每 5 秒 GET `<面板>/pc/poll`，拿到 `sleep` 就进 S3
- 进 S3 用 `powrprof.SetSuspendState(0,0,0)`
  （**不要**用 `rundll32 powrprof.dll,SetSuspendState 0,1,0`——第二个参数会落成 `bForce=1`，等于顺手禁掉唤醒事件）
- 醒来后立刻：不是电源键叫醒的 → 关屏 → 收集取证 → 上报面板

跑起来。面板地址有两种给法，**选配置文件**，开机自启才不会失效：

```powershell
# 方式一（推荐）：脚本同目录建 pc_agent.env，写两行
#   PC_PANEL=http://192.168.1.2:8765
#   PC_NAME=书房笔记本
cp .\scripts\pc_agent.env.example .\scripts\pc_agent.env   # 然后改内容

# 方式二：临时设环境变量（关掉终端就没了，开机自启拿不到）
$env:PC_PANEL = "http://192.168.1.2:8765"

# 调试用（有控制台，能看日志）
python .\scripts\pc_agent.py
# 日常用（无窗口）
pythonw .\scripts\pc_agent.py
```

开机自启：`shell:startup` 里放个快捷方式即可。日志写在脚本同目录 `pc_agent.log`。

### 那个「睡不到 10 秒就当没睡成」的判断

`SetSuspendState` 偶尔几秒就返回——被别的程序或电源请求打断了，根本没进 S3。原逻辑是「不到 60 秒就返回 = 没睡着，5 秒后重试」，用来防「机器其实没睡，然后一觉睡到第二天」。

但这条规则会**误伤唤醒棒**：棒子 25 秒就把电脑叫醒，返回时长 < 60 秒，被判成「没睡着」，于是刚醒的电脑又被睡回去，而且这时候棒子已经没有待执行的唤醒了——只能人回来按电源键。

所以门槛降到 **10 秒**：真正的睡眠失败是几秒内就返回，10 秒足够区分。改动在 `do_sleep()` 里那一行判断。

## 六、验收（别信「应该可以」）

只做两件事，两次都要「时间对表」：

**1. 定时自唤醒**

```powershell
.\scripts\wake.ps1 -Esp 192.168.1.60 -Token change-me -After 60   # 60 秒后按
# 然后让电脑睡下，人离开键鼠 90 秒
```

看 `pc_agent.log`：睡了多久、醒来时间，是否与 60 秒吻合（实测允许 ±2～8 秒，主机恢复轮询需要时间）。

**2. 键鼠不唤醒**

睡下后**故意摇鼠标、敲键盘 30 秒**，电脑应该毫无反应；到点被棒子叫醒才算通过。

判断「是谁唤醒的」不要只看 `powercfg /lastwake`——不少笔记本的唤醒源归属不可靠（实测：外接键盘唤醒、棒子唤醒，都会被记成无线网卡）。**最可靠的判据是时间**：睡了多久、有没有人碰过电脑。
