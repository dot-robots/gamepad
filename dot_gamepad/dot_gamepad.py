"""
dot_gamepad.py

This module makes it easy to read the "Dot Gamepad" -- the virtual
gamepad created by server.py: its buttons and its joystick, whichever
the layout file (examples/) gives it.

Example of how to use this module with a joystick:

    from dot_gamepad import Gamepad

    gamepad = Gamepad()

    while True:
        horizontal_position, vertical_position = gamepad.get_joystick_position()
        print("horizontal:", horizontal_position, "vertical:", vertical_position)

And with buttons, by the event names in the layout file:

    while True:
        if gamepad.is_pressed("LEFT_FORWARD"):
            print("left forward is held down")

Both horizontal_position and vertical_position are numbers between
-1.0 and 1.0:
    horizontal_position is -1.0 when the gamepad is pushed all the way
    to the left, 0.0 when it is centered, and 1.0 when it is pushed all
    the way to the right.

    vertical_position is -1.0 when the gamepad is pushed all the way
    up, 0.0 when it is centered, and 1.0 when it is pushed all the way
    down.
"""

import json
import threading
import time
import urllib.request

from evdev import InputDevice, list_devices, ecodes

DEVICE_NAME = "Dot Gamepad"

# Where server.py runs. Its layout says which button is which.
SERVER_URL = "http://127.0.0.1:8085"

# This must match the STICK_MAX value in server.py -- it is the largest
# number the gamepad can report before we convert it into the -1.0 to
# 1.0 range described above.
LARGEST_RAW_GAMEPAD_VALUE = 32767

# Which joystick, and which of its two numbers, each axis is. This must
# match STICK_AXES in server.py. "right" is the one a layout has unless
# it says otherwise.
STICK_OF_AXIS = {
    ecodes.ABS_RX: ("right", 0), ecodes.ABS_RY: ("right", 1),
    ecodes.ABS_X: ("left", 0), ecodes.ABS_Y: ("left", 1),
}


def find_dot_gamepad_device_path():
    """
    Look through every input device connected to this computer and
    return the file path of the one named "Dot Gamepad".

    Returns None if no matching device is found -- for example, if
    server.py has not been started yet.
    """
    for device_path in list_devices():
        device = InputDevice(device_path)
        if device.name == DEVICE_NAME:
            return device_path
    return None


class GamepadNotFoundError(Exception):
    """
    Raised when the "Dot Gamepad" virtual gamepad cannot be
    found. This usually means server.py is not running, or that no
    phone has connected to it yet.
    """
    pass


class Gamepad:
    """
    A simple way to read the current position of the
    "Dot Gamepad" virtual gamepad.

    Behind the scenes, this class starts a background thread that
    continuously listens for new gamepad events and remembers the
    most recent position. This means calling get_joystick_position()
    always returns immediately with the latest known position, without
    needing to wait for a new event to arrive.
    """

    def __init__(self, server_url=SERVER_URL):
        self._server_url = server_url

        # The event name of each button in the layout, by its number.
        self._button_names = {}
        # Every name seen so far. When another layout is picked on the
        # page, the old layout's buttons just count as not pressed.
        self._known_events = set()
        self._pressed_buttons = set()

        # These are the most recently received gamepad positions.
        # They start at 0.0 (centered) until the first event arrives.
        self._stick_positions = {"left": [0.0, 0.0], "right": [0.0, 0.0]}

        # A lock keeps the background thread and the main program from
        # reading and writing these numbers at the exact same time.
        self._position_lock = threading.Lock()

        self._connect()

        self._should_keep_running = True
        self._background_thread = threading.Thread(
            target=self._listen_for_gamepad_events,
            daemon=True,
        )
        self._background_thread.start()

        # Tells server.py, every second, that a program is reading the gamepad: the page shows "connected" only then.
        threading.Thread(target=self._say_hello, daemon=True).start()

    def _connect(self):
        """Open the gamepad's device and ask server.py for its layout."""
        device_path = find_dot_gamepad_device_path()

        if device_path is None:
            raise GamepadNotFoundError(
                "Could not find the 'Dot Gamepad' device. "
                "Please make sure server.py is running on this computer, "
                "and that a phone has opened the gamepad webpage."
            )
        input_device = InputDevice(device_path)

        # The layout tells us each button's event name: the device
        # itself only knows them by number.
        try:
            with urllib.request.urlopen(self._server_url + "/layout.json", timeout=5) as response:
                layout = json.load(response)
        except OSError as error:
            raise GamepadNotFoundError(
                f"Found the 'Dot Gamepad' device, but couldn't ask server.py "
                f"at {self._server_url} for its layout: {error}"
            )
        self._button_names = {
            control["code"]: control["event"]
            for control in layout["controls"]
            if control["type"] == "button"
        }
        self._known_events.update(self._button_names.values())
        self._input_device = input_device

    def _say_hello(self):
        while self._should_keep_running:
            try:
                urllib.request.urlopen(self._server_url + "/program", timeout=2).close()
            except OSError:
                pass  # server.py is restarting: the next second tries again
            time.sleep(1)

    def _listen_for_gamepad_events(self):
        """
        This method runs in the background for as long as the program
        is running. Every time the gamepad moves, it updates the
        remembered position so that get_joystick_position() can return
        it instantly.
        """
        while self._should_keep_running:
            try:
                self._read_events()
            except OSError:
                # The device disappeared: another layout was picked on
                # the page, or server.py was stopped.
                pass

            # Let go of everything, so a robot doesn't keep driving.
            with self._position_lock:
                self._pressed_buttons.clear()
                self._stick_positions = {"left": [0.0, 0.0], "right": [0.0, 0.0]}

            while self._should_keep_running:
                try:
                    self._connect()
                    break
                except (GamepadNotFoundError, OSError, ValueError):
                    time.sleep(0.5)  # not back yet

    def _read_events(self):
        """Remember each event, until close() or until the device disappears (OSError)."""
        for event in self._input_device.read_loop():
            if not self._should_keep_running:
                break

            if event.type == ecodes.EV_KEY and event.code in self._button_names:
                name = self._button_names[event.code]
                with self._position_lock:
                    if event.value:
                        self._pressed_buttons.add(name)
                    else:
                        self._pressed_buttons.discard(name)
                continue

            if event.type != ecodes.EV_ABS or event.code not in STICK_OF_AXIS:
                continue

            normalized_value = event.value / LARGEST_RAW_GAMEPAD_VALUE

            with self._position_lock:
                stick, which = STICK_OF_AXIS[event.code]
                self._stick_positions[stick][which] = normalized_value

    def get_joystick_position(self, stick="right"):
        """
        Return a joystick's position as a tuple of two numbers:
        (horizontal_position, vertical_position).

        stick is "right" (a layout's joystick unless it says otherwise)
        or "left". Both numbers range from -1.0 to 1.0, where 0.0 means
        centered: also while that joystick isn't on the screen.
        """
        if stick not in ("left", "right"):
            raise ValueError(f"stick must be 'left' or 'right', not {stick!r}")
        with self._position_lock:
            return tuple(self._stick_positions[stick])

    def is_pressed(self, event_name):
        """
        Return True while the button with this event name (from the
        layout file, e.g. "LEFT_FORWARD") is held down.
        """
        if event_name not in self._known_events:
            raise ValueError(f"The gamepad's layout has no button named {event_name!r}")
        with self._position_lock:
            return event_name in self._pressed_buttons

    def get_pressed_buttons(self):
        """Return the event names of every button held down right now, as a set."""
        with self._position_lock:
            return set(self._pressed_buttons)

    def close(self):
        """Stop listening for gamepad events."""
        self._should_keep_running = False


if __name__ == "__main__":
    print("Looking for the Dot Gamepad...")
    gamepad = Gamepad()
    print("Found it! Move the gamepad on your phone.")
    print("Press Control+C to stop.")

    try:
        while True:
            horizontal_position, vertical_position = (
                gamepad.get_joystick_position()
            )
            print(
                f"horizontal: {horizontal_position:+.2f}   "
                f"vertical: {vertical_position:+.2f}   "
                f"pressed: {sorted(gamepad.get_pressed_buttons())}"
            )
            time.sleep(0.1)
    except KeyboardInterrupt:
        pass
    finally:
        gamepad.close()

