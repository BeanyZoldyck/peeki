/* Peeki AI-Thinker: persistent authenticated WSS camera upload.
 * Dependencies: ArduinoJson 7, WebSockets 2.7.2; esp32:esp32:esp32cam.
 * Live preview targets 250 ms start-to-start; inference is separately server-gated.
 */
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>
#include <esp_camera.h>
#include <esp_timer.h>
#include <img_converters.h>
#include <time.h>
#include <sys/time.h>
#if __has_include("config.h")
#include "config.h"
#else
#include "config.example.h"
#endif

static const int STATUS_LED = 33;
static uint8_t rgb565[80 * 60 * 2], baseline[32 * 24], thumbnail[32 * 24];
static uint8_t *packet = nullptr;
static const size_t PACKET_SIZE = 256000;
static bool haveBaseline = false, cameraReady = false, captureEnabled = true;
static bool live = false, forceRefresh = true, socketReady = false;
static float diffThreshold = .035;
static uint32_t minUploadMs = 1200, refreshMs = 15000;
static uint32_t sequence = 0, lastUpload = 0, lastCapture = 0, lastHeartbeat = 0;
static uint32_t lastReconnect = 0, lastPortal = 0, disconnectedAt = 0;
static char bootId[20];
static String authHeaders, serverHost;
static WebSocketsClient socket;
static uint32_t torchOffAt = 0, lastTorch = 0;
static bool torchOn = false, haveFlashed = false;
static String lastFlashId;
static esp_timer_handle_t torchTimer = nullptr;

void torchTimeout(void *) { digitalWrite(4, LOW); }

void serviceTorch() {
  if (torchOn && int32_t(millis() - torchOffAt) >= 0) {
    digitalWrite(4, LOW); torchOn = false;
    Serial.println("[Torch] off");
  }
}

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
  bool ready = esp_camera_init(&c) == ESP_OK;
  Serial.printf("[Camera] %s\n", ready ? "VGA JPEG ready" : "initialization failed");
  return ready;
}

void applyConfig(uint8_t *payload, size_t length) {
  JsonDocument doc;
  if (deserializeJson(doc, payload, length)) return;
  if (doc["type"] == "flash") {
    String id = doc["command_id"] | "";
    if (!id.length() || id.length() > 64) return;
    uint32_t now = millis();
    const char *status = "started";
    double expires = doc["expires_at"] | 0.0;
    if (id == lastFlashId) status = "duplicate";
    else if (time(nullptr) < 1700000000 || expires <= double(time(nullptr))) status = "expired";
    else if (haveFlashed && now - lastTorch < 3000) status = "cooldown";
    else if (!torchTimer) status = "expired";
    else {
      uint32_t duration = constrain(doc["duration_ms"] | 300, 50, 500);
      esp_timer_stop(torchTimer);
      if (esp_timer_start_once(torchTimer, duration * 1000ULL) != ESP_OK) return;
      digitalWrite(4, HIGH); torchOn = true; torchOffAt = now + duration;
      lastTorch = now; haveFlashed = true;
      Serial.printf("[Torch] on %lu ms\n", (unsigned long)duration);
    }
    lastFlashId = id;
    Serial.printf("[Torch] command %s, clock %lld, expires %.0f\n", status, (long long)time(nullptr), expires);
    JsonDocument ack; ack["type"] = "flash_ack"; ack["command_id"] = id; ack["status"] = status;
    String body; serializeJson(ack, body); socket.sendTXT(body);
    return;
  }
  // Captive Wi-Fi can block NTP. Trusted WSS settings provide a clock fallback.
  double serverTime = doc["server_unix"] | 0.0;
  if (serverTime > 1700000000 && fabs(serverTime - double(time(nullptr))) > 5) {
    timeval tv = {}; tv.tv_sec = time_t(serverTime);
    tv.tv_usec = long((serverTime - double(tv.tv_sec)) * 1000000);
    settimeofday(&tv, nullptr);
  }
  bool nextEnabled = doc["camera_enabled"] | captureEnabled;
  if (nextEnabled && !captureEnabled) { haveBaseline = false; forceRefresh = true; }
  captureEnabled = nextEnabled; live = doc["live"] | false;
  minUploadMs = constrain(doc["min_upload_ms"] | 1200, 250, 30000);
  refreshMs = constrain(doc["refresh_ms"] | 15000, 5000, 120000);
  diffThreshold = constrain(doc["diff_threshold"] | .035f, .005f, .5f);
  digitalWrite(STATUS_LED, captureEnabled ? LOW : HIGH);
}

void socketEvent(WStype_t type, uint8_t *payload, size_t length) {
  if (type == WStype_CONNECTED) {
    socketReady = true; forceRefresh = true; haveBaseline = false;
    Serial.println("[WSS] camera connected");
  } else if (type == WStype_DISCONNECTED) {
    if (socketReady) disconnectedAt = millis();
    socketReady = false;
    Serial.println("[WSS] reconnecting");
  } else if (type == WStype_TEXT) applyConfig(payload, length);
}

bool makeThumbnail(camera_fb_t *fb) {
  if (fb->width != 640 || fb->height != 480 || !jpg2rgb565(fb->buf, fb->len, rgb565, JPG_SCALE_8X)) return false;
  for (int y = 0; y < 24; y++) for (int x = 0; x < 32; x++) {
    int p = ((y * 60 / 24) * 80 + x * 80 / 32) * 2;
    uint16_t color = (uint16_t(rgb565[p]) << 8) | rgb565[p + 1];
    int r = ((color >> 11) & 31) * 255 / 31, g = ((color >> 5) & 63) * 255 / 63, b = (color & 31) * 255 / 31;
    thumbnail[y * 32 + x] = (r * 30 + g * 59 + b * 11) / 100;
  }
  return true;
}

float changedFraction() {
  if (!haveBaseline) return 1;
  uint32_t delta = 0;
  for (size_t i = 0; i < sizeof(thumbnail); i++) delta += abs(int(thumbnail[i]) - int(baseline[i]));
  return float(delta) / (sizeof(thumbnail) * 255.0f);
}

void portalLogin() {
  if (!strlen(PEEKI_PORTAL_BODY)) return;
  lastPortal = millis();
  WiFiClientSecure portal;
  // Only the supplied captive-portal bootstrap; Peeki uploads always validate TLS.
  portal.setInsecure();
  HTTPClient http; http.setConnectTimeout(8000); http.setTimeout(8000);
  if (!http.begin(portal, String("https://") + PEEKI_PORTAL_HOST + PEEKI_PORTAL_PATH)) return;
  http.addHeader("Content-Type", "application/x-www-form-urlencoded");
  Serial.printf("[WiFi] captive portal status: %d\n", http.POST(PEEKI_PORTAL_BODY));
  http.end();
}

void connectWifi() {
  lastReconnect = millis();
  WiFi.disconnect(); WiFi.mode(WIFI_STA); WiFi.setSleep(false);
  WiFi.begin(PEEKI_WIFI_SSID, PEEKI_WIFI_PASSWORD);
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 15000) delay(100);
  if (WiFi.status() != WL_CONNECTED) return;
  Serial.printf("[WiFi] connected, RSSI %d\n", WiFi.RSSI());
  portalLogin(); configTime(0, 0, "pool.ntp.org", "time.google.com");
}

void setup() {
  Serial.begin(115200); delay(500);
  pinMode(4, OUTPUT); digitalWrite(4, LOW);
  esp_timer_create_args_t timerArgs = {};
  timerArgs.callback = torchTimeout; timerArgs.name = "torch-off";
  esp_timer_create(&timerArgs, &torchTimer);
  pinMode(STATUS_LED, OUTPUT); digitalWrite(STATUS_LED, HIGH);
  snprintf(bootId, sizeof(bootId), "%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random());
  packet = (uint8_t *)ps_malloc(PACKET_SIZE);
  cameraReady = initCamera(); connectWifi();
  serverHost = String(PEEKI_SERVER_URL).substring(8);
  int slash = serverHost.indexOf('/'); if (slash >= 0) serverHost = serverHost.substring(0, slash);
  authHeaders = String("Authorization: Bearer ") + PEEKI_DEVICE_TOKEN + "\r\nX-Boot-Id: " + bootId;
  socket.beginSslWithCA(serverHost.c_str(), 443, "/api/device/socket", PEEKI_CA_CERT, "");
  socket.setExtraHeaders(authHeaders.c_str()); socket.onEvent(socketEvent);
  socket.setReconnectInterval(3000); socket.enableHeartbeat(15000, 5000, 2);
}

void loop() {
  serviceTorch();
  uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    if (now - lastReconnect > 15000) connectWifi();
    delay(5); return;
  }
  socket.loop();
  if (!socketReady) {
    if (now - disconnectedAt > 60000 && now - lastPortal > 60000) portalLogin();
    delay(5); return;
  }
  // Text heartbeat/config polling continues while the camera is idle or disabled.
  if (now - lastHeartbeat >= 2000 && now - lastUpload >= 2000) {
    socket.sendTXT("heartbeat"); lastHeartbeat = now;
  }
  if (!captureEnabled) {
    if (cameraReady) { esp_camera_deinit(); cameraReady = false; }
    delay(5); return;
  }
  if (!cameraReady) { cameraReady = initCamera(); delay(200); return; }
  if (!packet || now - lastCapture < (live ? 250 : minUploadMs)) { delay(1); return; }
  lastCapture = now;
  camera_fb_t *fb = esp_camera_fb_get();
  if (!fb) return;
  bool thumbOk = !live && makeThumbnail(fb);
  float delta = live ? 0 : thumbOk ? changedFraction() : 1;
  if (live || forceRefresh || !haveBaseline || delta >= diffThreshold || now - lastUpload >= refreshMs) {
    if (fb->len + 12 <= PACKET_SIZE) {
      uint32_t prefix[3] = {uint32_t(fb->len), ++sequence, uint32_t(time(nullptr))};
      memcpy(packet, prefix, 12); memcpy(packet + 12, fb->buf, fb->len);
      if (socket.sendBIN(packet, fb->len + 12)) {
        lastUpload = millis(); forceRefresh = false;
        if (thumbOk) { memcpy(baseline, thumbnail, sizeof(baseline)); haveBaseline = true; }
        else haveBaseline = false;
        if (sequence % 16 == 0) Serial.printf("[Frame] %lu, %u bytes, send %lu ms\n", (unsigned long)sequence, (unsigned)fb->len, (unsigned long)(millis() - now));
      }
    }
  }
  esp_camera_fb_return(fb);
}
