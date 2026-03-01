"""
╔══════════════════════════════════════════════════════════╗
║  ESP32 → Firebase Realtime Database                     ║
║  Sensors : DHT22 + Rain Sensor (Analog + Digital)       ║
║  Display : SSD1306 OLED 128×64 (I2C)                   ║
║  Cloud   : Firebase RTDB REST API (HTTP PUT + POST)      ║
╚══════════════════════════════════════════════════════════╝

WIRING:
  DHT22 DATA → GPIO 4       (10kΩ pull-up to 3.3V)
  OLED SDA   → GPIO 21
  OLED SCL   → GPIO 22
  Rain D0    → GPIO 34      (digital output of rain module)
  Rain A0    → GPIO 35      (analog output of rain module)

Firebase ke do nodes use hote hain:
  PUT  /weather/current.json  ← latest reading (overwrite)
  POST /weather/history.json  ← push log entry (auto-key)
"""

from machine import Pin, I2C, ADC
import ssd1306
import dht
import network
import urequests
import ujson
import utime
import math

# ════════════════════════════════════════════
#  ⚙️  CONFIG — Yahan apni values bharo
# ════════════════════════════════════════════
WIFI_SSID     = "YOUR_WIFI_SSID"
WIFI_PASSWORD = "YOUR_WIFI_PASSWORD"

# Firebase Realtime Database base URL
# Dashboard URL → Realtime Database → copy URL (with region)
FIREBASE_BASE = "https://wether-system-default-rtdb.asia-southeast1.firebasedatabase.app"

# Agar rules Test Mode me hain toh auth token ki zaroorat nahi
# Agar locked hai toh: FIREBASE_SECRET = "your_database_secret"
FIREBASE_SECRET = None   # None = test mode (no auth)

SEND_INTERVAL = 10   # seconds between readings
DEVICE_ID     = "esp32-01"

# ════════════════════════════════════════════
#  📌 PIN INIT
# ════════════════════════════════════════════
i2c        = I2C(0, scl=Pin(22), sda=Pin(21))
oled       = ssd1306.SSD1306_I2C(128, 64, i2c)
sensor     = dht.DHT22(Pin(4))
rain_do    = Pin(34, Pin.IN)
rain_ao    = ADC(Pin(35))
rain_ao.atten(ADC.ATTN_11DB)   # 0–3.3V full range → 0–4095

# ════════════════════════════════════════════
#  🎨 OLED HELPERS
# ════════════════════════════════════════════

def oled_clear():
    oled.fill(0)

def draw_wifi_icon(x, y, connected):
    """Small wifi icon top-right"""
    if connected:
        oled.text("W", x, y, 1)
    else:
        oled.text("X", x, y, 1)

def draw_progress_bar(x, y, w, h, pct):
    """Horizontal fill bar 0–100%"""
    oled.rect(x, y, w, h, 1)
    fill = int(w * pct / 100)
    if fill > 2:
        oled.fill_rect(x+1, y+1, fill-2, h-2, 1)

def draw_thermometer_icon(x, y, pct):
    """Simple 5-step bar thermometer"""
    for i in range(5):
        filled = 1 if pct >= (i+1)*20 else 0
        oled.fill_rect(x + i*5, y, 4, 8, filled)
        oled.rect(x + i*5, y, 4, 8, 1)

def draw_drop_icon(x, y):
    oled.pixel(x, y,   1)
    oled.pixel(x-1,y+1,1); oled.pixel(x+1,y+1,1)
    oled.pixel(x-2,y+2,1); oled.pixel(x+2,y+2,1)
    oled.pixel(x-2,y+3,1); oled.pixel(x+2,y+3,1)
    oled.pixel(x-1,y+4,1); oled.pixel(x+1,y+4,1)
    oled.pixel(x, y+4, 1)

def screen_boot():
    oled_clear()
    # Expanding ring animation
    for r in range(2, 30, 4):
        oled_clear()
        cx, cy = 64, 24
        for a in range(0, 360, 6):
            rad = math.radians(a)
            px = int(cx + r * math.cos(rad))
            py = int(cy + r * math.sin(rad))
            if 0 <= px < 128 and 0 <= py < 64:
                oled.pixel(px, py, 1)
        oled.show()
        utime.sleep_ms(50)
    oled_clear()
    oled.text("WeatherStation", 4, 10)
    oled.text("ESP32 + Firebase", 0, 24)
    oled.text("Initializing...", 8, 42)
    oled.show()
    utime.sleep(1)

def screen_wifi_connecting(attempt):
    oled_clear()
    oled.text("Connecting WiFi", 0, 0)
    oled.text(WIFI_SSID[:16], 0, 14)
    dots = "." * (attempt % 4 + 1)
    oled.text(dots, 0, 28)
    oled.text("Attempt: " + str(attempt), 0, 42)
    oled.show()

def screen_wifi_ok(ip):
    oled_clear()
    oled.text("WiFi Connected!", 0, 0)
    oled.text(ip[:20], 0, 16)
    oled.text("Firebase Ready", 0, 32)
    oled.show()
    utime.sleep(1)

def screen_reading(temp, hum, rain_pct, rain_label, sent_ok, count):
    oled_clear()

    # ── Title bar ──
    oled.fill_rect(0, 0, 128, 10, 1)
    oled.text("WEATHER LIVE", 8, 1, 0)

    # Firebase status dot (top right)
    status_char = "*" if sent_ok else "!"
    oled.text(status_char, 120, 1, 0)

    # ── Temperature row ──
    oled.text("T:", 0, 15)
    t_str = "{:.1f}C".format(temp)
    oled.text(t_str, 16, 15)
    # mini bar
    t_pct = min(100, max(0, int((temp / 50) * 100)))
    draw_progress_bar(75, 16, 50, 7, t_pct)

    # ── Humidity row ──
    draw_drop_icon(2, 28)
    oled.text("H:", 10, 28)
    h_str = "{:.1f}%".format(hum)
    oled.text(h_str, 26, 28)
    draw_progress_bar(75, 28, 50, 7, int(hum))

    # ── Divider ──
    oled.hline(0, 40, 128, 1)

    # ── Rain row ──
    rain_str = "Rain: " + rain_label
    oled.text(rain_str, 0, 43)
    draw_progress_bar(0, 55, 100, 7, int(rain_pct))
    oled.text("{:.0f}%".format(rain_pct), 102, 55)

    # Reading counter bottom right
    oled.text("#" + str(count), 108, 43)

    oled.show()

def screen_error(msg):
    oled_clear()
    for i in range(3):  # flash
        oled.fill_rect(0, 0, 128, 10, 1)
        oled.text("!! ERROR !!", 8, 1, 0)
        oled.text(msg[:16], 0, 18)
        oled.text(msg[16:32], 0, 30)
        oled.show()
        utime.sleep_ms(300)
        oled_clear()
        oled.show()
        utime.sleep_ms(200)
    oled.text("!! ERROR !!", 0, 0)
    oled.text(msg[:16], 0, 18)
    oled.show()

# ════════════════════════════════════════════
#  📶 WIFI
# ════════════════════════════════════════════

def connect_wifi():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if wlan.isconnected():
        return wlan.ifconfig()[0]

    wlan.connect(WIFI_SSID, WIFI_PASSWORD)
    for attempt in range(1, 21):
        screen_wifi_connecting(attempt)
        utime.sleep(1)
        if wlan.isconnected():
            ip = wlan.ifconfig()[0]
            screen_wifi_ok(ip)
            return ip

    screen_error("WiFi Failed!")
    utime.sleep(2)
    return None

# ════════════════════════════════════════════
#  🌧 RAIN SENSOR PROCESSING
# ════════════════════════════════════════════

def process_rain():
    """
    Rain module: lower ADC = more water on sensor
    Inverted so higher % = heavier rain
    D0: 0 = rain detected, 1 = dry
    """
    adc_raw  = rain_ao.read()
    detected = (rain_do.value() == 0)
    pct      = round((1 - adc_raw / 4095) * 100, 1)
    pct      = max(0, min(100, pct))

    if pct < 5:   label = "None"
    elif pct < 30: label = "Drizzle"
    elif pct < 65: label = "Moderate"
    else:          label = "Heavy"

    return detected, pct, label, adc_raw

# ════════════════════════════════════════════
#  🔥 FIREBASE REST API
# ════════════════════════════════════════════

def firebase_url(path):
    if FIREBASE_SECRET:
        return FIREBASE_BASE + path + "?auth=" + FIREBASE_SECRET
    return FIREBASE_BASE + path

def firebase_put(path, data):
    """PUT — overwrites node (used for /current)"""
    url = firebase_url(path)
    try:
        r = urequests.put(
            url,
            data=ujson.dumps(data),
            headers={"Content-Type": "application/json"},
            timeout=8
        )
        ok = r.status_code in (200, 201, 204)
        r.close()
        return ok
    except Exception as e:
        print("PUT error:", e)
        return False

def firebase_post(path, data):
    """POST — pushes with auto-key (used for /history)"""
    url = firebase_url(path)
    try:
        r = urequests.post(
            url,
            data=ujson.dumps(data),
            headers={"Content-Type": "application/json"},
            timeout=8
        )
        ok = r.status_code in (200, 201)
        r.close()
        return ok
    except Exception as e:
        print("POST error:", e)
        return False

def send_to_firebase(temp, hum, detected, rain_pct, rain_label, adc_raw):
    """
    Dashboard ke liye do operations:
    1. PUT  /weather/current.json  ← always latest value
    2. POST /weather/history.json  ← log entry with auto-key
    """
    payload = {
        "device_id":      DEVICE_ID,
        "temperature":    round(temp, 2),
        "humidity":       round(hum, 2),
        "rain_detected":  detected,
        "rain_intensity": rain_pct,
        "rain_label":     rain_label,
        "rain_adc_raw":   adc_raw,
        "timestamp":      utime.time()
    }

    ok1 = firebase_put("/weather/current.json", payload)
    ok2 = firebase_post("/weather/history.json", payload)

    print("[Firebase] PUT={}, POST={}  T={:.1f} H={:.1f} Rain={}".format(
        ok1, ok2, temp, hum, rain_label))
    return ok1 and ok2

# ════════════════════════════════════════════
#  🚀 MAIN
# ════════════════════════════════════════════

screen_boot()
ip = connect_wifi()
if not ip:
    # Try loop — don't give up
    while True:
        ip = connect_wifi()
        if ip:
            break
        utime.sleep(5)

reading_count = 0

while True:
    try:
        # ── Read DHT22 ──
        sensor.measure()
        temp = sensor.temperature()
        hum  = sensor.humidity()

        # ── Read Rain ──
        detected, rain_pct, rain_label, adc_raw = process_rain()

        reading_count += 1

        # ── Send to Firebase ──
        sent_ok = send_to_firebase(temp, hum, detected, rain_pct, rain_label, adc_raw)

        # ── Update OLED ──
        screen_reading(temp, hum, rain_pct, rain_label, sent_ok, reading_count)

        utime.sleep(SEND_INTERVAL)

    except OSError as e:
        print("Sensor error:", e)
        screen_error("Sensor Err!")
        utime.sleep(3)

    except Exception as e:
        print("General error:", e)
        screen_error(str(e)[:16])
        utime.sleep(3)

        # Reconnect WiFi if needed
        wlan = network.WLAN(network.STA_IF)
        if not wlan.isconnected():
            connect_wifi()
