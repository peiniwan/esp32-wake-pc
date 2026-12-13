/*
 * ESP32-S3 USB 唤醒棒 / 电脑遥控（键盘 + 鼠标 + 串口）
 * 目标板：ESP32-S3-DevKitC-1（N16R8）
 *
 * 接口（全部走 GET，带 token 参数）：
 *   /status                    设备状态（不需要 token）
 *   /wake?token=               唤醒：ESC + 鼠标抖动
 *   /lock?token=               锁屏 Win+L
 *   /key?k=ESC&token=          单键，支持 ESC ENTER TAB SPACE UP DOWN LEFT RIGHT HOME END
 *                              PGUP PGDN INSERT DELETE BACKSPACE F1..F12 以及字母数字
 *   /combo?c=WIN+L&token=      组合键，修饰键可用 CTRL SHIFT ALT WIN
 *   /move?dx=1&dy=0&token=     鼠标相对移动
 *   /click?b=left&token=       单击 left/right/middle
 *   /scroll?n=-3&token=        滚轮
 *   /type?t=hello&token=       输入 ASCII 文本
 *   /keepalive?min=30&token=   每 N 分钟抖一次鼠标（0=关闭）
 *   /reset?token=              清空 WiFi 配置并重启
 */

#include <WiFi.h>
#include <WebServer.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <USB.h>
#include <USBHIDKeyboard.h>
#include <USBHIDMouse.h>

// ⚠️ 烧之前改成你自己的口令。它只挡局域网里的误触，不是安全机制：
// 这个口子没有 TLS、没有认证次数限制，别把 80 端口映射到公网。
static const char *TOKEN = "change-me";
static const char *AP_SSID = "ESP32-Wake";
static const char *HOSTNAME = "esp32-wake";

USBHIDKeyboard Keyboard;
USBHIDMouse Mouse;
// FQBN 里 CDCOnBoot=cdc 时 USB 协议栈在 main() 之前就起来了，
// setup() 里再调 USB.usbAttributes() 会被拒（_started 已 true），描述符改不动。
// 所以用全局构造函数抢在一切初始化之前把「远程唤醒」位写进去。
struct UsbWakeAttrInit
{
  UsbWakeAttrInit() { USB.usbAttributes(0xA0); }   // 0x80 自供电 + 0x20 远程唤醒
} _usbWakeAttrInit;
WebServer server(80);
Preferences prefs;

String wifiSsid, wifiPass;
bool apMode = false;

unsigned long kaIntervalMs = 0;
unsigned long lastJiggle = 0;

// 延时自唤醒（用于验收自测）
unsigned long wakeAtMs = 0;
bool wakePending = false;

// 串口配网缓冲
String serialBuf;

// ---------------- 按键映射 ----------------
uint8_t keycodeOf(const String &raw)
{
  String s = raw;
  s.trim();
  s.toUpperCase();
  if (s.length() == 1)
  {
    char c = s[0];
    if (c >= 'A' && c <= 'Z')
      return 0x04 + (c - 'A');
    if (c >= '1' && c <= '9')
      return 0x1E + (c - '1');
    if (c == '0')
      return 0x27;
  }
  if (s == "ESC" || s == "ESCAPE")
    return KEY_ESC;
  if (s == "ENTER" || s == "RETURN")
    return KEY_RETURN;
  if (s == "TAB")
    return KEY_TAB;
  if (s == "SPACE")
    return ' ';
  if (s == "BACKSPACE" || s == "BKSP")
    return KEY_BACKSPACE;
  if (s == "DELETE" || s == "DEL")
    return KEY_DELETE;
  if (s == "INSERT" || s == "INS")
    return KEY_INSERT;
  if (s == "UP")
    return KEY_UP_ARROW;
  if (s == "DOWN")
    return KEY_DOWN_ARROW;
  if (s == "LEFT")
    return KEY_LEFT_ARROW;
  if (s == "RIGHT")
    return KEY_RIGHT_ARROW;
  if (s == "HOME")
    return KEY_HOME;
  if (s == "END")
    return KEY_END;
  if (s == "PGUP" || s == "PAGEUP")
    return KEY_PAGE_UP;
  if (s == "PGDN" || s == "PAGEDOWN")
    return KEY_PAGE_DOWN;
  if (s == "PRTSC" || s == "PRINTSCREEN")
    return KEY_PRINT_SCREEN;
  if (s.startsWith("F") && s.length() <= 3)
  {
    int n = s.substring(1).toInt();
    if (n >= 1 && n <= 12)
      return KEY_F1 + (n - 1);
  }
  return 0;
}

void tapKey(uint8_t code)
{
  if (!code)
    return;
  Keyboard.press(code);
  delay(35);
  Keyboard.releaseAll();
}

// 主机睡下去时 USB 总线处于挂起（suspend）状态，这时直接发 HID 报告到不了人。
// 必须先用远程唤醒（remote wakeup）把总线拉起来 —— 这也要求配置描述符里
// 声明了 bmAttributes 的 0x20 位，否则 Windows 根本不会把本设备标成可唤醒。
extern "C" bool tud_remote_wakeup(void);

void busResumePulse()
{
  tud_remote_wakeup();   // 总线没挂起时内部会直接返回 false，无副作用
  delay(80);             // 等主机恢复轮询，再敲键才不丢
}

// 完整的“叫醒一次”：拉总线 → 等主机恢复 → 敲键 + 抖鼠标。
// 主机刚被拉醒时 USB 轮询要几十到几百毫秒才恢复，这期间发的 HID 报告会丢，
// 所以发完唤醒信号先等一拍再敲键；整套重复 4 次保险。
// 网页唤醒和定时自唤醒都必须走这里，否则睡着的电脑收不到按键。
void fireWake()
{
  for (int i = 0; i < 4; i++)
  {
    tud_remote_wakeup();
    delay(300);
    tapKey(KEY_ESC);
    delay(60);
    Mouse.move(2, 0);
    delay(20);
    Mouse.move(-2, 0);
    delay(400);
  }
}

// "WIN+L" / "CTRL+SHIFT+ESC"
bool sendCombo(const String &combo)
{
  uint8_t mods = 0;
  uint8_t key = 0;
  int start = 0;
  while (start <= (int)combo.length())
  {
    int plus = combo.indexOf('+', start);
    String part = (plus < 0) ? combo.substring(start) : combo.substring(start, plus);
    part.trim();
    part.toUpperCase();
    if (part.length())
    {
      if (part == "CTRL" || part == "CONTROL")
        mods |= KEY_LEFT_CTRL;
      else if (part == "SHIFT")
        mods |= KEY_LEFT_SHIFT;
      else if (part == "ALT")
        mods |= KEY_LEFT_ALT;
      else if (part == "WIN" || part == "GUI" || part == "META")
        mods |= KEY_LEFT_GUI;
      else
        key = keycodeOf(part);
    }
    if (plus < 0)
      break;
    start = plus + 1;
  }
  if (!mods && !key)
    return false;
  if (mods)
    Keyboard.press(mods);
  if (key)
  {
    Keyboard.press(key);
    delay(40);
    Keyboard.release(key);
  }
  delay(40);
  Keyboard.releaseAll();
  return true;
}

// ---------------- HTTP 辅助 ----------------
bool auth()
{
  if (server.arg("token") != TOKEN)
  {
    server.send(403, "text/plain", "bad token\n");
    return false;
  }
  return true;
}

void reply(const String &msg)
{
  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.send(200, "text/plain", msg + "\n");
}

// ---------------- 业务路由 ----------------
void hStatus()
{
  String j = "{";
  j += "\"mode\":\"" + String(apMode ? "ap" : "sta") + "\",";
  j += "\"ip\":\"" + WiFi.localIP().toString() + "\",";
  j += "\"ssid\":\"" + wifiSsid + "\",";
  j += "\"rssi\":" + String(WiFi.RSSI()) + ",";
  j += "\"uptime_s\":" + String(millis() / 1000) + ",";
  j += "\"keepalive_min\":" + String(kaIntervalMs / 60000);
  j += "}";
  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.send(200, "application/json", j);
}

void hWake()
{
  if (!auth())
    return;
  fireWake();            // 先把挂起的 USB 总线叫醒，再按键
  reply("wake sent");
}

void hKey()
{
  if (!auth())
    return;
  uint8_t k = keycodeOf(server.arg("k"));
  if (!k)
  {
    server.send(400, "text/plain", "unknown key\n");
    return;
  }
  tapKey(k);
  reply("key " + server.arg("k"));
}

void hCombo()
{
  if (!auth())
    return;
  if (sendCombo(server.arg("c")))
    reply("combo " + server.arg("c"));
  else
    server.send(400, "text/plain", "bad combo\n");
}

void hLock()
{
  if (!auth())
    return;
  sendCombo("WIN+L");
  reply("locked");
}

void hMove()
{
  if (!auth())
    return;
  int dx = server.arg("dx").toInt();
  int dy = server.arg("dy").toInt();
  Mouse.move((int8_t)max(-127, min(127, dx)), (int8_t)max(-127, min(127, dy)));
  reply("moved");
}

void hClick()
{
  if (!auth())
    return;
  String b = server.arg("b");
  uint8_t btn = MOUSE_LEFT;
  if (b == "right")
    btn = MOUSE_RIGHT;
  else if (b == "middle")
    btn = MOUSE_MIDDLE;
  Mouse.click(btn);
  reply("click " + b);
}

void hScroll()
{
  if (!auth())
    return;
  int n = server.arg("n").toInt();
  Mouse.move(0, 0, (int8_t)max(-127, min(127, n)));
  reply("scroll");
}

void hType()
{
  if (!auth())
    return;
  String t = server.arg("t");
  Keyboard.print(t);
  reply("typed " + String(t.length()));
}

void hKeepalive()
{
  if (!auth())
    return;
  long m = server.arg("min").toInt();
  if (m < 0)
    m = 0;
  kaIntervalMs = (unsigned long)m * 60000UL;
  lastJiggle = millis();
  reply("keepalive " + String(m) + " min");
}

void hWakeAfter()
{
  if (!auth())
    return;
  long s = server.arg("sec").toInt();
  if (s <= 0 || s > 3600)
  {
    server.send(400, "text/plain", "sec must be 1..3600\n");
    return;
  }
  wakePending = true;
  wakeAtMs = millis() + (unsigned long)s * 1000UL;
  reply("wake scheduled in " + String(s) + "s");
}

void hDiag()
{
  if (!auth())
    return;
  String j = "{";
  j += "\"status\":" + String((int)WiFi.status()) + ",";
  j += "\"ip\":\"" + WiFi.localIP().toString() + "\",";
  j += "\"gw\":\"" + WiFi.gatewayIP().toString() + "\",";
  j += "\"mask\":\"" + WiFi.subnetMask().toString() + "\",";
  j += "\"dns\":\"" + WiFi.dnsIP().toString() + "\",";
  j += "\"bssid\":\"" + WiFi.BSSIDstr() + "\",";
  j += "\"channel\":" + String(WiFi.channel()) + ",";
  j += "\"rssi\":" + String(WiFi.RSSI()) + ",";
  j += "\"hostname\":\"" + String(WiFi.getHostname()) + "\",";
  WiFiClient c1;
  bool gwOk = c1.connect(WiFi.gatewayIP(), 80, 1500);
  c1.stop();
  WiFiClient c2;
  bool panelOk = c2.connect(IPAddress(192, 168, 0, 2), 8765, 1500);
  c2.stop();
  j += "\"tcp_gw\":" + String(gwOk ? "true" : "false") + ",";
  j += "\"tcp_panel\":" + String(panelOk ? "true" : "false");
  j += "}";
  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.send(200, "application/json", j);
}

void hReset()
{
  if (!auth())
    return;
  prefs.remove("ssid");
  prefs.remove("pass");
  reply("cleared, rebooting");
  delay(500);
  ESP.restart();
}

// ---------------- 配网门户 ----------------
void hPortalForm()
{
  String html = "<!doctype html><meta charset=utf-8><title>ESP32-Wake</title>";
  html += "<body style='font-family:sans-serif;max-width:420px;margin:40px auto'>";
  html += "<h2>ESP32-Wake 配网</h2>";
  html += "<form method='POST' action='/save'>";
  html += "<p>WiFi 名称<br><input name='ssid' style='width:100%;padding:8px'></p>";
  html += "<p>WiFi 密码<br><input name='pass' type='password' style='width:100%;padding:8px'></p>";
  html += "<p><button style='padding:10px 20px'>保存并重启</button></p>";
  html += "</form></body>";
  server.send(200, "text/html", html);
}

void hPortalSave()
{
  String s = server.arg("ssid");
  String p = server.arg("pass");
  if (!s.length())
  {
    server.send(400, "text/plain", "ssid empty\n");
    return;
  }
  prefs.putString("ssid", s);
  prefs.putString("pass", p);
  server.send(200, "text/html", "<meta charset=utf-8><h3>已保存，正在重启…</h3>");
  delay(800);
  ESP.restart();
}

// ---------------- 启动 ----------------
void startStaServer()
{
  server.on("/status", hStatus);
  server.on("/wake", hWake);
  server.on("/lock", hLock);
  server.on("/key", hKey);
  server.on("/combo", hCombo);
  server.on("/move", hMove);
  server.on("/click", hClick);
  server.on("/scroll", hScroll);
  server.on("/type", hType);
  server.on("/keepalive", hKeepalive);
  server.on("/wakeafter", hWakeAfter);
  server.on("/diag", hDiag);
  server.on("/reset", hReset);
  server.on("/", []()
            { reply("esp32-wake ready"); });
  server.begin();

  if (MDNS.begin(HOSTNAME))
    MDNS.addService("http", "tcp", 80);

  Serial.printf("[wake] WiFi OK: %s  http://%s/\n", WiFi.localIP().toString().c_str(),
                WiFi.localIP().toString().c_str());
  Serial.printf("[wake] mDNS: http://%s.local/\n", HOSTNAME);
}

void startPortal()
{
  apMode = true;
  WiFi.mode(WIFI_AP);
  WiFi.softAP(AP_SSID);
  server.on("/", hPortalForm);
  server.on("/save", HTTP_POST, hPortalSave);
  server.begin();
  Serial.printf("[wake] 未连上 WiFi，已开热点 %s  http://192.168.4.1/\n", AP_SSID);
}

void setup()
{
  Serial.begin(115200);
  delay(300);

  USB.usbAttributes(0xA0);   // 0x80 自供电 + 0x20 远程唤醒（已被全局构造提前设过，这里再兜一次）
  USB.begin();
  Keyboard.begin();
  Mouse.begin();

  prefs.begin("wake", false);
  wifiSsid = prefs.getString("ssid", "");
  wifiPass = prefs.getString("pass", "");

  if (wifiSsid.length())
  {
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);
    WiFi.begin(wifiSsid.c_str(), wifiPass.c_str());
    unsigned long t0 = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - t0 < 15000)
      delay(200);
  }

  if (WiFi.status() == WL_CONNECTED)
    startStaServer();
  else
    startPortal();
}

// ---------------- 串口配网 ----------------
void handleSerialLine(String line)
{
  line.trim();
  if (line.startsWith("CFG "))
  {
    String v = line.substring(4);
    int bar = v.indexOf('|');
    if (bar > 0)
    {
      String s = v.substring(0, bar);
      String p = v.substring(bar + 1);
      prefs.putString("ssid", s);
      prefs.putString("pass", p);
      Serial.println("[wake] config saved, rebooting");
      delay(300);
      ESP.restart();
    }
    Serial.println("[wake] CFG format: CFG ssid|password");
  }
  else if (line == "STATUS")
  {
    Serial.printf("[wake] mode=%s ip=%s ssid=%s rssi=%d ka_min=%lu\n",
                  apMode ? "ap" : "sta", WiFi.localIP().toString().c_str(),
                  wifiSsid.c_str(), WiFi.RSSI(), kaIntervalMs / 60000);
  }
  else if (line == "NET")
  {
    Serial.printf("[wake] status=%d ip=%s gw=%s mask=%s dns=%s bssid=%s ch=%d rssi=%d\n",
                  (int)WiFi.status(), WiFi.localIP().toString().c_str(),
                  WiFi.gatewayIP().toString().c_str(), WiFi.subnetMask().toString().c_str(),
                  WiFi.dnsIP().toString().c_str(), WiFi.BSSIDstr().c_str(),
                  WiFi.channel(), WiFi.RSSI());
  }
  else if (line == "RESET")
  {
    prefs.remove("ssid");
    prefs.remove("pass");
    Serial.println("[wake] cleared, rebooting");
    delay(300);
    ESP.restart();
  }
}

void loop()
{
  server.handleClient();

  if (!apMode && kaIntervalMs > 0 && millis() - lastJiggle >= kaIntervalMs)
  {
    Mouse.move(1, 0);
    delay(15);
    Mouse.move(-1, 0);
    lastJiggle = millis();
  }

  if (wakePending && (long)(millis() - wakeAtMs) >= 0)
  {
    wakePending = false;
    fireWake();
    Serial.println("[wake] scheduled wake sent");
  }

  while (Serial.available())
  {
    char c = (char)Serial.read();
    if (c == '\r')
      continue;
    if (c == '\n')
    {
      handleSerialLine(serialBuf);
      serialBuf = "";
    }
    else if (serialBuf.length() < 200)
    {
      serialBuf += c;
    }
  }

  delay(2);
}
