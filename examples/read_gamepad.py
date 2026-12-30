"""
Shows what the phone gamepad is doing. Open the gamepad page on your phone, then run this:

    python3 read_gamepad.py

It works with any layout. Press Control+C to stop.
"""

import sys
import time

sys.path.append("/opt/dot/gamepad")  # where a Dot robot keeps dot_gamepad
from dot_gamepad import Gamepad

gamepad = Gamepad()

try:
    while True:
        # The joystick: each number is -1.0 to 1.0, and 0.0 in the middle. Up is negative.
        # (The right one: a layout's joystick unless it says stick: left. The left one: get_joystick_position("left").)
        horizontal, vertical = gamepad.get_joystick_position()

        # The buttons held down right now, by the 'event' names in the layout file
        buttons = gamepad.get_pressed_buttons()

        print(f"joystick: {horizontal:+.2f} {vertical:+.2f}   buttons: {', '.join(sorted(buttons)) or 'none'}")

        # Your own code could go here, for example:
        if "LEFT_FORWARD" in buttons:
            print("Left wheel forward!")

        time.sleep(0.1)
except KeyboardInterrupt:
    pass
