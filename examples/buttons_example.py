# Start the server with a button layout first: python3 server.py layouts/forward.yaml
import time

from dot_gamepad import Gamepad

controller = Gamepad()

while True:
    print("left:", controller.is_pressed("LEFT_FORWARD"), "right:", controller.is_pressed("RIGHT_FORWARD"))
    time.sleep(0.1)
