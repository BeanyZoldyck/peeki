/* Peeki AI-Thinker: persistent authenticated WSS camera upload.
 * Dependencies: ArduinoJson 7, WebSockets 2.7.2, MFRC522 1.4; esp32:esp32:esp32cam.
 * Live preview targets 250 ms start-to-start; inference is separately server-gated.
 *
 * Optional sensors on the free SD-card pins (the SD slot is unused):
 *   RC522 RFID (3.3 V only): SCK 14, MISO 13, MOSI 12, SDA/SS 15, RST to 3.3 V.
 *   HC-SR04 ultrasonic: TRIG 2, ECHO 3 (U0RXD; serial logging still works).
 *     A 5 V HC-SR04 needs a divider on ECHO, e.g. 1 kΩ in series and 2 kΩ to GND.
 * Each sensor is detected at runtime, so an unwired board behaves as before.
 *
 * Links: on the owner's laptop hotspot (gateway PEEKI_LOCAL_HOST) the board talks to
 * the server directly over the LAN with a pinned TLS certificate, so frames never
 * hairpin through the laptop's uplink and Cloudflare. Anywhere else, or if the
 * local server does not answer, it uses peeki.tech. A silent link is dropped after
 * 12 s, a stalled loop reboots after 60 s, and 3 min without a server reboots.
 */
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <esp_wifi.h>
#include <esp_event.h>
#include <HTTPClient.h>
#include <WebSocketsClient.h>
#include <ArduinoJson.h>
#include <esp_camera.h>
#include <esp_timer.h>
#include <esp_task_wdt.h>
#include <img_converters.h>
#include <time.h>
#include <sys/time.h>
#if __has_include("config.h")
#include "config.h"
#else
#include "config.example.h"
#endif
#ifndef PEEKI_SENSORS
#define PEEKI_SENSORS 1
#endif
#if PEEKI_SENSORS
#include <SPI.h>
#include <MFRC522.h>
static const int RFID_SCK = 14, RFID_MISO = 13, RFID_MOSI = 12, RFID_SS = 15;
static const int SONAR_TRIG = 2, SONAR_ECHO = 3;
static MFRC522 rfid(RFID_SS, MFRC522::UNUSED_PIN);
static bool rfidReady = false, sonarSeen = false, isNear = false;
static uint8_t nearVotes = 0, farVotes = 0;
static uint32_t lastSonar = 0, lastRfidPoll = 0, lastTap = 0;
static float nearCm = 80;
static String lastTapUid;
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
// One client per link: re-pointing a single client leaks its failed TLS session.
static WebSocketsClient cloudSocket, localSocket;
static WebSocketsClient *socket = &cloudSocket;
static bool onLocal = false;
static uint32_t linkSince = 0, lastServerMessage = 0, lostSince = 0, lastLocalProbe = 0;
static bool vflip = false, hmirror = false;
static uint32_t torchOffAt = 0, lastTorch = 0;
static bool torchOn = false, haveFlashed = false;
static String lastFlashId;
static esp_timer_handle_t torchTimer = nullptr;
static volatile int lastDiscReason = 0;

void wifiEvent(void *, esp_event_base_t base, int32_t id, void *data) {
  if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
    lastDiscReason = ((wifi_event_sta_disconnected_t *)data)->reason;
    Serial.printf("[WiFi] disconnected reason %d\n", lastDiscReason);
  } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_CONNECTED) {
    Serial.println("[WiFi] associated");
  } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
    Serial.printf("[WiFi] got IP %s\n", WiFi.localIP().toString().c_str());
  }
}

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
  if (ready) applyOrientation();
  return ready;
}

// Orientation comes from the server, so a re-mounted camera needs no reflash.
void applyOrientation() {
  sensor_t *s = esp_camera_sensor_get();
  if (!s) return;
  s->set_vflip(s, vflip); s->set_hmirror(s, hmirror);
  haveBaseline = false; forceRefresh = true;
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
    String body; serializeJson(ack, body); socket->sendTXT(body);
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
  bool nextVflip = doc["vflip"] | vflip, nextMirror = doc["hmirror"] | hmirror;
  if (nextVflip != vflip || nextMirror != hmirror) {
    vflip = nextVflip; hmirror = nextMirror;
    if (cameraReady) applyOrientation();
  }
#if PEEKI_SENSORS
  nearCm = constrain(doc["near_cm"] | 80.0f, 10.0f, 300.0f);
#endif
  digitalWrite(STATUS_LED, captureEnabled ? LOW : HIGH);
}

#if PEEKI_SENSORS
void sendEvent(JsonDocument &doc) {
  String body; serializeJson(doc, body); socket->sendTXT(body);
}

void sendHello() {
  JsonDocument doc; doc["type"] = "hello"; doc["rfid"] = rfidReady; doc["sonar"] = sonarSeen;
  doc["link"] = onLocal ? "local" : "cloud";
  sendEvent(doc);
}

void initSensors() {
  SPI.begin(RFID_SCK, RFID_MISO, RFID_MOSI, RFID_SS);
  rfid.PCD_Init();
  byte version = rfid.PCD_ReadRegister(MFRC522::VersionReg);
  rfidReady = version != 0x00 && version != 0xFF;
  Serial.printf("[RFID] %s (version 0x%02x)\n", rfidReady ? "ready" : "not found", version);
  pinMode(SONAR_TRIG, OUTPUT); digitalWrite(SONAR_TRIG, LOW);
  pinMode(SONAR_ECHO, INPUT);
}

float readDistance() {
  digitalWrite(SONAR_TRIG, HIGH); delayMicroseconds(10); digitalWrite(SONAR_TRIG, LOW);
  unsigned long echo = pulseIn(SONAR_ECHO, HIGH, 25000);  // ~4 m round trip at most.
  return echo ? echo / 58.0f : -1;
}

void blinkStatus() {
  for (int i = 0; i < 2; i++) {
    digitalWrite(STATUS_LED, !digitalRead(STATUS_LED)); delay(70);
    digitalWrite(STATUS_LED, !digitalRead(STATUS_LED)); delay(70);
  }
}

void serviceSensors(uint32_t now) {
  if (rfidReady && now - lastRfidPoll >= 150) {
    lastRfidPoll = now;
    if (rfid.PICC_IsNewCardPresent() && rfid.PICC_ReadCardSerial()) {
      char uid[2 * 10 + 1] = "";
      for (byte i = 0; i < rfid.uid.size && i < 10; i++) sprintf(uid + 2 * i, "%02X", rfid.uid.uidByte[i]);
      rfid.PICC_HaltA();
      // A card resting on the reader re-reads constantly; one tap per card per 3 s.
      if (lastTapUid != uid || now - lastTap > 3000) {
        JsonDocument doc; doc["type"] = "rfid"; doc["uid"] = uid; sendEvent(doc);
        Serial.printf("[RFID] tap %s\n", uid);
        blinkStatus();
      }
      lastTap = now; lastTapUid = uid;
    }
  }
  // Distance is only measured while the camera is allowed to watch.
  if (!captureEnabled || now - lastSonar < 200) return;
  lastSonar = now;
  float cm = readDistance();
  if (cm < 2 || cm > 400) return;
  if (!sonarSeen) { sonarSeen = true; sendHello(); }
  // Two agreeing readings and a 25% hysteresis band filter echo noise.
  bool closer = cm < nearCm, farther = cm > nearCm * 1.25f;
  nearVotes = closer ? nearVotes + 1 : 0;
  farVotes = farther ? farVotes + 1 : 0;
  if ((!isNear && nearVotes >= 2) || (isNear && farVotes >= 2)) {
    isNear = !isNear;
    if (isNear) forceRefresh = true;  // Upload a fresh frame right away.
    JsonDocument doc; doc["type"] = "proximity"; doc["near"] = isNear; doc["distance_cm"] = cm;
    sendEvent(doc);
    Serial.printf("[Sonar] %s at %.0f cm\n", isNear ? "near" : "clear", cm);
  }
}
#endif

void socketEvent(WStype_t type, uint8_t *payload, size_t length) {
  if (type == WStype_CONNECTED) {
    socketReady = true; forceRefresh = true; haveBaseline = false;
    lastServerMessage = millis();
    Serial.printf("[WSS] camera connected via %s\n", onLocal ? "local hotspot server" : "peeki.tech");
#if PEEKI_SENSORS
    sendHello();
#endif
  } else if (type == WStype_DISCONNECTED) {
    if (socketReady) { disconnectedAt = lostSince = millis(); Serial.println("[WSS] reconnecting"); }
    socketReady = false;
  } else if (type == WStype_TEXT) {
    lastServerMessage = millis();
    applyConfig(payload, length);
  }
}

bool localEligible() {
#ifdef PEEKI_LOCAL_HOST
  return WiFi.gatewayIP().toString() == PEEKI_LOCAL_HOST;
#else
  return false;
#endif
}

void useLink(bool local) {
  socket->disconnect();
  socketReady = false;
  onLocal = local; socket = local ? &localSocket : &cloudSocket;
  linkSince = lastLocalProbe = millis();
  Serial.printf("[WSS] trying %s\n", local ? "local hotspot server" : "peeki.tech");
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
  // Record the attempt first: returning early used to retry (and log) every loop pass.
  lastPortal = millis();
  if (!strlen(PEEKI_PORTAL_BODY)) return;
  WiFiClientSecure portal;
  // Only the supplied captive-portal bootstrap; Peeki uploads always validate TLS.
  portal.setInsecure();
  portal.setTimeout(8000);
  portal.setHandshakeTimeout(8);
  HTTPClient http; http.setConnectTimeout(8000); http.setTimeout(8000);
  String url = String("https://") + PEEKI_PORTAL_HOST + PEEKI_PORTAL_PATH;
  Serial.printf("[Portal] POST %s\n", url.c_str());
  if (!http.begin(portal, url)) { Serial.println("[Portal] begin failed"); return; }
  http.addHeader("Content-Type", "application/x-www-form-urlencoded");
  int code = http.POST(PEEKI_PORTAL_BODY);
  http.end();
  Serial.printf("[Portal] status %d\n", code);
}

void connectWifi() {
  lastReconnect = millis();
  WiFi.persistent(false);
  WiFi.disconnect(true, true);
  delay(100);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(true);
  // MGuest is OWE-TM: it advertises an open BSS alongside the hidden OWE one, so
  // pin threshold OPEN and let the all-channel scan find the strongest match.
  WiFi.begin(PEEKI_WIFI_SSID, strlen(PEEKI_WIFI_PASSWORD) ? PEEKI_WIFI_PASSWORD : nullptr,
             0, nullptr, false);
  wifi_config_t conf = {};
  if (esp_wifi_get_config(WIFI_IF_STA, &conf) == ESP_OK) {
    conf.sta.threshold.authmode = WIFI_AUTH_OPEN;
    conf.sta.threshold.rssi = -127;
    conf.sta.pmf_cfg.capable = true;
    conf.sta.pmf_cfg.required = false;
    conf.sta.scan_method = WIFI_ALL_CHANNEL_SCAN;
    esp_wifi_set_config(WIFI_IF_STA, &conf);
  }
  esp_wifi_connect();
  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 20000) { esp_task_wdt_reset(); delay(100); }
  if (WiFi.status() != WL_CONNECTED) {
    Serial.printf("[WiFi] connect failed status %d reason %d\n", (int)WiFi.status(), lastDiscReason);
    return;
  }
  Serial.printf("[WiFi] connected %s via %s rssi %d ch %d\n", WiFi.localIP().toString().c_str(),
                WiFi.gatewayIP().toString().c_str(), WiFi.RSSI(), WiFi.channel());
  configTime(0, 0, "pool.ntp.org", "time.google.com");
  lostSince = millis();  // The 3 min reboot clock counts only time with Wi-Fi up.
  useLink(localEligible());
}

void setup() {
  Serial.begin(115200); delay(500);
  // Any blocking call (TLS can wait 120 s) longer than a minute reboots the board.
  esp_task_wdt_config_t wdt = {};
  wdt.timeout_ms = 60000; wdt.idle_core_mask = 0; wdt.trigger_panic = true;
  if (esp_task_wdt_reconfigure(&wdt) != ESP_OK) esp_task_wdt_init(&wdt);
  esp_task_wdt_add(nullptr);
  esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, &wifiEvent, nullptr);
  esp_event_handler_register(IP_EVENT, ESP_EVENT_ANY_ID, &wifiEvent, nullptr);
  pinMode(4, OUTPUT); digitalWrite(4, LOW);
  esp_timer_create_args_t timerArgs = {};
  timerArgs.callback = torchTimeout; timerArgs.name = "torch-off";
  esp_timer_create(&timerArgs, &torchTimer);
  pinMode(STATUS_LED, OUTPUT); digitalWrite(STATUS_LED, HIGH);
  snprintf(bootId, sizeof(bootId), "%08lx%08lx", (unsigned long)esp_random(), (unsigned long)esp_random());
  packet = (uint8_t *)ps_malloc(PACKET_SIZE);
  cameraReady = initCamera();
#if PEEKI_SENSORS
  initSensors();
#endif
  connectWifi();
  serverHost = String(PEEKI_SERVER_URL).substring(8);
  int slash = serverHost.indexOf('/'); if (slash >= 0) serverHost = serverHost.substring(0, slash);
  authHeaders = String("Authorization: Bearer ") + PEEKI_DEVICE_TOKEN + "\r\nX-Boot-Id: " + bootId;
  cloudSocket.beginSslWithCA(serverHost.c_str(), 443, "/api/device/socket", PEEKI_CA_CERT, "");
#ifdef PEEKI_LOCAL_HOST
  localSocket.beginSslWithCA(PEEKI_LOCAL_HOST, PEEKI_LOCAL_PORT, "/api/device/socket", PEEKI_LOCAL_CA, "");
#endif
  for (WebSocketsClient *client : {&cloudSocket, &localSocket}) {
    client->setExtraHeaders(authHeaders.c_str()); client->onEvent(socketEvent);
    client->setReconnectInterval(3000); client->enableHeartbeat(15000, 5000, 2);
  }
  lostSince = millis();
}

void loop() {
  esp_task_wdt_reset();
  serviceTorch();
  uint32_t now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    if (now - lastReconnect > 15000) connectWifi();
    delay(5); return;
  }
  socket->loop();
  // Callbacks inside loop() stamp millis(); an older `now` would underflow below.
  now = millis();
  if (!socketReady) {
    if (now - lastPortal > 20000) portalLogin();
    // Alternate links while the current one fails; peeki.tech is the only link off the hotspot.
    if (now - linkSince > 15000) useLink(!onLocal && localEligible());
    if (now - lostSince > 180000) {
      Serial.println("[WSS] no server for 3 min; rebooting");
      delay(100); ESP.restart();
    }
    delay(5); return;
  }
  // The server answers every heartbeat and frame; silence means a half-open link.
  if (now - lastServerMessage > 12000) {
    Serial.println("[WSS] server silent for 12 s; reconnecting");
    socket->disconnect();
    delay(5); return;
  }
#ifdef PEEKI_LOCAL_HOST
  // A fallback to peeki.tech is temporary: every 2 min, check whether the hotspot server is back.
  if (!onLocal && localEligible() && now - lastLocalProbe > 120000) {
    lastLocalProbe = now;
    WiFiClient probe;
    if (probe.connect(PEEKI_LOCAL_HOST, PEEKI_LOCAL_PORT, 1000)) {
      probe.stop();
      Serial.println("[WSS] hotspot server is back");
      useLink(true);
      delay(5); return;
    }
  }
#endif
  // Text heartbeat/config polling continues while the camera is idle or disabled.
  if (now - lastHeartbeat >= 2000 && now - lastUpload >= 2000) {
    socket->sendTXT("heartbeat"); lastHeartbeat = now;
  }
#if PEEKI_SENSORS
  // RFID still works while paused: the privacy card must be able to wake Peeki.
  serviceSensors(now);
#endif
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
      if (socket->sendBIN(packet, fb->len + 12)) {
        lastUpload = millis(); forceRefresh = false;
        if (thumbOk) { memcpy(baseline, thumbnail, sizeof(baseline)); haveBaseline = true; }
        else haveBaseline = false;
        if (sequence % 16 == 0) Serial.printf("[Frame] %lu, %u bytes, send %lu ms\n", (unsigned long)sequence, (unsigned)fb->len, (unsigned long)(millis() - now));
      }
    }
  }
  esp_camera_fb_return(fb);
}
