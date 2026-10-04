/*
 * Peeki: AI-Thinker ESP32-CAM -> outbound HTTPS -> peeki.tech.
 * VGA JPEG capture, 1/8-scale decoded pixel differencing, bounded upload rate,
 * periodic refresh, heartbeat/config polling, and MGuest captive-portal recovery.
 * No cloud model or database credentials live on this device.
 * Board: esp32:esp32:esp32cam, PSRAM enabled. Requires ArduinoJson 7.
 */
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <esp_camera.h>
#include <img_converters.h>
#include <time.h>
#if __has_include("config.h")
#include "config.h"
#else
#include "config.example.h"
#endif

static const int FLASH_LED = 4;
static const int STATUS_LED = 33;  // small red LED, active low
static uint8_t rgb565[80 * 60 * 2];
static uint8_t baseline[32 * 24];
static uint8_t thumbnail[32 * 24];
static bool haveBaseline = false, cameraReady = false, captureEnabled = true;
static bool live = false, forceRefresh = true;
static float diffThreshold = 0.035;
static uint32_t minUploadMs = 1200, refreshMs = 15000;
static uint32_t sequence = 0, lastUpload = 0, lastHeartbeat = 0, lastCapture = 0;
static uint32_t lastReconnect = 0, lastPortal = 0, retryAt = 0, failures = 0;
static char bootId[20];

bool initCamera() {
  camera_config_t c = {};
  c.ledc_channel = LEDC_CHANNEL_0; c.ledc_timer = LEDC_TIMER_0;
  c.pin_d0 = 5; c.pin_d1 = 18; c.pin_d2 = 19; c.pin_d3 = 21;
  c.pin_d4 = 36; c.pin_d5 = 39; c.pin_d6 = 34; c.pin_d7 = 35;
  c.pin_xclk = 0; c.pin_pclk = 22; c.pin_vsync = 25; c.pin_href = 23;
  c.pin_sccb_sda = 26; c.pin_sccb_scl = 27; c.pin_pwdn = 32; c.pin_reset = -1;
  c.xclk_freq_hz = 20000000; c.frame_size = FRAMESIZE_VGA;
  c.pixel_format = PIXFORMAT_JPEG; c.jpeg_quality = 12;
  c.fb_count = psramFound() ? 2 : 1;
  c.fb_location = psramFound() ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  c.grab_mode = CAMERA_GRAB_LATEST;
  esp_err_t result = esp_camera_init(&c);
  Serial.printf("[Camera] %s\n", result == ESP_OK ? "ready: VGA JPEG" : "initialization failed");
  return result == ESP_OK;
}

void applyConfig(const String &body) {
  JsonDocument doc;
  if (deserializeJson(doc, body)) return;
  bool nextEnabled = doc["camera_enabled"] | captureEnabled;
  if (nextEnabled && !captureEnabled) { haveBaseline = false; forceRefresh = true; }
  captureEnabled = nextEnabled;
  live = doc["live"] | false;
  minUploadMs = constrain(doc["min_upload_ms"] | 1200, 400, 30000);
  refreshMs = constrain(doc["refresh_ms"] | 15000, 5000, 120000);
  diffThreshold = constrain(doc["diff_threshold"] | 0.035f, 0.005f, 0.5f);
  digitalWrite(STATUS_LED, captureEnabled ? LOW : HIGH);
}

bool requestServer(const char *path, camera_fb_t *frame = nullptr) {
  if (strlen(PEEKI_CA_CERT) == 0 || String(PEEKI_DEVICE_TOKEN).startsWith("REPLACE")) {
    Serial.println("[Setup] Configure device token and HTTPS CA roots first");
    return false;
  }
  WiFiClientSecure client;
  client.setCACert(PEEKI_CA_CERT);
  client.setTimeout(10);
  HTTPClient http;
  http.setConnectTimeout(8000); http.setTimeout(10000);
  if (!http.begin(client, String(PEEKI_SERVER_URL) + path)) return false;
  http.addHeader("Authorization", String("Bearer ") + PEEKI_DEVICE_TOKEN);
  int status;
  if (frame) {
    http.addHeader("Content-Type", "image/jpeg");
    http.addHeader("X-Boot-Id", bootId);
    http.addHeader("X-Frame-Sequence", String(sequence));
    time_t now = time(nullptr);
    if (now > 1700000000) {
      struct tm tm; gmtime_r(&now, &tm); char iso[30];
      strftime(iso, sizeof(iso), "%Y-%m-%dT%H:%M:%SZ", &tm);
      http.addHeader("X-Captured-At", iso);
    }
    status = http.POST(frame->buf, frame->len);
  } else {
    http.addHeader("Content-Type", "application/json");
    status = http.POST("{}");
  }
  if (status >= 200 && status < 300) applyConfig(http.getString());
  else Serial.printf("[Server] request failed: %d\n", status);
  http.end();
  return status >= 200 && status < 300;
}

bool makeThumbnail(camera_fb_t *fb) {
  if (fb->width != 640 || fb->height != 480) return false;
  if (!jpg2rgb565(fb->buf, fb->len, rgb565, JPG_SCALE_8X)) return false;
  for (int y = 0; y < 24; y++) for (int x = 0; x < 32; x++) {
    int p = ((y * 60 / 24) * 80 + x * 80 / 32) * 2;
    uint16_t color = (uint16_t(rgb565[p]) << 8) | rgb565[p + 1];
    int r = ((color >> 11) & 31) * 255 / 31;
    int g = ((color >> 5) & 63) * 255 / 63;
    int b = (color & 31) * 255 / 31;
    thumbnail[y * 32 + x] = (r * 30 + g * 59 + b * 11) / 100;
  }
  return true;
}

float changedFraction() {
  if (!haveBaseline) return 1.0;
  uint32_t delta = 0;
  for (size_t i = 0; i < sizeof(thumbnail); i++) delta += abs(int(thumbnail[i]) - int(baseline[i]));
  return float(delta) / (sizeof(thumbnail) * 255.0f);
}

void portalLogin() {
  if (strlen(PEEKI_PORTAL_BODY) == 0) return;
  lastPortal = millis();
  WiFiClientSecure portal;
  // Match the supplied MGuest bootstrap only. No Peeki credentials use this connection.
  portal.setInsecure();
  HTTPClient http; http.setConnectTimeout(8000); http.setTimeout(8000);
  if (!http.begin(portal, String("https://") + PEEKI_PORTAL_HOST + PEEKI_PORTAL_PATH)) return;
  http.addHeader("Content-Type", "application/x-www-form-urlencoded");
  int status = http.POST(PEEKI_PORTAL_BODY);
  Serial.printf("[WiFi] captive portal status: %d\n", status);
  http.end();
}

void connectWifi() {
  lastReconnect = millis();
  WiFi.disconnect(); WiFi.mode(WIFI_STA); WiFi.setSleep(false);
  WiFi.begin(PEEKI_WIFI_SSID, PEEKI_WIFI_PASSWORD);
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 15000) delay(100);
  if (WiFi.status() != WL_CONNECTED) { Serial.println("[WiFi] waiting for network"); return; }
  Serial.printf("[WiFi] connected, RSSI %d\n", WiFi.RSSI());
  portalLogin();
  configTime(0, 0, "pool.ntp.org", "time.google.com");
}

void setup() {
  Serial.begin(115200); delay(500);
  pinMode(FLASH_LED, OUTPUT); digitalWrite(FLASH_LED, LOW);
  pinMode(STATUS_LED, OUTPUT); digitalWrite(STATUS_LED, HIGH);
  snprintf(bootId, sizeof(bootId), "%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random());
  cameraReady = initCamera();
  connectWifi();
}

void loop() {
  uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    digitalWrite(STATUS_LED, HIGH);
    if (now - lastReconnect > 15000) connectWifi();
    delay(50); return;
  }
  if (int32_t(now - retryAt) < 0) { delay(20); return; }
  if (now - lastHeartbeat >= 5000) {
    lastHeartbeat = now;
    if (!requestServer("/api/device/heartbeat")) {
      failures++; retryAt = millis() + min(uint32_t(30000), uint32_t(1000 << min(failures, uint32_t(5))));
      if (failures >= 3 && now - lastPortal > 60000) portalLogin();
      return;
    }
    failures = 0;
  }
  if (!captureEnabled) {
    if (cameraReady) { esp_camera_deinit(); cameraReady = false; }
    digitalWrite(STATUS_LED, HIGH);
    delay(50); return;
  }
  if (!cameraReady) {
    esp_camera_deinit(); cameraReady = initCamera(); delay(1000); return;
  }
  if (now - lastCapture < 250 || now - lastUpload < minUploadMs) { delay(5); return; }
  lastCapture = now;
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) { delay(50); return; }
  sequence++;
  bool thumbOk = makeThumbnail(fb);
  float delta = thumbOk ? changedFraction() : 1.0;
  bool upload = live || forceRefresh || !haveBaseline || delta >= diffThreshold || now - lastUpload >= refreshMs;
  if (upload) {
    if (requestServer("/api/device/frames", fb)) {
      if (thumbOk) { memcpy(baseline, thumbnail, sizeof(baseline)); haveBaseline = true; }
      lastUpload = millis(); forceRefresh = false; failures = 0;
      Serial.printf("[Frame] %lu, %u bytes, delta %.3f\n", (unsigned long)sequence, (unsigned)fb->len, delta);
    } else {
      failures++; forceRefresh = true;
      retryAt = millis() + min(uint32_t(30000), uint32_t(1000 << min(failures, uint32_t(5))));
    }
  }
  esp_camera_fb_return(fb);
}
