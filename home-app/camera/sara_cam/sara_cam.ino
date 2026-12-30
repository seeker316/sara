// SARA pantry camera for the AI Thinker ESP32-CAM.
//   GET  /capture        a fresh 1600x1200 JPEG photo
//   GET  /status         signal strength, uptime, light and software version
//   POST /light?on=1     bright LED on (0 = off); it goes off by itself when unused
//   GET  /log?from=0     recent log text; the X-Log-Next header is the next "from"
//   POST /wifi           save a second Wi-Fi: name on line 1, password on line 2 (empty = forget)
//   POST /update         new software over Wi-Fi (the body is the .bin file)
//   GET  :81/stream      live 640x480 video as a multipart JPEG stream
//                        (?size=svga for 800x600, which suits barcodes best;
//                        ?size=sxga for 1280x1024, the sharpest and slowest)
// Every request must send the header X-Sara-Token.
#include <stdarg.h>
#include <WiFi.h>
#include <Preferences.h>
#include <Update.h>
#include "esp_camera.h"
#include "esp_http_server.h"
#include "esp_timer.h"
#include "secrets.h"

#define VERSION "8"
const int LIGHT = 4, RED_LED = 33;         // the red LED is on when its pin is LOW
const uint32_t LIGHT_LIMIT_MS = 60000;     // the bright LED gets hot
const uint32_t FRAME_MS = 100;             // at most 10 live frames a second
const size_t PHOTO_WIDTH = 1600;
SemaphoreHandle_t cameraLock;
volatile bool lightOn = false, restartSoon = false;
volatile uint32_t lightUsed = 0;
framesize_t photoSize = FRAMESIZE_UXGA;
const uint32_t WIFI_TRY_MS = 20000;        // then try the other saved network

// The newest log text, kept in memory for GET /log. It is lost at a restart.
char logText[4096];
uint32_t logEnd = 0;  // bytes written since the start
SemaphoreHandle_t logLock;
volatile int wifiReason = 0;

void note(const char *format, ...) {
  char line[200];
  int n = snprintf(line, sizeof(line), "[%lu.%lu] ", millis() / 1000, millis() / 100 % 10);
  va_list args;
  va_start(args, format);
  vsnprintf(line + n, sizeof(line) - n - 1, format, args);
  va_end(args);
  strcat(line, "\n");
  Serial.print(line);
  xSemaphoreTake(logLock, portMAX_DELAY);
  for (char *c = line; *c; c++) logText[logEnd++ % sizeof(logText)] = *c;
  xSemaphoreGive(logLock);
}

// Survives restarts but not a power cut, so the log can show restarts that nobody saw.
RTC_NOINIT_ATTR uint32_t historyMark, restarts;
RTC_NOINIT_ATTR uint8_t history[8];
RTC_NOINIT_ATTR uint8_t reached;  // how far the last start got: 1 begun, 2 camera on, 3 joining, 4 online

void noteRestart() {
  if (historyMark != 0x5A2A0001) {
    historyMark = 0x5A2A0001;
    restarts = 0;
    reached = 0;
    memset(history, 0, sizeof(history));
  }
  int reason = esp_reset_reason();
  memmove(history + 1, history, sizeof(history) - 1);
  history[0] = reason;
  // Reasons: 1 power on, 3 software restart, 4 crash, 5-7 stuck, 9 power dipped too low.
  note("SARA camera starting, version " VERSION ", restart reason %d", reason);
  note("Restart %lu since power on. Reasons, newest first: %d %d %d %d %d %d %d %d. Last start got to step %d",
       restarts++, history[0], history[1], history[2], history[3], history[4], history[5], history[6],
       history[7], reached);
  reached = 1;
}

// The saved network is tried first, then the one built in from secrets.h.
String savedName, savedPassword;
bool useSaved = false;

void loadWifi() {
  Preferences store;
  store.begin("wifi", true);  // read only
  savedName = store.getString("name", "");
  savedPassword = store.getString("password", "");
  store.end();
}

void joinWifi() {
  if (savedName.isEmpty()) useSaved = false;
  note("Joining Wi-Fi: %s network", useSaved ? "saved" : "built-in");
  if (millis() > WIFI_TRY_MS) WiFi.disconnect();  // nothing to leave at the start
  if (useSaved) WiFi.begin(savedName.c_str(), savedPassword.c_str());
  else WiFi.begin(WIFI_NAME, WIFI_PASSWORD);
}

void setLight(bool on) {
  lightOn = on;
  lightUsed = millis();
  digitalWrite(LIGHT, on ? HIGH : LOW);
}

bool allowed(httpd_req_t *req) {
  char token[80] = "";
  httpd_req_get_hdr_value_str(req, "X-Sara-Token", token, sizeof(token));
  if (strcmp(token, CAMERA_TOKEN) == 0) return true;
  httpd_resp_send_err(req, HTTPD_401_UNAUTHORIZED, "Wrong or missing token");
  return false;
}

esp_err_t fail(httpd_req_t *req, const char *message) {
  httpd_resp_set_status(req, "503 Service Unavailable");
  return httpd_resp_sendstr(req, message);
}

// The real width of a JPEG. The driver reports the size we asked for, even on
// frames that were taken before the size changed.
size_t jpegWidth(const uint8_t *b, size_t n) {
  for (size_t i = 2; i + 9 < n && b[i] == 0xFF;) {
    if (b[i + 1] >= 0xC0 && b[i + 1] <= 0xC2) return (b[i + 7] << 8) | b[i + 8];
    i += 2 + ((b[i + 2] << 8) | b[i + 3]);
  }
  return 0;
}

void setSize(framesize_t size) {
  sensor_t *sensor = esp_camera_sensor_get();
  if (sensor->status.framesize == size) return;
  sensor->set_framesize(sensor, size);
  // Video is squeezed harder than photos (higher number, smaller file): Wi-Fi is the bottleneck.
  sensor->set_quality(sensor, size == photoSize ? 12 : 20);
}

esp_err_t capture(httpd_req_t *req) {
  if (!allowed(req)) return ESP_OK;
  if (!xSemaphoreTake(cameraLock, pdMS_TO_TICKS(5000))) return fail(req, "The camera is busy");
  lightUsed = millis();
  sensor_t *sensor = esp_camera_sensor_get();
  framesize_t before = sensor->status.framesize;
  setSize(photoSize);
  // Skip frames from before this request; after a size change, let the exposure settle.
  int skip = before == photoSize ? 2 : 4;
  camera_fb_t *photo = NULL;
  for (int i = 0; i < 15; i++) {
    photo = esp_camera_fb_get();
    if (!photo) break;
    bool right = photoSize != FRAMESIZE_UXGA || jpegWidth(photo->buf, photo->len) == PHOTO_WIDTH;
    if (right && skip-- <= 0) break;
    esp_camera_fb_return(photo);
    photo = NULL;
  }
  esp_err_t result;
  if (photo) {
    httpd_resp_set_type(req, "image/jpeg");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    result = httpd_resp_send(req, (const char *)photo->buf, photo->len);
    esp_camera_fb_return(photo);
  } else {
    note("Photo failed: the camera returned nothing");
    result = fail(req, "The camera did not return a photo");
  }
  setSize(before);
  xSemaphoreGive(cameraLock);
  return result;
}

esp_err_t stream(httpd_req_t *req) {
  if (!allowed(req)) return ESP_OK;
  char query[24] = "", size[8] = "";
  httpd_req_get_url_query_str(req, query, sizeof(query));
  httpd_query_key_value(query, "size", size, sizeof(size));
  framesize_t wanted = FRAMESIZE_VGA;
  size_t width = 640;
  if (strcmp(size, "svga") == 0) { wanted = FRAMESIZE_SVGA; width = 800; }
  // The largest size needs the extra memory that full-size photos also need.
  if (strcmp(size, "sxga") == 0 && photoSize == FRAMESIZE_UXGA) { wanted = FRAMESIZE_SXGA; width = 1280; }
  httpd_resp_set_type(req, "multipart/x-mixed-replace;boundary=frame");
  esp_err_t result = ESP_OK;
  int misses = 0;
  uint32_t sent = 0, opened = millis();
  note("Video started, %u wide", (unsigned)width);
  while (result == ESP_OK && misses < 20 && !restartSoon) {
    uint32_t started = millis();
    if (!xSemaphoreTake(cameraLock, pdMS_TO_TICKS(5000))) break;
    setSize(wanted);
    camera_fb_t *frame = esp_camera_fb_get();
    if (frame && jpegWidth(frame->buf, frame->len) == width) {
      misses = 0;
      char head[80];
      int n = snprintf(head, sizeof(head),
                       "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n",
                       (unsigned)frame->len);
      result = httpd_resp_send_chunk(req, head, n);
      if (result == ESP_OK) result = httpd_resp_send_chunk(req, (const char *)frame->buf, frame->len);
      if (result == ESP_OK) result = httpd_resp_send_chunk(req, "\r\n", 2);
      if (result == ESP_OK) sent++;
    } else {
      misses++;
    }
    if (frame) esp_camera_fb_return(frame);
    xSemaphoreGive(cameraLock);
    lightUsed = millis();
    uint32_t spent = millis() - started;
    delay(spent < FRAME_MS ? FRAME_MS - spent : 5);  // also lets a photo request in
  }
  if (xSemaphoreTake(cameraLock, pdMS_TO_TICKS(5000))) {
    setSize(photoSize);
    xSemaphoreGive(cameraLock);
  }
  uint32_t ran = max(1UL, (millis() - opened) / 1000);
  note("Video ended after %lu s, %lu frames, %lu missed at the end", ran, sent, (uint32_t)misses);
  return ESP_FAIL;  // closes the connection
}

esp_err_t light(httpd_req_t *req) {
  if (!allowed(req)) return ESP_OK;
  char query[20] = "", value[4] = "";
  httpd_req_get_url_query_str(req, query, sizeof(query));
  httpd_query_key_value(query, "on", value, sizeof(value));
  setLight(strcmp(value, "1") == 0);
  note("Light %s", lightOn ? "on" : "off");
  return httpd_resp_sendstr(req, lightOn ? "on" : "off");
}

esp_err_t status(httpd_req_t *req) {
  if (!allowed(req)) return ESP_OK;
  char text[200];
  snprintf(text, sizeof(text), "{\"version\":\"%s\",\"signal_dbm\":%d,\"uptime_s\":%lu,\"light\":%s,\"saved_wifi\":%s}",
           VERSION, WiFi.RSSI(), millis() / 1000, lightOn ? "true" : "false", savedName.isEmpty() ? "false" : "true");
  httpd_resp_set_type(req, "application/json");
  return httpd_resp_sendstr(req, text);
}

esp_err_t readLog(httpd_req_t *req) {
  if (!allowed(req)) return ESP_OK;
  char query[24] = "", from[12] = "0";
  httpd_req_get_url_query_str(req, query, sizeof(query));
  httpd_query_key_value(query, "from", from, sizeof(from));
  static char copy[sizeof(logText)];  // this server handles one request at a time
  xSemaphoreTake(logLock, portMAX_DELAY);
  uint32_t end = logEnd, start = strtoul(from, NULL, 10);
  if (start > end) start = 0;  // the camera restarted since the last read
  if (end - start > sizeof(logText)) start = end - sizeof(logText);
  for (uint32_t i = start; i < end; i++) copy[i - start] = logText[i % sizeof(logText)];
  xSemaphoreGive(logLock);
  char next[12];
  snprintf(next, sizeof(next), "%lu", end);
  httpd_resp_set_type(req, "text/plain");
  httpd_resp_set_hdr(req, "X-Log-Next", next);
  return httpd_resp_send(req, copy, end - start);
}

// Only saves it. The camera stays where it is, and tries the saved network when it next has to join.
esp_err_t saveWifi(httpd_req_t *req) {
  if (!allowed(req)) return ESP_OK;
  char body[128] = "";
  if (req->content_len >= sizeof(body)) return httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Too long");
  size_t got = 0;
  while (got < req->content_len) {
    int n = httpd_req_recv(req, body + got, req->content_len - got);
    if (n <= 0) return ESP_FAIL;
    got += n;
  }
  char *line = strchr(body, '\n');
  if (line) *line = 0;
  const char *password = line ? line + 1 : "";
  size_t name = strlen(body), secret = strlen(password);
  if (name > 32 || (name && secret && (secret < 8 || secret > 63)) || (!name && secret))
    return httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Wrong name or password length");
  Preferences store;
  bool ok = store.begin("wifi", false);
  if (ok && name) ok = store.putString("name", body) == name && store.putString("password", password) == secret;
  else if (ok) store.clear();
  store.end();
  if (!ok) return fail(req, "Could not save it");
  loadWifi();
  note(name ? "A second Wi-Fi was saved" : "The saved Wi-Fi was forgotten");
  return httpd_resp_sendstr(req, "saved");
}

esp_err_t update(httpd_req_t *req) {
  if (!allowed(req)) return ESP_OK;
  if (!req->content_len || !Update.begin(req->content_len)) return fail(req, "The file does not fit");
  static char part[2048];
  size_t left = req->content_len;
  int timeouts = 0;
  while (left) {
    int n = httpd_req_recv(req, part, min(left, sizeof(part)));
    if (n == HTTPD_SOCK_ERR_TIMEOUT && ++timeouts < 5) continue;
    if (n <= 0 || Update.write((uint8_t *)part, n) != (size_t)n) {
      Update.abort();
      return ESP_FAIL;
    }
    left -= n;
  }
  if (!Update.end()) return fail(req, "The file is damaged");
  note("New software received");
  httpd_resp_sendstr(req, "Updated, restarting");
  restartSoon = true;
  return ESP_OK;
}

bool startCamera() {
  camera_config_t c = {};
  c.pin_pwdn = 32; c.pin_reset = -1; c.pin_xclk = 0;
  c.pin_sccb_sda = 26; c.pin_sccb_scl = 27;
  c.pin_d7 = 35; c.pin_d6 = 34; c.pin_d5 = 39; c.pin_d4 = 36;
  c.pin_d3 = 21; c.pin_d2 = 19; c.pin_d1 = 18; c.pin_d0 = 5;
  c.pin_vsync = 25; c.pin_href = 23; c.pin_pclk = 22;
  c.xclk_freq_hz = 20000000;
  c.ledc_timer = LEDC_TIMER_0;
  c.ledc_channel = LEDC_CHANNEL_0;
  c.pixel_format = PIXFORMAT_JPEG;
  bool memory = psramFound();
  note("Extra memory (PSRAM): %s", memory ? "yes" : "no");
  photoSize = memory ? FRAMESIZE_UXGA : FRAMESIZE_SVGA;
  c.frame_size = photoSize;  // buffers are sized for this, the largest we use
  c.fb_location = memory ? CAMERA_FB_IN_PSRAM : CAMERA_FB_IN_DRAM;
  c.fb_count = memory ? 2 : 1;
  c.grab_mode = memory ? CAMERA_GRAB_LATEST : CAMERA_GRAB_WHEN_EMPTY;
  c.jpeg_quality = 12;
  esp_err_t error = esp_camera_init(&c);
  if (error != ESP_OK) note("Camera failed: 0x%x", error);
  return error == ESP_OK;
}

void serve(httpd_handle_t server, const char *path, httpd_method_t method, esp_err_t (*run)(httpd_req_t *)) {
  httpd_uri_t route = {};
  route.uri = path;
  route.method = method;
  route.handler = run;
  httpd_register_uri_handler(server, &route);
}

void startServers() {
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.stack_size = 8192;
  config.max_uri_handlers = 10;
  config.lru_purge_enable = true;
  httpd_handle_t control = NULL, video = NULL;
  if (httpd_start(&control, &config) == ESP_OK) {
    serve(control, "/capture", HTTP_GET, capture);
    serve(control, "/status", HTTP_GET, status);
    serve(control, "/light", HTTP_POST, light);
    serve(control, "/log", HTTP_GET, readLog);
    serve(control, "/wifi", HTTP_POST, saveWifi);
    serve(control, "/update", HTTP_POST, update);
  }
  // Video has its own server, so photos and the light keep working during live view.
  config.server_port = 81;
  config.ctrl_port += 1;
  if (httpd_start(&video, &config) == ESP_OK) serve(video, "/stream", HTTP_GET, stream);
}

void setup() {
  Serial.begin(115200);
  logLock = xSemaphoreCreateMutex();
  noteRestart();
  loadWifi();  // before the camera starts: reading flash while it runs can crash the chip
  cameraLock = xSemaphoreCreateMutex();
  bool ok = startCamera();
  pinMode(LIGHT, OUTPUT);
  setLight(false);
  pinMode(RED_LED, OUTPUT);
  digitalWrite(RED_LED, LOW);
  if (!ok) {
    delay(5000);
    ESP.restart();
  }
  reached = 2;
  note("Camera ready");
  WiFi.mode(WIFI_STA);
  WiFi.setHostname("sara-cam");
  WiFi.setSleep(false);
#ifdef CAMERA_IP  // a fixed address, outside the range the router hands out
  WiFi.config(IPAddress(CAMERA_IP), IPAddress(ROUTER_IP), IPAddress(255, 255, 255, 0));
#endif
  WiFi.onEvent([](WiFiEvent_t, WiFiEventInfo_t info) { wifiReason = info.wifi_sta_disconnected.reason; },
               ARDUINO_EVENT_WIFI_STA_DISCONNECTED);
  useSaved = true;
  reached = 3;
  joinWifi();
  startServers();
}

void loop() {
  static bool online = false;
  static uint32_t lostAt = 0, triedAt = 0;
  bool now = WiFi.status() == WL_CONNECTED;
  if (now) reached = 4;
  if (now && !online) note("Wi-Fi connected, address %s, signal %d", WiFi.localIP().toString().c_str(), WiFi.RSSI());
  if (!now && online) note("Wi-Fi lost, reason %d", wifiReason);
  if (now) lostAt = triedAt = millis();
  if (!now && millis() - triedAt > WIFI_TRY_MS) {
    note("No Wi-Fi yet, reason %d", wifiReason);
    useSaved = !useSaved;
    joinWifi();
    triedAt = millis();
  }
  online = now;
  digitalWrite(RED_LED, now ? HIGH : LOW);  // red light means no Wi-Fi
  if (lightOn && millis() - lightUsed > LIGHT_LIMIT_MS) setLight(false);
  if (restartSoon || millis() - lostAt > 100000) {
    delay(1000);
    ESP.restart();
  }
  delay(50);
}
