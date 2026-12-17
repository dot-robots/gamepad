#!/usr/bin/env python3
"""
Dot Gamepad -- server.

Serves a gamepad webpage to a phone's browser and forwards its touches
over a WebSocket into a virtual input device (via evdev/uinput) named
"Dot Gamepad". What the page shows -- buttons, a joystick, where they
sit -- comes from a layout YAML file (see layouts/ and README.md):

    python3 server.py                          # layouts/joystick.yaml
    python3 server.py layouts/forward.yaml

Each button sends its own event name (e.g. LEFT_FORWARD) and is a key on
the virtual device (BTN_TRIGGER_HAPPY1, 2, ... in layout order). A
joystick drives the ABS_RX and ABS_RY axes. Programs read both with the
companion module, dot_gamepad, which asks this server for the layout so
it can report buttons by their event names.

Page, layout and WebSocket share one port, so it works behind a reverse
proxy at any path (e.g. http://<robot>/gamepad/ on a Dot robot):
    /             the page
    /layout.json  the layout, with each button's key code
    /ws           the WebSocket

Run as a normal user with write access to /dev/uinput (the robot image's
udev rule, 99-dot-gamepad.rules, gives it to the "input" group).
"""

import argparse
import asyncio
import json
from http import HTTPStatus
from pathlib import Path

import yaml
from evdev import UInput, ecodes as e
from evdev.device import AbsInfo
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

HERE = Path(__file__).parent
STICK_MAX = 32767
DEVICE_NAME = "Dot Gamepad"

# 0x1209 is a shared USB vendor ID allocated by pid.codes specifically
# for hobbyist and open-source hardware projects that don't have (and
# don't need) their own officially registered vendor ID. The product
# ID is just a number we picked for this project -- it isn't tied to
# any real, purchasable device.
VENDOR_ID = 0x1209
PRODUCT_ID = 0x0001

ARROWS = ("up", "down", "left", "right")
MAX_BUTTONS = 40  # BTN_TRIGGER_HAPPY1 .. BTN_TRIGGER_HAPPY40


def load_layout(path):
    """
    Read and check a layout YAML file. Returns it as a dict, with each
    button given the evdev key code ("code") it presses.
    """
    layout = yaml.safe_load(Path(path).read_text())
    controls = layout.get("controls") if isinstance(layout, dict) else None
    if not isinstance(controls, list) or not controls:
        raise ValueError(f"{path}: needs a 'controls' list")

    events = set()
    joysticks = 0
    for number, control in enumerate(controls, 1):
        where = f"{path}: control {number}"
        if not isinstance(control, dict) or control.get("type") not in ("button", "joystick"):
            raise ValueError(f"{where}: 'type' must be button or joystick")
        for key in ("x", "y", "size"):
            if not isinstance(control.get(key), (int, float)):
                raise ValueError(f"{where}: '{key}' must be a number")
        if control["type"] == "joystick":
            joysticks += 1
            continue
        event = control.get("event")
        if not isinstance(event, str) or not event or event in events:
            raise ValueError(f"{where}: needs an 'event' name of its own")
        if control.get("icon", "up") not in ARROWS:
            raise ValueError(f"{where}: 'icon' must be one of {', '.join(ARROWS)}")
        control["code"] = e.BTN_TRIGGER_HAPPY1 + len(events)
        events.add(event)

    if joysticks > 1:
        raise ValueError(f"{path}: only one joystick is supported")
    if len(events) > MAX_BUTTONS:
        raise ValueError(f"{path}: at most {MAX_BUTTONS} buttons")
    return layout


def make_device(layout):
    """Create the virtual input device with only the keys and axes the layout uses."""
    capabilities = {}
    codes = [c["code"] for c in layout["controls"] if c["type"] == "button"]
    if codes:
        capabilities[e.EV_KEY] = codes
    if any(c["type"] == "joystick" for c in layout["controls"]):
        axis = AbsInfo(value=0, min=-32768, max=32767, fuzz=0, flat=0, resolution=0)
        capabilities[e.EV_ABS] = [(e.ABS_RX, axis), (e.ABS_RY, axis)]
    return UInput(
        capabilities,
        name=DEVICE_NAME,
        vendor=VENDOR_ID,
        product=PRODUCT_ID,
        version=1,
        bustype=e.BUS_USB,
    )


def clamp(value, lowest_allowed, highest_allowed):
    """Keep value within the range [lowest_allowed, highest_allowed]."""
    return max(lowest_allowed, min(highest_allowed, value))


def center_joystick(device, layout):
    """Center the joystick and release every button, e.g. when the browser disconnects."""
    for control in layout["controls"]:
        if control["type"] == "button":
            device.write(e.EV_KEY, control["code"], 0)
        else:
            device.write(e.EV_ABS, e.ABS_RX, 0)
            device.write(e.EV_ABS, e.ABS_RY, 0)
    device.syn()


def gamepad_server(layout, device, host, port):
    """The server (an async context manager): page, layout and WebSocket on one port."""
    page = (HERE / "web" / "index.html").read_text()
    layout_json = json.dumps(layout)
    button_codes = {c["event"]: c["code"] for c in layout["controls"] if c["type"] == "button"}
    has_joystick = e.EV_ABS in device.capabilities()

    def process_request(connection, request):
        path = request.path.split("?")[0]
        if path == "/ws":
            return None  # carry on with the WebSocket handshake
        if path in ("/", "/index.html"):
            body, content_type = page, "text/html; charset=utf-8"
        elif path == "/layout.json":
            body, content_type = layout_json, "application/json"
        else:
            return connection.respond(HTTPStatus.NOT_FOUND, "Not found\n")
        response = connection.respond(HTTPStatus.OK, body)
        del response.headers["Content-Type"]
        response.headers["Content-Type"] = content_type
        response.headers["Cache-Control"] = "no-cache"
        return response

    async def handle_browser_connection(websocket):
        print("Browser connected")
        try:
            async for message in websocket:
                try:
                    data = json.loads(message)
                    if "event" in data:
                        device.write(e.EV_KEY, button_codes[data["event"]], int(bool(data["pressed"])))
                    elif has_joystick:
                        # Up on the page is negative y, as on most game controllers
                        # (screen y grows downward), so it is written straight through.
                        device.write(e.EV_ABS, e.ABS_RX, int(clamp(float(data["x"]), -1.0, 1.0) * STICK_MAX))
                        device.write(e.EV_ABS, e.ABS_RY, int(clamp(float(data["y"]), -1.0, 1.0) * STICK_MAX))
                    else:
                        continue
                except (ValueError, TypeError, KeyError):
                    continue  # not JSON, or not a control this layout has
                device.syn()
        except ConnectionClosed:
            pass
        finally:
            print("Browser disconnected, re-centering")
            center_joystick(device, layout)

    return serve(handle_browser_connection, host, port, process_request=process_request)


async def main():
    parser = argparse.ArgumentParser(description="Dot Gamepad: a phone gamepad webpage that drives a virtual input device.")
    parser.add_argument("layout", nargs="?", default=HERE / "layouts" / "joystick.yaml", help="layout YAML file (default: layouts/joystick.yaml)")
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all)")
    parser.add_argument("--port", type=int, default=8085, help="port to listen on (default: 8085)")
    args = parser.parse_args()

    try:
        layout = load_layout(args.layout)
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise SystemExit(f"Can't use the layout: {error}")

    device = make_device(layout)
    print(f"Virtual gamepad created: {DEVICE_NAME} ({args.layout})")
    try:
        async with gamepad_server(layout, device, args.host, args.port):
            print(f"Gamepad page: http://<this-device-ip>:{args.port}/")
            await asyncio.Future()  # run forever
    finally:
        center_joystick(device, layout)
        device.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
