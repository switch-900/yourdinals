# ESP32 CSI nodes

Firmware that turns cheap ESP32 boards into WiFi-sensing nodes for wifi-vision.
Each board measures Channel State Information (CSI) on its link to your router
and streams it to `bridge.py`. The page decodes several nodes into a live map of
where a person is, plus breathing when they hold still.

## What you need

- 1 to 6 **ESP32 dev boards with a USB port**: plain ESP32, ESP32-S3, ESP32-C3
  or ESP32-C6. (Sealed smart bulbs and most ESP8266 devices will not work.)
  One board gives motion + breathing on a single link; 3+ give the room map.
- The Arduino IDE with the **esp32 boards package (core 3.x)** installed
  (Boards Manager → "esp32 by Espressif Systems"). Tested on core 3.0.

## Flash each board

1. Open `csi_node.ino` in the Arduino IDE.
2. Edit the five lines at the top: your WiFi name and password, the bridge
   address (the `http://<ip>:8765` host that `bridge.py --lan` prints, without
   the port), and a **unique `NODE_ID`** per board (1, 2, 3, ...).
3. Select your board under Tools → Board, pick its port, and click Upload.
4. Repeat for each board, changing only `NODE_ID`.

## Run

1. On the computer, Pi, or phone that will collect the data:
   `python3 wifi-vision/bridge.py --lan`
2. Power the boards. Within a few seconds the bridge prints
   `CSI node N joined`, and the page switches to the node map on its own.
3. Place the node markers and the router marker on the floor plan to match where
   the boards really are — the map is only as accurate as that placement.
4. Stand clear for the first few seconds while it calibrates, then walk in.

## How it keeps data flowing

CSI is produced only when a board *receives* a WiFi frame. The bridge sends each
node a tiny keepalive ~30 times a second; receiving it triggers the next CSI
reading, so the stream stays fast even on an idle network. Router beacons alone
give a slower (~10/s) fallback.

## Tuning

- More nodes, spread around the room's edges so their links to the router
  criss-cross the space, give a sharper map.
- If readings are sparse, keep the boards within good range of the router.
- `esp_wifi_set_csi_config` fields follow Arduino-ESP32 core 3.x. On an older
  core the struct differs; update the boards package if it will not compile.
