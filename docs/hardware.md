# 硬件：插哪个口、用哪根线

## 需要什么

| 件 | 要求 | 说明 |
|---|---|---|
| 开发板 | **ESP32-S3**，带原生 USB 口（如 DevKitC-1） | 必须 S3：老 ESP32 没有原生 USB，做不了 HID 键鼠 |
| 数据线 ×1 | USB-A 转 Type-C，**能传数据** | 插电脑机身 USB-A 口，棒子在这里当键鼠 |
| 数据线 ×2（烧录用） | Type-C 转 A/C | 只在烧录时用，插板子另一个口 |

买板子时唯一要确认的：**是不是原生 USB**。ESP32-S3 开发板上有两个 Type-C 口的（一个原生 USB、一个 CH343 串口）最省事；只有一个口且旁边是 CH340 芯片的，做 HID 会很难受。

## 接线

```
        ┌──────────── ESP32-S3 开发板 ────────────┐
        │  [原生 USB 口]        [CH343 串口]      │
        └──────┬────────────────────┬─────────────┘
               │                    │
      USB-A 转 C 线            烧录时才插
               │                    │
      笔记本机身 USB-A 口      （烧完拔掉）
       ← 当键盘鼠标用
```

要点：

1. **插机身原生口，别插扩展坞**。扩展坞里是另一层 Hub，多一层转发，实测不如直插稳。
2. 烧录口那根线**烧完就拔**，省得占一个口，也避免误插。
3. **别插在前面板 / 显示器的 USB 口**上——那些口在 S3 下常常直接断电，棒子就废了。

## 判断口插对了没

设备管理器 / PowerShell：

```powershell
Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match 'VID_303A' } |
  Select-Object Status,Class,FriendlyName | Format-Table -AutoSize
```

**原生口（当键鼠）**应该出这四样：

```
USB Composite Device
HID Keyboard Device
HID-compliant mouse
USB 串行设备 (COM7)
```

**只出 `USB-Enhanced-SERIAL CH343 (COM6)`** 说明插的是烧录口，这会儿棒子还不能当键盘用。

## 供电这件小事

S3 睡眠时笔记本仍然给 USB 口供电，所以棒子不会掉线——这是整套方案成立的前提。验证方法：睡一觉醒来后看它的运行秒数有没有连续。

```
http://<棒子IP>/status
{"mode":"sta","ip":"192.168.1.60","rssi":-48,"uptime_s":409,"keepalive_min":0}
```

睡一次再读，`uptime_s` 如果接着涨（比如 409 → 1200），说明它一直没重启，供电没问题。

如果发现它重启了：换机身上的口，或者进 BIOS 关掉「ErP / EuP」这类节能选项（有些机器会切断 S3 下的 USB 供电）。

## 摆放

棒子插在机身上会凸出来一块，被碰到就断。找个短一点的 USB-A 转 C 线，把板子搁在笔记本后面或者贴个魔术贴固定，别让它吊着晃。
