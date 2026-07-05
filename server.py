#!/usr/bin/env python3
"""
Dot Web Controller -- server.

Serves a single-page joystick webpage to a phone's browser, and forwards
the touch position over a WebSocket into a virtual joystick device (via
evdev/uinput) named "Dot Web Controller". The webpage's joystick is
treated as the controller's right stick (the ABS_RX and ABS_RY axes).

This device does not pretend to be an Xbox controller or any other
real hardware -- it is its own honestly-named virtual joystick, and it
only declares the two axes it actually drives. Programs can read from
it directly with the small companion module, dot_web_controller.py,
which is designed to be simple enough for beginners to use.

Run as a normal user -- no sudo needed once the one-time udev rule from
README.md has been applied.
"""

import asyncio
import http.server
import json
import socketserver
import threading
from pathlib import Path

import websockets
from evdev import UInput, ecodes as e
from evdev.device import AbsInfo

HTTP_PORT = 8000
WS_PORT = 8765
STICK_MAX = 32767

WEB_ROOT = Path(__file__).parent / "web"

DEVICE_NAME = "Dot Web Controller"

# 0x1209 is a shared USB vendor ID allocated by pid.codes specifically
# for hobbyist and open-source hardware projects that don't have (and
# don't need) their own officially registered vendor ID. The product
# ID is just a number we picked for this project -- it isn't tied to
# any real, purchasable device.
VENDOR_ID = 0x1209
PRODUCT_ID = 0x0001

capabilities = {
    e.EV_ABS: [
        (e.ABS_RX, AbsInfo(value=0, min=-32768, max=32767, fuzz=0, flat=0, resolution=0)),
        (e.ABS_RY, AbsInfo(value=0, min=-32768, max=32767, fuzz=0, flat=0, resolution=0)),
    ],
}

joystick_device = UInput(
    capabilities,
    name=DEVICE_NAME,
    vendor=VENDOR_ID,
    product=PRODUCT_ID,
    version=1,
    bustype=e.BUS_USB,
)

print(f"Virtual controller created: {DEVICE_NAME}")


def clamp(value, lowest_allowed, highest_allowed):
    """Keep value within the range [lowest_allowed, highest_allowed]."""
    return max(lowest_allowed, min(highest_allowed, value))


def center_joystick():
    """Send a neutral (0, 0) position, e.g. when the browser disconnects."""
    joystick_device.write(e.EV_ABS, e.ABS_RX, 0)
    joystick_device.write(e.EV_ABS, e.ABS_RY, 0)
    joystick_device.syn()


async def handle_browser_connection(websocket):
    print("Browser connected")
    try:
        async for message in websocket:
            try:
                data = json.loads(message)
                joystick_x = float(data.get("x", 0.0))
                joystick_y = float(data.get("y", 0.0))
            except (json.JSONDecodeError, TypeError, ValueError):
                continue

            joystick_x = clamp(joystick_x, -1.0, 1.0)
            joystick_y = clamp(joystick_y, -1.0, 1.0)

            # Convention: pushing the on-screen stick up sends a negative
            # y value, matching how most game controllers report their
            # axes. The browser already sends negative y for "up" (screen
            # y grows downward), so it is written straight through here.
            joystick_device.write(e.EV_ABS, e.ABS_RX, int(joystick_x * STICK_MAX))
            joystick_device.write(e.EV_ABS, e.ABS_RY, int(joystick_y * STICK_MAX))
            joystick_device.syn()
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        print("Browser disconnected, re-centering joystick")
        center_joystick()


def run_http_server():
    def handler_factory(*args, **kwargs):
        return http.server.SimpleHTTPRequestHandler(*args, directory=str(WEB_ROOT), **kwargs)

    with socketserver.TCPServer(("0.0.0.0", HTTP_PORT), handler_factory) as httpd:
        print(f"Web UI:    http://<this-device-ip>:{HTTP_PORT}")
        httpd.serve_forever()


async def main():
    threading.Thread(target=run_http_server, daemon=True).start()
    async with websockets.serve(handle_browser_connection, "0.0.0.0", WS_PORT):
        print(f"WebSocket: ws://<this-device-ip>:{WS_PORT}")
        await asyncio.Future()  # run forever


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
    finally:
        center_joystick()
        joystick_device.close()
