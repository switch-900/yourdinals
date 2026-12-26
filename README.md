# yourdinals

## WiFi room sensing in 3D

`wifi-vision/index.html` is a three.js scene that draws what WiFi channel state
information (CSI) reveals about a room: the received signal as a 3D waterfall, a
tomographic heat map of where a body disturbs the radio links, an estimated
position, and a breathing rate.

Open the file in a browser (it loads three.js from unpkg). It starts with a
built-in physics simulation of six ESP32 nodes; the decoder only ever sees the
simulated int8 CSI packets. It can also replay a single-link capture written by
[ESP32-CSI-Tool](https://github.com/StevenMHernandez/ESP32-CSI-Tool) or
[esp-csi](https://github.com/espressif/esp-csi). The multi-node approach follows
[RuView](https://github.com/ruvnet/RuView).

Decoding steps: scale each packet by the link's empty-room level, calibrate a
baseline, detect motion from fast amplitude change, locate by matching the
per-link disturbance against a scatter-plus-shadow model for every floor cell,
and read breathing from the 0.1 to 0.6 Hz spectral peak when the person is still.
In the simulation the position lands within about 0.65 m (median).
