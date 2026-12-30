"""Self-check for server.py with a fake input device: python3 test_server.py prints "ok"."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from types import SimpleNamespace

from evdev import ecodes as e
from websockets.asyncio.client import connect

import server


class FakeDevice:
    def __init__(self, layout):
        self.writes = []
        self.closed = False
        self.device = SimpleNamespace(path=device_file.name)
        devices.append(self)

    def close(self):
        self.closed = True

    def write(self, *event):
        self.writes.append(event)

    def syn(self):
        self.writes.append("syn")


devices = []
device_file = tempfile.NamedTemporaryFile()  # stands in for /dev/input/event..
server.make_device = FakeDevice

for path in Path("examples").glob("*.yaml"):
    server.load_layout(path)  # every example layout is valid

forward = server.load_layout("examples/forward.yaml")
assert [c["code"] for c in forward["controls"]] == [e.BTN_TRIGGER_HAPPY1, e.BTN_TRIGGER_HAPPY2]

bad = Path(__file__).parent / "bad-layout.yaml.tmp"
for text in ("controls: []", "controls: [{type: button, x: 1, y: 1, size: 1}]",
             "controls: [{type: button, event: A, icon: sideways, x: 1, y: 1, size: 1}]",
             "controls: [{type: button, event: A, x: 1, y: 1, size: 1}, {type: button, event: A, x: 1, y: 1, size: 1}]",
             "controls: [{type: joystick, x: 1, y: 1, size: 1}, {type: joystick, x: 1, y: 1, size: 1}]",
             "controls: [{type: joystick, stick: middle, x: 1, y: 1, size: 1}]",
             "controls: [{type: joystick, show: upside, x: 1, y: 1, size: 1}]",
             "controls: [{type: joystick, landscape: {x: wide}, x: 1, y: 1, size: 1}]"):
    bad.write_text(text)
    try:
        server.load_layout(bad)
        raise AssertionError(f"accepted {text}")
    except ValueError:
        pass
bad.unlink()


def get(port, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as response:
        return response.headers["Content-Type"], response.read().decode()


async def check(layout_path, messages, expected):
    layout = server.load_layout(layout_path)
    async with server.gamepad_server(layout_path, "127.0.0.1", 0) as running:
        device = devices[-1]
        port = running.sockets[0].getsockname()[1]
        content_type, page = await asyncio.to_thread(get, port, "/")
        assert content_type.startswith("text/html") and "<title>" in page
        content_type, body = await asyncio.to_thread(get, port, "/layout.json")
        assert content_type == "application/json" and json.loads(body) == layout
        async with connect(f"ws://127.0.0.1:{port}/ws") as ws:
            first = json.loads(await ws.recv())
            assert first["layout"] == layout and first["program"] is False  # no Gamepad() yet: not "connected"
            await asyncio.to_thread(urllib.request.urlopen, f"http://127.0.0.1:{port}/program")
            assert json.loads(await asyncio.wait_for(ws.recv(), 2)) == {"program": True}
            for message in messages:
                await ws.send(message)
            await asyncio.sleep(0.2)
            assert device.writes == expected, device.writes
        await asyncio.sleep(0.2)
        assert device.writes[-1] == "syn" and len(device.writes) > len(expected)  # released on disconnect


asyncio.run(check("examples/forward.yaml",
                  ['{"event": "RIGHT_FORWARD", "pressed": true}', '{"event": "NOPE", "pressed": true}', "junk", '{"x": 1, "y": 0}'],
                  [(e.EV_KEY, e.BTN_TRIGGER_HAPPY2, 1), "syn"]))
layout = server.load_layout("examples/two_sticks.yaml")
assert [c["stick"] for c in layout["controls"]] == ["right", "left"] and server.load_layout("examples/joystick.yaml")["controls"][0]["stick"] == "right"
asyncio.run(check("examples/two_sticks.yaml",
                  ['{"x": 1, "y": 0, "stick": "left"}', '{"x": -1, "y": 0}', '{"x": 1, "y": 0, "stick": "nope"}'],
                  [(e.EV_ABS, e.ABS_X, 32767), (e.EV_ABS, e.ABS_Y, 0), "syn", (e.EV_ABS, e.ABS_RX, -32767), (e.EV_ABS, e.ABS_RY, 0), "syn"]))
asyncio.run(check("examples/joystick.yaml",
                  ['{"x": 2, "y": -0.5}', '{"event": "LEFT_FORWARD", "pressed": true}'],
                  [(e.EV_ABS, e.ABS_RX, 32767), (e.EV_ABS, e.ABS_RY, -16383), "syn"]))


async def check_switching():
    with tempfile.TemporaryDirectory() as folder:
        os.environ["STATE_DIRECTORY"] = folder
        layouts = Path(folder) / "layouts"
        layouts.mkdir()
        for name in ("forward.yaml", "joystick.yaml"):
            (layouts / name).write_text((Path("examples") / name).read_text())
        (layouts / "broken.yaml").write_text("SECRET: [")
        (Path(folder) / "outside.yaml").write_text((layouts / "forward.yaml").read_text())
        async with server.gamepad_server(layouts / "joystick.yaml", "127.0.0.1", 0) as running:
            port = running.sockets[0].getsockname()[1]
            url, old = f"ws://127.0.0.1:{port}/ws", devices[-1]
            async with connect(url) as ws, connect(url) as other_phone:
                files = ["broken.yaml", "forward.yaml", "joystick.yaml"]
                for browser in (ws, other_phone):
                    assert json.loads(await browser.recv())["current"] == str(layouts / "joystick.yaml")
                for name in (f"{layouts}/broken.yaml", f"{layouts}/../outside.yaml", "~nobody-here/x.yaml", None):
                    await ws.send(json.dumps({"layout": name}))
                    error = json.loads(await ws.recv())["error"]
                    assert "SECRET" not in error, error
                assert devices[-1] is old and not old.closed
                await ws.send(json.dumps({"layout": f"{layouts}/forward.yaml"}))
                for browser in (ws, other_phone):  # both told, still connected
                    news = json.loads(await asyncio.wait_for(browser.recv(), 5))
                    assert news == {"layout": server.load_layout(layouts / "forward.yaml"), "current": str(layouts / "forward.yaml"),
                                    "folders": [{"folder": str(layouts), "files": files}], "program": False}
                assert old.closed and old.writes[-1] == "syn"  # centered, then gone
                await ws.send('{"event": "RIGHT_FORWARD", "pressed": true}')
                await asyncio.sleep(0.2)
                assert (e.EV_KEY, e.BTN_TRIGGER_HAPPY2, 1) in devices[-1].writes
                # Other folders
                more = Path(folder) / "more"
                more.mkdir()
                (more / "tank.yaml").write_text(Path("examples/tank.yaml").read_text())
                for wrong in ([], ["  "], [f"{folder}/nope"], "x", [1], ["~nobody-here/x"], ["a\0b"]):
                    await ws.send(json.dumps({"folders": wrong}))
                    assert "error" in json.loads(await ws.recv()), wrong
                await ws.send(json.dumps({"folders": [f" {more}/ ", "", str(more), str(layouts)]}))
                news = json.loads(await ws.recv())
                assert news["folders"] == [{"folder": str(more), "files": ["tank.yaml"]}, {"folder": str(layouts), "files": files}]
                assert news["current"] == str(layouts / "forward.yaml")
                await ws.send(json.dumps({"layout": f"{more}/tank.yaml"}))
                assert json.loads(await ws.recv())["layout"]["title"] == "Tank"
                assert server.starting_layout(layouts / "joystick.yaml") == more / "tank.yaml"
                await ws.send(json.dumps({"layout": f"{layouts}/forward.yaml"}))
                await ws.recv()
        server.save_settings(folders=[str(layouts)])
        # The next start uses the picked one, or the default once that's gone
        assert server.starting_layout(layouts / "joystick.yaml") == layouts / "forward.yaml"
        (layouts / "forward.yaml").unlink()
        assert server.starting_layout(layouts / "joystick.yaml") == layouts / "joystick.yaml"
        # The default is broken: another one that works, or ours
        (layouts / "joystick.yaml").write_text("controls: [")
        (layouts / "tank.yaml").write_text(Path("examples/tank.yaml").read_text())
        assert server.starting_layout(layouts / "joystick.yaml") == layouts / "tank.yaml"
        (layouts / "tank.yaml").unlink()
        assert server.starting_layout(layouts / "joystick.yaml") == server.HERE / "examples" / "joystick.yaml"


async def check_program_without_hello():
    """A program that opens the device itself, without dot_gamepad, counts too: until it ends."""
    async with server.gamepad_server("examples/joystick.yaml", "127.0.0.1", 0) as running:
        async with connect(f"ws://127.0.0.1:{running.sockets[0].getsockname()[1]}/ws") as ws:
            assert json.loads(await ws.recv())["program"] is False
            reader = subprocess.Popen([sys.executable, "-c", f"f = open({device_file.name!r}); input()"], stdin=subprocess.PIPE)
            try:
                assert json.loads(await asyncio.wait_for(ws.recv(), 5)) == {"program": True}
            finally:
                reader.communicate(b"\n")
            assert json.loads(await asyncio.wait_for(ws.recv(), 6)) == {"program": False}


asyncio.run(check_program_without_hello())
assert server.short(server.full("gamepad/x/")) == server.short(server.full("~/gamepad/x")) == "~/gamepad/x"
asyncio.run(check_switching())
print("ok")
