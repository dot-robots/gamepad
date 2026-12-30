#!/usr/bin/env python3
"""
Dot Gamepad -- server.

Serves a gamepad webpage to a phone's browser and forwards its touches
over a WebSocket into a virtual input device (via evdev/uinput) named
"Dot Gamepad". What the page shows -- buttons, a joystick, where they
sit -- comes from a layout YAML file (see examples/ and README.md):

    python3 server.py                          # examples/joystick.yaml
    python3 server.py examples/forward.yaml

Each button sends its own event name (e.g. LEFT_FORWARD) and is a key on
the virtual device (BTN_TRIGGER_HAPPY1, 2, ... in layout order). A
joystick drives the ABS_RX and ABS_RY axes. Programs read both with the
companion module, dot_gamepad, which asks this server for the layout so
it can report buttons by their event names.

Page, layout and WebSocket share one port, so it works behind a reverse
proxy at any path (e.g. http://<robot>/gamepad/ on a Dot robot):
    /             the page
    /layout.json  the layout, with each button's key code
    /program      a dot_gamepad.Gamepad says, every second, that a program is reading the gamepad
    /ws           the WebSocket: sends the page its layout, and the folders with the files it can
                  switch to, now and whenever one of those is changed on a page

Run as a normal user with write access to /dev/uinput (the robot image's
udev rule, 99-dot-gamepad.rules, gives it to the "input" group).
"""

import argparse
import asyncio
import json
import os
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path

import yaml
from evdev import UInput, ecodes as e
from evdev.device import AbsInfo
from websockets.asyncio.server import broadcast, serve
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
# Each joystick's axes, by its 'stick': right is the one a layout has by default.
STICK_AXES = {"left": (e.ABS_X, e.ABS_Y), "right": (e.ABS_RX, e.ABS_RY)}
ORIENTATIONS = ("portrait", "landscape")
MAX_BUTTONS = 40  # BTN_TRIGGER_HAPPY1 .. BTN_TRIGGER_HAPPY40


def load_layout(path):
    """
    Read and check a layout YAML file. Returns it as a dict, with each
    button given the evdev key code ("code") it presses.
    """
    try:
        layout = yaml.safe_load(Path(path).read_text())
    except yaml.YAMLError as error:
        # Not the whole error: it quotes the file, and the page may show this to someone who may not read it
        mark = getattr(error, "problem_mark", None)
        raise ValueError(f"{path}: not valid YAML" + (f", see line {mark.line + 1}" if mark else ""))
    controls = layout.get("controls") if isinstance(layout, dict) else None
    if not isinstance(controls, list) or not controls:
        raise ValueError(f"{path}: needs a 'controls' list")

    events = set()
    sticks = set()
    for number, control in enumerate(controls, 1):
        where = f"{path}: control {number}"
        if not isinstance(control, dict) or control.get("type") not in ("button", "joystick"):
            raise ValueError(f"{where}: 'type' must be button or joystick")
        for key in ("x", "y", "size"):
            if not isinstance(control.get(key), (int, float)):
                raise ValueError(f"{where}: '{key}' must be a number")
        if control.get("show", "both") not in ORIENTATIONS + ("both",):
            raise ValueError(f"{where}: 'show' must be portrait, landscape or both")
        for orientation in ORIENTATIONS:  # another x, y or size when the phone is held that way
            moved = control.get(orientation, {})
            if not isinstance(moved, dict) or any(k not in ("x", "y", "size") or not isinstance(v, (int, float)) for k, v in moved.items()):
                raise ValueError(f"{where}: '{orientation}' may only give numbers for x, y and size")
        if control["type"] == "joystick":
            stick = control.setdefault("stick", "right")
            if stick not in STICK_AXES or stick in sticks:
                raise ValueError(f"{where}: 'stick' must be left or right, one joystick each")
            sticks.add(stick)
            continue
        event = control.get("event")
        if not isinstance(event, str) or not event or event in events:
            raise ValueError(f"{where}: needs an 'event' name of its own")
        if control.get("icon", "up") not in ARROWS:
            raise ValueError(f"{where}: 'icon' must be one of {', '.join(ARROWS)}")
        control["code"] = e.BTN_TRIGGER_HAPPY1 + len(events)
        events.add(event)

    if len(events) > MAX_BUTTONS:
        raise ValueError(f"{path}: at most {MAX_BUTTONS} buttons")
    return layout


def make_device(layout):
    """Create the virtual input device with only the keys and axes the layout uses."""
    capabilities = {}
    codes = [c["code"] for c in layout["controls"] if c["type"] == "button"]
    if codes:
        capabilities[e.EV_KEY] = codes
    axis = AbsInfo(value=0, min=-32768, max=32767, fuzz=0, flat=0, resolution=0)
    axes = [(code, axis) for c in layout["controls"] if c["type"] == "joystick" for code in STICK_AXES[c["stick"]]]
    if axes:
        capabilities[e.EV_ABS] = axes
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
            for code in STICK_AXES[control["stick"]]:
                device.write(e.EV_ABS, code, 0)
    device.syn()


@asynccontextmanager
async def gamepad_server(layout_path, host, port):
    """The virtual device and its server: page, layouts and WebSocket on one port."""
    page = (HERE / "web" / "index.html").read_text()
    current = short(layout_path)
    folders = read_settings().get("folders") or [short(Path(layout_path).parent)]
    layout = load_layout(layout_path)
    layout_json = json.dumps(layout)
    device = make_device(layout)

    def use_layout(picked):
        """Switch to another file in the folders. If it can't be used, everything stays as it was."""
        nonlocal current, layout, layout_json, device
        path = full(picked)
        if path not in [full(f) / name for f in folders for name in layout_files(f)]:
            raise ValueError(f"There's no layout file {picked}")
        new_layout = load_layout(path)
        new_json = json.dumps(new_layout)
        new_device = make_device(new_layout)  # another device: its keys and axes can't be changed later
        center_joystick(device, layout)
        device.close()
        current, layout, layout_json, device = short(path), new_layout, new_json, new_device
        print(f"Layout: {path}")
        save_settings(layout=current)

    def use_folders(typed):
        nonlocal folders
        folders = check_folders(typed)
        save_settings(folders=folders)

    program_seen = -PROGRAM_GONE  # the loop's clock when a Gamepad() last said hello, or a program had the device open
    program = False  # whether the pages show "connected"

    async def watch_program():
        nonlocal program, program_seen
        clock = asyncio.get_running_loop().time
        while True:
            # Programs that read the device themselves, such as a ROS node, say no hello
            if server.connections and clock() - program_seen >= 1 and await asyncio.to_thread(being_read, device):
                program_seen = clock()
            now = clock() - program_seen < PROGRAM_GONE
            if now != program:
                program = now
                broadcast(server.connections, json.dumps({"program": program}))
            await asyncio.sleep(0.5)

    def for_page():
        return json.dumps({"layout": layout, "current": current, "program": program,
                           "folders": [{"folder": f, "files": layout_files(f)} for f in folders]})

    def process_request(connection, request):
        path = request.path.split("?")[0]
        if path == "/ws":
            return None  # carry on with the WebSocket handshake
        if path == "/program":
            nonlocal program_seen
            program_seen = asyncio.get_running_loop().time()
            return connection.respond(HTTPStatus.NO_CONTENT, "")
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
            await websocket.send(for_page())
            async for message in websocket:
                try:
                    data = json.loads(message)
                    if "layout" in data or "folders" in data:
                        try:
                            if "folders" in data:
                                use_folders(data["folders"])
                            else:
                                use_layout(data["layout"])
                        except (OSError, ValueError, TypeError) as error:
                            await websocket.send(json.dumps({"error": f"That didn't work: {error}"}))
                        else:
                            broadcast(server.connections, for_page())
                        continue
                    if "event" in data:
                        code = next(c["code"] for c in layout["controls"] if c.get("event") == data["event"])
                        device.write(e.EV_KEY, code, int(bool(data["pressed"])))
                    elif any(c["type"] == "joystick" and c["stick"] == data.get("stick", "right") for c in layout["controls"]):
                        # Up on the page is negative y, as on most game controllers
                        # (screen y grows downward), so it is written straight through.
                        x_axis, y_axis = STICK_AXES[data.get("stick", "right")]
                        device.write(e.EV_ABS, x_axis, int(clamp(float(data["x"]), -1.0, 1.0) * STICK_MAX))
                        device.write(e.EV_ABS, y_axis, int(clamp(float(data["y"]), -1.0, 1.0) * STICK_MAX))
                    else:
                        continue
                except (ValueError, TypeError, KeyError, StopIteration):
                    continue  # not JSON, or not a control this layout has
                device.syn()
        except ConnectionClosed:
            pass
        finally:
            print("Browser disconnected, re-centering")
            center_joystick(device, layout)

    try:
        async with serve(handle_browser_connection, host, port, process_request=process_request) as server:
            watcher = asyncio.create_task(watch_program())
            try:
                yield server
            finally:
                watcher.cancel()
    finally:
        center_joystick(device, layout)
        device.close()


PROGRAM_GONE = 3  # seconds without a program before the page stops showing "connected"


def being_read(device):
    """Whether another program has the virtual device open: one of this user's, others' can't be seen."""
    path = getattr(device.device, "path", None)  # None if evdev couldn't find its own device
    for pid in filter(str.isdigit, os.listdir("/proc")):
        if path is None or int(pid) == os.getpid():
            continue
        try:
            if any(os.readlink(fd.path) == path for fd in os.scandir(f"/proc/{pid}/fd")):
                return True
        except OSError:
            pass  # another user's program, or it just ended
    return False


def full(text):
    """The path someone typed, such as ~/gamepad/layouts. Without a / or ~ in front it's in the home folder."""
    try:
        return Path(os.path.normpath(Path.home() / Path(text).expanduser()))
    except RuntimeError:
        raise ValueError(f"There's no folder {text}")


def short(path):
    """A path with ~ for the home folder, so what's saved still works when the user is renamed."""
    path = Path(path).absolute()
    return f"~/{path.relative_to(Path.home())}" if path.is_relative_to(Path.home()) else str(path)


def layout_files(folder):
    """The names of the layout files in a folder: none if it isn't there or may not be read."""
    try:
        return sorted(p.name for p in full(folder).iterdir() if p.suffix in (".yaml", ".yml") and p.is_file())
    except (OSError, ValueError):
        return []


def check_folders(folders):
    """The folders typed in the page's settings, tidied up. ValueError says what's wrong with them."""
    if not isinstance(folders, list) or not all(isinstance(f, str) for f in folders):
        raise ValueError("The folders must be a list of names")
    folders = list(dict.fromkeys(short(full(f.strip())) for f in folders if f.strip()))
    if not 1 <= len(folders) <= 20:
        raise ValueError("There must be 1 to 20 folders")
    for folder in folders:
        if not (os.path.isdir(full(folder)) and os.access(full(folder), os.R_OK | os.X_OK)):
            raise ValueError(f"There's no folder {folder}, or it can't be read")
    return folders


def settings_file():
    """Where the page's choices are kept (start.sh sets it), or None when run by hand."""
    folder = os.environ.get("STATE_DIRECTORY")
    return Path(folder) / "settings.json" if folder else None


def read_settings():
    """{"layout": the file picked last, "folders": where to look for layouts}, each only once it's been chosen."""
    try:
        settings = json.loads(settings_file().read_text()) if settings_file() else {}
        return settings if isinstance(settings, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(**changes):
    if not settings_file():
        return
    try:
        new = settings_file().with_suffix(".new")  # a power cut leaves the old one or the new one, not half
        new.write_text(json.dumps({**read_settings(), **changes}, indent=2))
        new.replace(settings_file())
    except OSError as error:
        print(f"Can't remember this for the next start: {error}")


def starting_layout(default):
    """
    Run by hand: the layout asked for. On a robot: the first one that works of the one picked last time, the
    default, the others in the folders and our own, so a mistake in a layout never leaves the robot without a gamepad.
    """
    if not settings_file():
        return Path(default)
    settings = read_settings()
    paths = [full(f) / name for f in settings.get("folders") or [short(Path(default).parent)] for name in layout_files(f)]
    paths.sort(key=lambda path: path != Path(default))
    if settings.get("layout"):
        paths.insert(0, full(settings["layout"]))
    for path in paths:
        try:
            json.dumps(load_layout(path))
            return path
        except (OSError, ValueError, TypeError) as error:
            print(f"Can't use {path}: {error}")
    return HERE / "examples" / "joystick.yaml"


async def main():
    parser = argparse.ArgumentParser(description="Dot Gamepad: a phone gamepad webpage that drives a virtual input device.")
    parser.add_argument("layout", nargs="?", default=HERE / "examples" / "joystick.yaml", help="layout YAML file (default: examples/joystick.yaml)")
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all)")
    parser.add_argument("--port", type=int, default=8085, help="port to listen on (default: 8085)")
    args = parser.parse_args()

    path = starting_layout(args.layout)
    try:
        load_layout(path)
    except (OSError, ValueError) as error:
        raise SystemExit(f"Can't use the layout: {error}")

    async with gamepad_server(path, args.host, args.port):
        print(f"Virtual gamepad created: {DEVICE_NAME} ({path})")
        print(f"Gamepad page: http://<this-device-ip>:{args.port}/")
        await asyncio.Future()  # run forever


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
