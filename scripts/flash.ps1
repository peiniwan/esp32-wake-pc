# 编译并烧录唤醒棒
#
# 用法（在仓库根目录）：
#   .\scripts\flash.ps1 -Port COM6
#   .\scripts\flash.ps1 -Port COM6 -Serial "COM20"   # 板子两个口都插着时
#
# 前置：装好 arduino-cli，并 `arduino-cli core install esp32:esp32`
# 警告：烧之前一定要读 docs\firmware.md 第二节 —— 不改 Arduino 核心的 USB.cpp，
#       烧进去的棒子在电脑睡着时叫不醒机器。

param(
    [string]$Port = "COM6",
    [string]$Fqbn = "esp32:esp32:esp32s3:USBMode=default,CDCOnBoot=cdc,FlashSize=16M,PSRAM=opi,PartitionScheme=default",
    [string]$Cli = "arduino-cli",
    [string]$Sketch = "firmware\wake_dongle",
    [string]$BuildDir = "build"
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

Write-Host "==> 检查核心补丁（远程唤醒描述符）" -ForegroundColor Cyan
$core = Join-Path $env:LOCALAPPDATA "Arduino15\packages\esp32\hardware\esp32"
$usbcpp = Get-ChildItem -Path $core -Filter USB.cpp -Recurse -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match "cores\\esp32\\USB.cpp$" } | Select-Object -First 1
if (-not $usbcpp) {
    Write-Warning "没找到 $core\*\cores\esp32\USB.cpp，确认 esp32 核心装好了？"
} elseif ((Get-Content -LiteralPath $usbcpp.FullName -Raw) -match "REMOTE_WAKEUP") {
    Write-Host "    补丁在：$($usbcpp.FullName)" -ForegroundColor Green
} else {
    Write-Warning "USB.cpp 还没加 REMOTE_WAKEUP，烧进去的棒子唤不醒睡着的电脑（见 docs\firmware.md）"
}

Write-Host "==> 编译" -ForegroundColor Cyan
& $Cli compile --fqbn $Fqbn --output-dir $BuildDir $Sketch
if ($LASTEXITCODE -ne 0) { throw "编译失败" }

Write-Host "==> 烧录到 $Port" -ForegroundColor Cyan
& $Cli upload -p $Port --input-dir $BuildDir
if ($LASTEXITCODE -ne 0) { throw "烧录失败：确认这根线插的是 CH343 那个口（串口烧录口），不是当键鼠的原生口" }

Write-Host "==> 完成。拔掉烧录线，把原生口那根线插到电脑机身的 USB-A 口" -ForegroundColor Green
