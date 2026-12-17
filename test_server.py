"""Self-check for server.py with a fake input device: python3 test_server.py prints "ok"."""

import asyncio
import json
import urllib.request
from pathlib import Path

from evdev import ecodes as e
from websockets.asyncio.client import connect

import server


class FakeDevice:
    def __init__(self, layout):
        self.joystick = any(c["type"] == "joystick" for c in layout["controls"])
        self.writes = []

    def capabilities(self):
        return {e.EV_ABS: []} if self.joystick else {}

    def write(self, *event):
        self.writes.append(event)

    def syn(self):
        self.writes.append("syn")


for path in Path("layouts").glob("*.yaml"):
    server.load_layout(path)  # every example layout is valid

forward = server.load_layout("layouts/forward.yaml")
assert [c["code"] for c in forward["controls"]] == [e.BTN_TRIGGER_HAPPY1, e.BTN_TRIGGER_HAPPY2]

bad = Path(__file__).parent / "bad-layout.yaml.tmp"
for text in ("controls: []", "controls: [{type: button, x: 1, y: 1, size: 1}]",
             "controls: [{type: button, event: A, icon: sideways, x: 1, y: 1, size: 1}]",
             "controls: [{type: button, event: A, x: 1, y: 1, size: 1}, {type: button, event: A, x: 1, y: 1, size: 1}]"):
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
    device = FakeDevice(layout)
    async with server.gamepad_server(layout, device, "127.0.0.1", 0) as running:
        port = running.sockets[0].getsockname()[1]
        content_type, page = await asyncio.to_thread(get, port, "/")
        assert content_type.startswith("text/html") and "<title>" in page
        content_type, body = await asyncio.to_thread(get, port, "/layout.json")
        assert content_type == "application/json" and json.loads(body) == layout
        async with connect(f"ws://127.0.0.1:{port}/ws") as ws:
            for message in messages:
                await ws.send(message)
            await asyncio.sleep(0.2)
            assert device.writes == expected, device.writes
        await asyncio.sleep(0.2)
        assert device.writes[-1] == "syn" and len(device.writes) > len(expected)  # released on disconnect


asyncio.run(check("layouts/forward.yaml",
                  ['{"event": "RIGHT_FORWARD", "pressed": true}', '{"event": "NOPE", "pressed": true}', "junk", '{"x": 1, "y": 0}'],
                  [(e.EV_KEY, e.BTN_TRIGGER_HAPPY2, 1), "syn"]))
asyncio.run(check("layouts/joystick.yaml",
                  ['{"x": 2, "y": -0.5}', '{"event": "LEFT_FORWARD", "pressed": true}'],
                  [(e.EV_ABS, e.ABS_RX, 32767), (e.EV_ABS, e.ABS_RY, -16383), "syn"]))
print("ok")
