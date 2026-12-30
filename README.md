# Dot Gamepad
Dot Robot Virtual Gamepad: a phone's browser becomes a gamepad for the robot. The page's
buttons and joystick come from a layout YAML file, and drive a virtual input device,
"Dot Gamepad", that programs read with the `dot_gamepad` module.

## Run it

Needs `python3-evdev`, `python3-websockets` (13 or later) and `python3-yaml` (or the same from pip),
and write access to `/dev/uinput` (`99-dot-gamepad.rules` gives it to the `input` group).

```sh
python3 server.py                          # the joystick layout
python3 server.py examples/forward.yaml    # or any layout file
python3 test_server.py                     # prints "ok"; a fake device, no uinput needed
```

Then open `http://<this-device-ip>:8085/` on the phone. Options: `--port 8085`, `--host 127.0.0.1`.

On a Dot robot it's already running: `http://<robot>/gamepad/`, behind the robot's sign-in
(`dot-gamepad.service`, installed by dot-robots/os).

## Layouts

Pick a layout with the menu at the top right of the page. Every open phone switches, programs using `dot_gamepad`
follow along, and a Dot robot remembers the choice.

The settings button at the top left says which folders the menu lists; add or change them there. A Dot robot starts
with `~/gamepad/layouts`, in the home folder of the robot's first user, so you can edit layouts in VS Code. The ones
below are in `~/gamepad/examples`: copy one to `layouts` to use it, or add that folder in the settings. Reload the
page to see new files.

| File | Controls | Event names |
|------|----------|-------------|
| `examples/forward.yaml`  | an up arrow on the left and on the right | `LEFT_FORWARD`, `RIGHT_FORWARD` |
| `examples/tank.yaml`     | up and down on the left and on the right | `LEFT_FORWARD`, `LEFT_BACKWARD`, `RIGHT_FORWARD`, `RIGHT_BACKWARD` |
| `examples/arrows.yaml`   | up, down, left and right in a cross | `UP`, `DOWN`, `LEFT`, `RIGHT` |
| `examples/joystick.yaml` | one joystick | read with `get_joystick_position()` |
| `examples/two_sticks.yaml` | one joystick held upright, a left and a right one turned sideways | `get_joystick_position("right")`, `get_joystick_position("left")` |

```yaml
title: Forward            # the browser tab's title
controls:
  - type: button          # button or joystick (at most two: stick: left and stick: right)
    event: LEFT_FORWARD   # buttons: the name your program sees, unique per layout
    icon: up              # buttons: an arrow, up/down/left/right (leave out to show the event name)
    x: 25                 # center, % of the screen's width
    y: 50                 # center, % of the screen's height
    size: 40              # % of the screen's shorter side
    show: both            # or portrait / landscape: only when the phone is held that way
    landscape: {x: 20}    # another x, y or size when held that way (also portrait:)
```

A joystick's `stick` is `right` (the default) or `left`. Turning the phone lets go of everything and
lays the controls out again.

Several buttons can be held at once (one per finger). When the phone disconnects, every button
is let go and the joystick centered. The server reads a layout when it's picked or the server starts:
after editing the one in use, pick another and then pick it again, or restart the server.

## Read it from a program

```python
from dot_gamepad import Gamepad

gamepad = Gamepad()
gamepad.is_pressed("LEFT_FORWARD")   # True while held
gamepad.get_pressed_buttons()        # e.g. {"LEFT_FORWARD", "RIGHT_FORWARD"}
gamepad.get_joystick_position()      # (horizontal, vertical), each -1.0 to 1.0
```

The page says **connected** only while a program is reading the gamepad: one with a `Gamepad()` (until `close()`), or
one of the same user's that opens the input device itself, such as a ROS node. It goes back to "waiting for a program"
about 3 seconds after that stops.

`Gamepad()` asks the server (`http://127.0.0.1:8085`, or `Gamepad("http://...")`) for the layout,
to know which button is which: on the device they are keys `BTN_TRIGGER_HAPPY1`, `2`, ... in layout
order, and the joystick is the `ABS_RX` and `ABS_RY` axes. `examples/read_gamepad.py` shows it all
(from a clone: `PYTHONPATH=. python3 examples/read_gamepad.py`).
