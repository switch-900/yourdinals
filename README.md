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

### Live from your own WiFi

A web page cannot read the WiFi card, so `wifi-vision/bridge.py` does it locally
(Python 3, standard library only):

    python3 wifi-vision/bridge.py     # then open http://localhost:8765
    python3 wifi-vision/bridge.py --lan    # also prints an address for phones and tablets on the same WiFi
    python3 wifi-vision/bridge.py --demo   # synthetic data, no WiFi needed

It reads the connected network's signal strength a few times a second, the
networks in range, and the ARP table, using `iw`/`nmcli` (Linux), `netsh`
(Windows) or CoreWLAN/`system_profiler` (macOS). It listens on 127.0.0.1 only
unless you pass `--lan`, and sends nothing elsewhere. With `--lan`, anyone on
that network can open the page and see the readings. The page then shows every network on a ring at its
estimated distance, a spectrum wall of what the card hears, and flags movement
that disturbs your link. An ordinary WiFi card reports signal strength only, so
live mode gives no position or breathing; those need CSI hardware such as an
ESP32. On macOS, `pip3 install pyobjc-framework-CoreWLAN` gives 5 readings a
second instead of one every few seconds.

One device does the reading; every other device just views. The reading device
can be a laptop, a Raspberry Pi, or an Android phone running Termux with
Termux:API (`pkg install python termux-api`, and grant location permission).
iPhones and iPads can view but cannot be the reading device: iOS gives no app
or browser access to these readings.

### Running on an Android phone with Termux

1. Install **Termux** and **Termux:API** from F-Droid (both from the same
   source; the Play Store builds do not work together).
2. In Android settings, give Termux:API the Location permission ("Allow all the
   time") and switch Location on. Android hides WiFi readings without it.
3. In Termux:

       pkg install -y python termux-api git
       git clone -b ccr-caaaa553-97qlzs https://github.com/switch-900/yourdinals
       python yourdinals/wifi-vision/bridge.py

4. Open `http://localhost:8765` in the phone's browser.

If it reports no reading, run `python yourdinals/wifi-vision/bridge.py --diagnose`
to see what the Termux commands return. Android does not let apps read the
device table, so the list of other devices on the network is not shown.

### A real room map from ESP32 nodes

The phone and simulation aside, the only way to get the simulation's live
room/person map from real radio is a few ESP32 boards running CSI firmware.

1. Flash `wifi-vision/firmware/csi_node.ino` onto 1-6 ESP32 / ESP32-S3 / C3 / C6
   dev boards (see `wifi-vision/firmware/README.md`). One board gives motion and
   breathing on a single link; three or more give the room map.
2. Run `python3 wifi-vision/bridge.py --lan`. It listens for the nodes on UDP
   9999 and keeps them transmitting.
3. Open the page from the bridge. When nodes appear it switches to the node map;
   drag each node and the router marker onto the floor where they really sit.

To develop or demo the node path without hardware, run the bridge and then
`python3 wifi-vision/test/sim_nodes.py`, which emits the same UDP packets a real
node sends, with a person walking a circle.

