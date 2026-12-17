# Dot Gamepad
Dot Robot Virtual Gamepad: a phone's browser becomes a gamepad for the robot. The page's
buttons and joystick come from a layout YAML file, and drive a virtual input device,
"Dot Gamepad", that programs read with the `dot_gamepad` module.

## Run it

Needs `python3-evdev`, `python3-websockets` (13 or later) and `python3-yaml` (or the same from pip),
and write access to `/dev/uinput` (`99-dot-gamepad.rules` gives it to the `input` group).

```sh
python3 server.py                          # the joystick layout
python3 server.py layouts/forward.yaml     # or any layout file
python3 test_server.py                     # prints "ok"; a fake device, no uinput needed
```

Then open `http://<this-device-ip>:8085/` on the phone. Options: `--port 8085`, `--host 127.0.0.1`.

On a Dot robot it's already running: `http://<robot>/gamepad/`, behind the robot's sign-in
(`dot-gamepad.service`, installed by dot-robots/os; it says how to pick another layout).

## Layouts

| File | Controls | Event names |
|------|----------|-------------|
| `layouts/forward.yaml`  | an up arrow on the left and on the right | `LEFT_FORWARD`, `RIGHT_FORWARD` |
| `layouts/tank.yaml`     | up and down on the left and on the right | `LEFT_FORWARD`, `LEFT_BACKWARD`, `RIGHT_FORWARD`, `RIGHT_BACKWARD` |
| `layouts/arrows.yaml`   | up, down, left and right in a cross | `UP`, `DOWN`, `LEFT`, `RIGHT` |
| `layouts/joystick.yaml` | one joystick | read with `get_joystick_position()` |

```yaml
title: Forward            # the browser tab's title
controls:
  - type: button          # button or joystick (at most one joystick)
    event: LEFT_FORWARD   # buttons: the name your program sees, unique per layout
    icon: up              # buttons: an arrow, up/down/left/right (leave out to show the event name)
    x: 25                 # centre, % of the screen's width
    y: 50                 # centre, % of the screen's height
    size: 40              # % of the screen's shorter side
```

Several buttons can be held at once (one per finger). When the phone disconnects, every button
is let go and the joystick centred. The server reads the layout when it starts: restart it after
editing.

## Read it from a program

```python
from dot_gamepad import Gamepad

gamepad = Gamepad()
gamepad.is_pressed("LEFT_FORWARD")   # True while held
gamepad.get_pressed_buttons()        # e.g. {"LEFT_FORWARD", "RIGHT_FORWARD"}
gamepad.get_joystick_position()      # (horizontal, vertical), each -1.0 to 1.0
```

`Gamepad()` asks the server (`http://127.0.0.1:8085`, or `Gamepad("http://...")`) for the layout,
to know which button is which: on the device they are keys `BTN_TRIGGER_HAPPY1`, `2`, ... in layout
order, and the joystick is the `ABS_RX` and `ABS_RY` axes. See `examples/`.
