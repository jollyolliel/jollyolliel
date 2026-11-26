// Jarvis ESP32 firmware - push-to-talk voice terminal for jarvisd.
//
//   hold button .... record, release -> POST /v1/voice -> play the spoken reply
//   double-tap ..... approve the newest "new feature" request   (POST /v1/approvals/accept)
//   idle ........... poll /v1/events every few seconds; speaks reminders & finished jobs
//   serial console . type a line + Enter to chat as text (works with no audio hardware);
//                    "/approve" approves a pending feature.
//
// The brain (Claude Code, memory, tools) lives on the server; this is just ears, a mouth and a button.
// Audio on the wire is raw PCM: signed 16-bit little-endian, 16 kHz, mono.

#include <Arduino.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <WiFiClientSecure.h>
#include <ArduinoJson.h>
#include <driver/i2s.h>

#include "config.h"

#ifndef MAX_RECORD_SECONDS
#define MAX_RECORD_SECONDS 10
#endif
#ifdef MAX_RECORD_SECONDS_OVERRIDE
#undef MAX_RECORD_SECONDS
#define MAX_RECORD_SECONDS MAX_RECORD_SECONDS_OVERRIDE
#endif

static const int SAMPLE_RATE = 16000;
static const i2s_port_t MIC_PORT = I2S_NUM_0;
static const i2s_port_t SPK_PORT = I2S_NUM_1;
static const uint32_t HOLD_MS = 300;          // press longer than this = talk
static const uint32_t DOUBLE_TAP_MS = 600;    // two short taps within this = approve
static const uint32_t POLL_MS = 5000;

static int16_t *recBuf = nullptr;
static size_t recCapSamples = 0;
static uint32_t lastPoll = 0;
static bool warnedInsecure = false;

// ---------------------------------------------------------------- helpers
static void led(bool on) {
#if PIN_LED >= 0
  digitalWrite(PIN_LED, on ? HIGH : LOW);
#else
  (void)on;
#endif
}

static String urlDecode(const String &s) {
  String out;
  out.reserve(s.length());
  for (size_t i = 0; i < s.length(); i++) {
    char c = s[i];
    if (c == '%' && i + 2 < s.length() + 0 && isxdigit(s[i + 1]) && isxdigit(s[i + 2])) {
      out += (char)strtol(s.substring(i + 1, i + 3).c_str(), nullptr, 16);
      i += 2;
    } else if (c == '+') {
      out += ' ';
    } else {
      out += c;
    }
  }
  return out;
}

static void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("WiFi: connecting to %s ", WIFI_SSID);
  uint32_t t0 = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - t0 < 20000) {
    delay(300);
    Serial.print('.');
  }
  if (WiFi.status() == WL_CONNECTED)
    Serial.printf(" ok, ip %s\n", WiFi.localIP().toString().c_str());
  else
    Serial.println(" FAILED (will retry)");
}

// One HTTP connection to jarvisd (plain or TLS, picked from JARVIS_URL).
struct Conn {
  WiFiClient plain;
  WiFiClientSecure tls;
  HTTPClient http;

  bool begin(const String &path, uint32_t timeoutMs = 15000) {
    String url = String(JARVIS_URL) + path;
    bool ok;
    if (url.startsWith("https://")) {
#if defined(JARVIS_CA_CERT)
      tls.setCACert(JARVIS_CA_CERT);
#elif defined(JARVIS_TLS_INSECURE)
      tls.setInsecure();
      if (!warnedInsecure) { Serial.println("WARN: TLS certificate NOT verified"); warnedInsecure = true; }
#else
      Serial.println("https:// JARVIS_URL needs JARVIS_CA_CERT or JARVIS_TLS_INSECURE in config.h");
      return false;
#endif
      ok = http.begin(tls, url);
    } else {
      ok = http.begin(plain, url);
    }
    if (!ok) return false;
    http.setTimeout(timeoutMs);
    http.addHeader("Authorization", String("Bearer ") + JARVIS_TOKEN);
    return true;
  }
};

// ---------------------------------------------------------------- audio
#if AUDIO_ENABLED
static void i2sInit() {
  // Microphone (INMP441): 24-bit sample left-aligned in a 32-bit slot, left channel.
  i2s_config_t mic = {};
  mic.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
  mic.sample_rate = SAMPLE_RATE;
  mic.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
  mic.channel_format = I2S_CHANNEL_FMT_ONLY_LEFT;
  mic.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  mic.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
  mic.dma_buf_count = 8;
  mic.dma_buf_len = 256;
  i2s_driver_install(MIC_PORT, &mic, 0, NULL);
  i2s_pin_config_t micPins = {};
  micPins.mck_io_num = I2S_PIN_NO_CHANGE;
  micPins.bck_io_num = PIN_MIC_BCLK;
  micPins.ws_io_num = PIN_MIC_WS;
  micPins.data_out_num = I2S_PIN_NO_CHANGE;
  micPins.data_in_num = PIN_MIC_DIN;
  i2s_set_pin(MIC_PORT, &micPins);

  // Speaker (MAX98357A): 16-bit stereo frames (we duplicate the mono samples).
  i2s_config_t spk = {};
  spk.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_TX);
  spk.sample_rate = SAMPLE_RATE;
  spk.bits_per_sample = I2S_BITS_PER_SAMPLE_16BIT;
  spk.channel_format = I2S_CHANNEL_FMT_RIGHT_LEFT;
  spk.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  spk.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
  spk.dma_buf_count = 8;
  spk.dma_buf_len = 256;
  spk.tx_desc_auto_clear = true;
  i2s_driver_install(SPK_PORT, &spk, 0, NULL);
  i2s_pin_config_t spkPins = {};
  spkPins.mck_io_num = I2S_PIN_NO_CHANGE;
  spkPins.bck_io_num = PIN_SPK_BCLK;
  spkPins.ws_io_num = PIN_SPK_LRC;
  spkPins.data_out_num = PIN_SPK_DIN;
  spkPins.data_in_num = I2S_PIN_NO_CHANGE;
  i2s_set_pin(SPK_PORT, &spkPins);

  // Recording buffer: PSRAM if present, else a smaller heap buffer.
  recCapSamples = (size_t)SAMPLE_RATE * MAX_RECORD_SECONDS;
  recBuf = (int16_t *)ps_malloc(recCapSamples * sizeof(int16_t));
  while (!recBuf && recCapSamples > SAMPLE_RATE) {
    recCapSamples /= 2;
    recBuf = (int16_t *)malloc(recCapSamples * sizeof(int16_t));
  }
  Serial.printf("audio: record buffer %u s (%s)\n", (unsigned)(recCapSamples / SAMPLE_RATE),
                psramFound() ? "psram" : "heap");
}

// Record while the button is held (or until the buffer is full). Returns samples recorded.
static size_t recordWhileHeld() {
  if (!recBuf) return 0;
  int32_t raw[256];
  size_t bytesRead = 0;
  for (int i = 0; i < 3; i++) i2s_read(MIC_PORT, raw, sizeof(raw), &bytesRead, 20);  // drop stale DMA data
  size_t n = 0;
  while (digitalRead(PIN_BUTTON) == LOW && n < recCapSamples) {
    i2s_read(MIC_PORT, raw, sizeof(raw), &bytesRead, 100);
    size_t got = bytesRead / sizeof(int32_t);
    for (size_t i = 0; i < got && n < recCapSamples; i++) {
      int32_t v = raw[i] >> MIC_SHIFT;
      if (v > 32767) v = 32767;
      if (v < -32768) v = -32768;
      recBuf[n++] = (int16_t)v;
    }
  }
  return n;
}

// Play `len` bytes of PCM from a stream as they arrive (len < 0 = until the connection closes).
static void playStream(Stream *s, int len) {
  uint8_t in[1024];
  int16_t stereo[1024];  // 512 mono samples -> 1024 interleaved
  int remaining = len;
  uint32_t lastData = millis();
  uint8_t carry = 0;
  bool haveCarry = false;
  while ((remaining > 0 || len < 0) && millis() - lastData < 8000) {
    int avail = s->available();
    if (avail <= 0) { delay(2); continue; }
    int want = min(avail, (int)sizeof(in) - (haveCarry ? 1 : 0));
    if (len >= 0) want = min(want, remaining);
    int off = haveCarry ? 1 : 0;
    if (haveCarry) in[0] = carry;
    int got = s->readBytes(in + off, want);
    if (got <= 0) continue;
    lastData = millis();
    if (len >= 0) remaining -= got;
    int total = got + off;
    int samples = total / 2;
    haveCarry = (total & 1);
    if (haveCarry) carry = in[total - 1];
    for (int i = 0; i < samples; i++) {
      int16_t v = (int16_t)(in[2 * i] | (in[2 * i + 1] << 8));
      stereo[2 * i] = v;
      stereo[2 * i + 1] = v;
    }
    size_t written = 0;
    i2s_write(SPK_PORT, stereo, samples * 4, &written, portMAX_DELAY);
  }
  i2s_zero_dma_buffer(SPK_PORT);
}
#else
static void i2sInit() {}
static size_t recordWhileHeld() { return 0; }
static void playStream(Stream *, int) {}
#endif

// ---------------------------------------------------------------- server calls
// Handle a response that carries audio + X-Jarvis-* headers. Returns the HTTP status.
static int handleAudioResponse(HTTPClient &http, int code) {
  if (code != 200) {
    Serial.printf("server said %d: %s\n", code, http.getString().c_str());
    return code;
  }
  String status = http.header("X-Jarvis-Status");
  String transcript = urlDecode(http.header("X-Jarvis-Transcript"));
  String text = urlDecode(http.header("X-Jarvis-Text"));
  if (transcript.length()) Serial.printf("you:    %s\n", transcript.c_str());
  if (text.length()) Serial.printf("jarvis: %s\n", text.c_str());
  int len = http.getSize();
  if (len != 0) playStream(http.getStreamPtr(), len);
  return code;
}

static const char *kAudioHeaders[] = {"X-Jarvis-Status", "X-Jarvis-Text", "X-Jarvis-Transcript"};

static void sendVoice(size_t samples) {
  if (samples < SAMPLE_RATE / 5) { Serial.println("(too short, ignored)"); return; }
  Serial.printf("sending %.1fs of audio...\n", (float)samples / SAMPLE_RATE);
  led(true);
  Conn c;
  if (c.begin("/v1/voice", 120000)) {
    c.http.collectHeaders(kAudioHeaders, 3);
    c.http.addHeader("Content-Type", "audio/L16;rate=16000");
    int code = c.http.POST((uint8_t *)recBuf, samples * sizeof(int16_t));
    if (code > 0) handleAudioResponse(c.http, code);
    else Serial.printf("request failed: %s\n", HTTPClient::errorToString(code).c_str());
    c.http.end();
  }
  led(false);
}

static void approvePending() {
  Conn c;
  if (!c.begin("/v1/approvals/accept?audio=1", 30000)) return;
  c.http.collectHeaders(kAudioHeaders, 3);
  c.http.addHeader("Content-Type", "application/json");
  int code = c.http.POST("{}");
  if (code > 0) {
    if (code == 200 || code == 409) {
      // 200 = audio confirmation; 409 = JSON error (nothing pending)
      if (code == 200) handleAudioResponse(c.http, code);
      else Serial.println("nothing is waiting for approval");
    } else {
      Serial.printf("approve failed: %d\n", code);
    }
  }
  c.http.end();
}

static void askText(const String &line) {
  Conn c;
  if (!c.begin("/v1/ask", 120000)) return;
  c.http.addHeader("Content-Type", "application/json");
  JsonDocument req;
  req["text"] = line;
  req["channel"] = "text";
  String body;
  serializeJson(req, body);
  int code = c.http.POST(body);
  if (code == 200) {
    JsonDocument res;
    if (!deserializeJson(res, c.http.getString())) {
      Serial.printf("jarvis: %s\n", res["reply"].as<const char *>());
      for (JsonVariant l : res["links"].as<JsonArray>()) Serial.printf("  link: %s\n", l.as<const char *>());
    }
  } else {
    Serial.printf("ask failed: %d %s\n", code, code > 0 ? c.http.getString().c_str() : "");
  }
  c.http.end();
}

static void pollEvents() {
  Conn c;
  if (!c.begin("/v1/events?client=esp32", 8000)) return;
  int code = c.http.GET();
  if (code != 200) { c.http.end(); return; }
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, c.http.getString());
  c.http.end();
  if (err) return;
  int approvals = doc["approvals"] | 0;
  if (approvals > 0) Serial.printf("(%d feature request(s) waiting - double-tap the button to approve)\n", approvals);
  for (JsonObject ev : doc["events"].as<JsonArray>()) {
    int id = ev["id"] | 0;
    Serial.printf("[event %d] %s\n", id, ev["text"].as<const char *>());
#if AUDIO_ENABLED
    Conn a;
    if (a.begin(String("/v1/events/") + id + "/audio", 60000)) {
      a.http.collectHeaders(kAudioHeaders, 3);
      int ac = a.http.GET();
      if (ac > 0) handleAudioResponse(a.http, ac);
      a.http.end();
    }
#endif
  }
}

// ---------------------------------------------------------------- setup / loop
void setup() {
  Serial.begin(115200);
  delay(300);
  Serial.println("\nJarvis ESP32 starting");
  pinMode(PIN_BUTTON, INPUT_PULLUP);
#if PIN_LED >= 0
  pinMode(PIN_LED, OUTPUT);
#endif
  if (AUDIO_ENABLED) i2sInit();
  connectWiFi();
  Serial.println(AUDIO_ENABLED ? "ready: hold the button to talk, or type here" : "ready: type here (audio disabled)");
}

void loop() {
  static bool wasDown = false;
  static uint32_t downAt = 0, lastTapAt = 0;
  static int taps = 0;
  static String line;

  if (WiFi.status() != WL_CONNECTED) { connectWiFi(); delay(500); return; }

  // --- button: hold = talk, double-tap = approve
  bool down = digitalRead(PIN_BUTTON) == LOW;
  if (down && !wasDown) downAt = millis();
  if (down && AUDIO_ENABLED && millis() - downAt > HOLD_MS) {
    led(true);
    size_t n = recordWhileHeld();
    led(false);
    taps = 0;
    wasDown = false;
    sendVoice(n);
    lastPoll = millis();
    return;
  }
  if (!down && wasDown && millis() - downAt > 30 && millis() - downAt <= HOLD_MS) {  // a short tap (debounced)
    taps++;
    lastTapAt = millis();
  }
  wasDown = down;
  if (taps >= 2) {
    taps = 0;
    approvePending();
  } else if (taps == 1 && millis() - lastTapAt > DOUBLE_TAP_MS) {
    taps = 0;  // a lone tap does nothing
  }

  // --- serial console
  while (Serial.available()) {
    char ch = (char)Serial.read();
    if (ch == '\n' || ch == '\r') {
      line.trim();
      if (line == "/approve") approvePending();
      else if (line.length()) askText(line);
      line = "";
    } else if (line.length() < 400) {
      line += ch;
    }
  }

  // --- announcements
  if (!down && millis() - lastPoll > POLL_MS) {
    lastPoll = millis();
    pollEvents();
  }
  delay(5);
}
