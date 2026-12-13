# esp32-wake-pc · 用一块 ESP32 叫醒睡着的笔记本

> 只连 Wi-Fi 的笔记本，网络唤醒（WoL）永远在"这次行、下次不行"之间反复横跳。
> 电池撑不住的机器不敢一直开着，可真要远程用一下，它偏偏在睡觉。
>
> 这个仓库的方案是：**别在网络层折腾了，插一块 ESP32-S3 当 USB 键盘。**
> 手机点一下 → 棒子先发 USB 远程唤醒信号、再敲一下 ESC → 电脑醒了 → 屏幕保持黑着。
>
> 它是一份**可以照着做**的流程，同时也是一份**给 AI Agent 用的 Skill**（`SKILL.md`）。

---

## 为什么不用 WoL

| | Wi-Fi 魔术包 | USB HID 唤醒棒 |
|---|---|---|
| 只连 Wi-Fi 的笔记本 | **基本收不到**，多轮测试从没稳定成功过 | 一直好用 |
| 副作用 | 网卡被无关流量唤醒，电脑莫名自己醒 | 无 |
| 需要什么 | 网卡设置 + 路由器配合 + 运气 | 一块开发板、一根线 |
| 睡着时能不能"顺手做点事" | 不能 | 能（锁屏、关屏、打字、抖鼠标） |
| 有没有反馈 | 完全没有 | 有接口能查状态、能日志 |

魔术包还有个更烦的地方：**它失败了不告诉你**。你能看到的只有"电脑没醒"，然后开始怀疑路由器、怀疑防火墙、怀疑网卡驱动。而棒子这条路每一步都能验证——设备在不在、按键有没有发出、睡了多久醒的。

## 它到底解决了什么

一个很具体的场景：笔记本放客厅/书房，人在外面，临时想连回去拿个文件、跑个脚本。

- **要有办法叫醒它**（远程，不用跑回家按电源键）
- **醒来不能亮屏**（半夜客厅亮一下，或者出差时家里突然亮起来，都不合适）
- **别被机灵反噬**（猫踩键盘、桌子一晃就醒，比叫不醒更烦）

三件事这套流程都管：

| 需求 | 做法 |
|---|---|
| 叫醒 | ESP32 当 USB 键盘：`tud_remote_wakeup()` 拉总线 → 敲 ESC |
| 不亮屏 | 电脑端 agent：不是电源键叫醒的，就立刻关显示器 |
| 别误醒 | 只留棒子有唤醒权，键鼠、网卡全部取消 |

## 实测结果

同一台笔记本（只连 Wi-Fi，Intel 无线网卡，Windows），同一晚连续测：

| 场景 | 结果 |
|---|---|
| 定时 25 / 30 / 45 / 60 秒自唤醒 | 全部成功，睡多久醒多久（±2～8 秒） |
| 网页面板点「立即唤醒」 | 成功，唤醒源记为 USB 主机控制器 |
| 唤醒后自动关屏 | 每次都执行，屏幕保持黑，动鼠标才亮 |
| 睡下后**故意摇键鼠 30 秒** | 不醒，满 30 秒才被棒子叫醒 |
| 关掉网卡唤醒后连睡 45 秒 | 不自醒（之前的"睡 16 秒自己亮"就是网卡干的） |

之前同一条 Wi-Fi 魔术包：多轮测试没有一次可靠成功，唯一像成功的记录还疑似是网卡被别的流量叫醒的。

## 最小可用路径

别一次全上，按这个顺序，每步都有明确的"通过"判据：

1. **板子插上，确认能被授权唤醒** — `powercfg /devicequery wake_armed` 里出现棒子的键盘/鼠标
   → 没出现，停下来改固件描述符（`docs/firmware.md` 第一节），别往下走
2. **60 秒后自动按键，电脑会不会醒** — 人离开键鼠、别碰电源键，看时间对不对得上
3. **把唤醒权收窄到只剩棒子** — 摇鼠标不该醒；网卡唤醒也关掉
4. **醒来不亮屏** — 跑 `pc_agent.py`，看日志有没有"已关显示器"
5. **手机点一下** — 盒子上跑 `mini_panel.py`，加个主屏图标

前三步不做完，后面全是白搭。

## 目录

```
firmware/wake_dongle/wake_dongle.ino   固件：HID 键盘 + 鼠标 + HTTP 接口
scripts/pc_agent.py                    Windows 端常驻：远程休眠、醒了关屏、取证上报
scripts/mini_panel.py                  常开盒子上的网页面板（单文件，只用标准库）
scripts/flash.ps1                      编译 + 烧录（会先检查核心补丁在不在）
scripts/wake.ps1 / wake.sh             命令行触发唤醒
docs/hardware.md                       插哪个口、怎么判断插对了
docs/firmware.md                       三个必改细节、烧录、HTTP 接口表
docs/windows.md                        谁能唤醒、关网卡、关屏、睡眠门槛
docs/panel.md                          面板协议（接自己已有面板时看这段）
docs/pitfalls.md                       15 个坑：现象 → 病因 → 处置
SKILL.md                               给 AI Agent 的执行手册
```

## 需要什么

- **ESP32-S3 开发板**一块，要带**原生 USB 口**（如 Espressif 官方 DevKitC-1）。S3 才有原生 USB，老 ESP32 做不了 HID 键鼠
- USB-A 转 Type-C **数据线**（能传数据，不是纯充电线）
- 一个**常开的盒子**：树莓派 / 路由器 / NAS / 退役小主机都行，跑面板用
- 电脑支持 **S3 待机**（`powercfg /a` 能看到「待机 (S3)」）

## 快速开始

```powershell
# 1. 装工具链
arduino-cli core install esp32:esp32

# 2. 改 Arduino 核心的 USB.cpp，加 REMOTE_WAKEUP（见 docs/firmware.md 第一节）
#    这步不做，后面的"按键唤不醒"会让你查一整晚

# 3. 烧录（串口用 CH343 那个口）
.\scripts\flash.ps1 -Port COM6      # COM6 换成你板子的 CH343 串口号

# 4. 电脑端：收到面板命令就睡，醒了关屏
$env:PC_PANEL = "http://192.168.1.2:8765"
python .\scripts\pc_agent.py

# 5. 盒子端：网页面板
cd scripts; cp panel.env.example panel.env   # 填 ESP_HOST / ESP_TOKEN
python3 mini_panel.py
```

手机打开 `http://<盒子IP>:8765/`，点「立即唤醒」。

## 把这段话发给 agent

已经有一个能操作本机的 AI（Claude Code / Cursor / 任何能跑命令的 Agent），让它照手册做：

```
把 https://github.com/peiniwan/esp32-wake-pc clone 下来，按 SKILL.md 帮我把「远程叫醒这台电脑」配好。

机器情况：<笔记本型号>，只连 Wi-Fi，`powercfg /a` 里有 S3。
板子：ESP32-S3 DevKitC-1，已经插在机身 USB-A 口，烧录串口是 COM<实际号>。

要求：
1. 先按 docs/firmware.md 检查 Arduino 核心的 USB.cpp 有没有 REMOTE_WAKEUP，没有就改并重烧；
2. 烧完确认 powercfg /devicequery wake_armed 里出现棒子的键盘和鼠标，不出现就停下来告诉我；
3. 按 docs/windows.md 把唤醒权收窄到只剩棒子，并关掉无线网卡唤醒；
4. 跑一次 60 秒自唤醒验证：人离开键鼠，用时间对表判断是不是棒子叫醒的；
5. 最后汇报：caps 值、wake_armed 名单、睡眠时长与唤醒时刻、有没有自动关屏。
```

**判成功只看数字**：`caps` 是 `0x7F`、`wake_armed` 里只有棒子、睡眠时长和预定时间对得上、日志里有"已关显示器"。缺一条就是没配完。

## 两条必须知道的限制

1. **棒子是唯一的远程入口**。电脑睡着时它掉线、线松了，就只剩"人回来按电源键"。那根线别拔、棒子别断电。
2. **口令只防误触，不是安全机制**。HTTP 明文、无限速，别把 80 端口映射到公网。要外网访问，先套 Tailscale / WireGuard，再访问面板。

## 更多

- 三个必须改对的固件细节 → [`docs/firmware.md`](docs/firmware.md)
- 为什么 `powercfg` 关不掉单个 HID 设备 → [`docs/windows.md`](docs/windows.md)
- 15 个坑，按踩到的顺序 → [`docs/pitfalls.md`](docs/pitfalls.md)
- 风险与免责 → [`DISCLAIMER.md`](DISCLAIMER.md)

## License

MIT
