/*  wifi-vision CSI node
 *  ---------------------
 *  Turns one ESP32 dev board into a WiFi sensing node. It connects to your
 *  WiFi, measures Channel State Information (CSI) on the link to your router,
 *  and streams each reading over UDP to bridge.py. Three to six of these,
 *  placed around a room, let the page draw where a person is and their
 *  breathing. One board alone gives live motion and breathing on a single link.
 *
 *  Board:   any ESP32, ESP32-S3, ESP32-C3 or ESP32-C6 dev board with USB.
 *  Needs:   Arduino IDE + "esp32 by Espressif Systems" boards (core 3.x),
 *           tested on 3.0. Select your board, then Upload.
 *
 *  Flash one board per NODE_ID (1,2,3,...). Edit the five lines below first.
 */

#include <WiFi.h>
#include <WiFiUdp.h>
#include "esp_wifi.h"

// ======== EDIT THESE ========
const char*    SSID        = "YOUR_WIFI_NAME";
const char*    PASS        = "YOUR_WIFI_PASSWORD";
const char*    BRIDGE_IP   = "192.168.1.50";   // the address bridge.py prints after "Other devices on this network:"
const uint16_t BRIDGE_PORT = 9999;             // must match bridge.py --csi-port (default 9999)
const uint8_t  NODE_ID     = 1;                // 1..6, a DIFFERENT number on each board
// ============================

const uint16_t RX_PORT = 3333;                 // the bridge pokes this port to keep CSI flowing
WiFiUDP udp;
uint16_t seq = 0;
uint8_t  pkt[600];
uint32_t lastBeat = 0, lastBlink = 0, csiCount = 0;

// Called by the WiFi driver for every frame received from the router.
static void onCsi(void* ctx, wifi_csi_info_t* info) {
  if (!info || !info->buf) return;
  int len = info->len;
  if (len > sizeof(pkt) - 8) len = sizeof(pkt) - 8;
  pkt[0] = 0xC5;                               // magic: a CSI frame
  pkt[1] = NODE_ID;
  pkt[2] = seq & 0xFF; pkt[3] = (seq >> 8) & 0xFF;
  pkt[4] = (uint8_t)(int8_t)info->rx_ctrl.rssi;
  pkt[5] = (uint8_t)info->rx_ctrl.channel;
  pkt[6] = len & 0xFF; pkt[7] = (len >> 8) & 0xFF;
  memcpy(pkt + 8, info->buf, len);             // int8 pairs: imaginary, then real, per subcarrier
  udp.beginPacket(BRIDGE_IP, BRIDGE_PORT);
  udp.write(pkt, 8 + len);
  udp.endPacket();
  seq++; csiCount++;
}

void setup() {
  Serial.begin(115200);
  delay(300);
  pinMode(LED_BUILTIN, OUTPUT);
  WiFi.mode(WIFI_STA);
  WiFi.begin(SSID, PASS);
  Serial.printf("\nwifi-vision node %u connecting to %s", NODE_ID, SSID);
  while (WiFi.status() != WL_CONNECTED) { delay(400); Serial.print("."); }
  Serial.printf("\nconnected, my IP %s -> bridge %s:%u\n",
                WiFi.localIP().toString().c_str(), BRIDGE_IP, BRIDGE_PORT);
  udp.begin(RX_PORT);

  wifi_csi_config_t csi = {};                  // zero-init so unused fields are safe across core versions
  csi.lltf_en         = true;
  csi.htltf_en        = true;
  csi.stbc_htltf2_en  = true;
  csi.ltf_merge_en    = true;
  csi.channel_filter_en = false;
  csi.manu_scale      = false;
  csi.shift           = false;
  esp_wifi_set_csi_config(&csi);
  esp_wifi_set_csi_rx_cb(&onCsi, NULL);
  esp_wifi_set_csi(true);
  Serial.println("CSI on. Streaming.");
}

void loop() {
  // Drain the keepalive the bridge sends us; receiving it is what makes a new
  // CSI reading happen, so the pipeline keeps running even on an idle network.
  int n = udp.parsePacket();
  if (n > 0) { uint8_t b[64]; udp.read(b, sizeof(b)); }

  uint32_t now = millis();
  if (now - lastBeat >= 100) {                 // say hello so the bridge learns our IP, even before CSI flows
    lastBeat = now;
    uint8_t beat[2] = { 0xBE, NODE_ID };
    udp.beginPacket(BRIDGE_IP, BRIDGE_PORT); udp.write(beat, 2); udp.endPacket();
  }
  if (now - lastBlink >= 1000) {               // LED blinks faster the more CSI we are sending
    lastBlink = now;
    digitalWrite(LED_BUILTIN, csiCount > 0 ? HIGH : LOW);
    if (now % 5000 < 1000) Serial.printf("node %u: %lu CSI/s, RSSI needs bridge keepalive to rise\n", NODE_ID, (unsigned long)csiCount);
    csiCount = 0;
    if (WiFi.status() != WL_CONNECTED) { Serial.println("WiFi dropped, reconnecting"); WiFi.reconnect(); }
  }
  delay(2);
}
