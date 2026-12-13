# 固件：为什么「按一下」这个动作要写这么复杂

固件只有 500 多行，但**三个细节少一个就唤不醒**。这三条是整件事的核心，先看完再动手。

## 一、USB 描述符必须声明「支持远程唤醒」

插上棒子后，如果 `wake_armed` 名单里根本没有它，说明设备自己没声明这项能力——不是驱动问题，也不是 Windows 设置问题。

判据（插上棒子，在另一台电脑或本机看）：

```
设备电源能力 caps = 0x5D   → 没声明远程唤醒（棒子的出厂默认）
设备电源能力 caps = 0x7F   → 声明了（普通罗技键盘就是这个值）
```

改法只有一个有效：**改 Arduino 核心的默认值**。

文件（版本号按你装的改）：

```
%LOCALAPPDATA%\Arduino15\packages\esp32\hardware\esp32\4.0.0\cores\esp32\USB.cpp
```

```c
// 改前
usb_attributes(TUSB_DESC_CONFIG_ATT_SELF_POWERED)
// 改后
usb_attributes(TUSB_DESC_CONFIG_ATT_SELF_POWERED | TUSB_DESC_CONFIG_ATT_REMOTE_WAKEUP)
```

> ⚠️ **核心包一升级就覆盖，升级后必须重改再重烧。** 忘了这一步，表现就是「棒子在线、能按、但睡着的电脑不醒」，而且几乎没有任何报错提示你哪里错了。

试过但**无效**的两条路，别再浪费时间：

| 试法 | 为什么不行 |
|---|---|
| 在 `setup()` 里调 `USB.usbAttributes(0xA0)` | `CDCOnBoot=cdc` 时 USB 协议栈在 `main()` 之前就启动了，`_started` 已为 true，调用被拒 |
| 建一个全局对象在构造函数里抢跑设置 | 描述符在栈启动时就固化了，构造函数再写也只改内存里的副本 |

## 二、叫醒要「先拉总线，再敲键」

电脑进 S3 后，USB 总线是**挂起**状态。这时候直接发 HID 报告（按键），报告到不了主机——等于白按。

正确顺序，封装成 `fireWake()`：

```c
void fireWake()
{
  for (int i = 0; i < 4; i++)     // 重复 4 次：主机恢复轮询要几十到几百毫秒，第一轮常常丢
  {
    tud_remote_wakeup();          // ① 让主机把总线恢复（没挂起时内部直接返回 false，无副作用）
    delay(300);                   // ② 等主机真的开始轮询
    tapKey(KEY_ESC);              // ③ 这时按键才有人收
    delay(60);
    Mouse.move(2, 0);             // ④ 顺手抖一下鼠标：有些机器只认鼠标活动
    delay(20);
    Mouse.move(-2, 0);
    delay(400);
  }
}
```

`tud_remote_wakeup()` 是 TinyUSB 的 C 函数，在 Arduino 里要自己声明：

```c
extern "C" bool tud_remote_wakeup(void);
```

`tud_ready()` 在预编译库里**没有符号**，调它链接会报 `undefined reference`，用固定延时替代。

## 三、所有唤醒路径都必须走 `fireWake()`

这条最容易漏，也是最难查的：

> 网页点「唤醒」好用，定时唤醒却永远唤不醒。

原因：网页那条路径调了 `tud_remote_wakeup()`，而定时那条路径是直接 `tapKey(KEY_ESC)`，少了拉总线那一步。电脑睡着时两条路径行为完全不一样，但**电脑醒着测试时两条都成功**——所以会得出「功能正常」的错误结论。

固件里现在只有两处触发唤醒，都必须调 `fireWake()`：

| 位置 | 触发方式 |
|---|---|
| `hWake()` | HTTP `GET /wake?token=` |
| `loop()` 里 `wakePending` 到点 | `GET /wakeafter?sec=N&token=` |

## 烧录

```powershell
# 装核心（只需一次）
arduino-cli core install esp32:esp32

# 编译 + 烧录（仓库根目录）
.\scripts\flash.ps1 -Port COM6      # COM6 换成你板子的 CH343 串口号
```

FQBN：

```
esp32:esp32:esp32s3:USBMode=default,CDCOnBoot=cdc,FlashSize=16M,PSRAM=opi,PartitionScheme=default
```

**串口一定要选对**。板子上两个 Type-C 口，只有一个能烧：

| 口 | 烧录时出现的设备 | 能不能烧 |
|---|---|---|
| CH343（丝印常标 UART / COM） | `USB-Enhanced-SERIAL CH343 (COMx)` | ✅ 只能烧这个 |
| 原生 USB（当键鼠用的那个） | `USB Composite Device` + `HID Keyboard Device` + `HID-compliant mouse` + 另一个 COM | ❌ 报 `No serial data received` |

两个口可以同时插。烧完把线从 CH343 口拔掉，留原生口那根当键盘用。

## HTTP 接口

全部 GET，除 `/status` 都要带 `token=`。

| 接口 | 作用 |
|---|---|
| `/status` | 模式、IP、RSSI、运行秒数（不需要 token） |
| `/diag` | 网络诊断：网关、DNS、能否连通面板 |
| `/wake` | **叫醒**：拉总线 + ESC + 抖鼠标 |
| `/wakeafter?sec=N` | N 秒后自动叫醒（自测用，别拿它当定时任务） |
| `/lock` | 锁屏（Win+L） |
| `/key?k=ESC` | 单键。支持 ESC ENTER TAB SPACE 方向键 HOME END PGUP PGDN INSERT DELETE BACKSPACE F1–F12、字母数字 |
| `/combo?c=WIN+L` | 组合键，修饰键 CTRL SHIFT ALT WIN |
| `/move?dx=1&dy=0` | 鼠标相对移动 |
| `/click?b=left` | 单击 left/right/middle |
| `/scroll?n=-3` | 滚轮 |
| `/type?t=hello` | 输入 ASCII 文本 |
| `/keepalive?min=30` | 每 N 分钟抖一下鼠标防止自动睡眠（0 = 关） |
| `/reset` | 清 WiFi 配置并重启（改错 IP/密码把自己关外面时用） |

第一次上电连不上 WiFi 会自己开热点 `ESP32-Wake`，连上后填 SSID/密码，配置存 NVS，重启不丢。也可以走串口配置，见固件 `handleSerialLine()`。
