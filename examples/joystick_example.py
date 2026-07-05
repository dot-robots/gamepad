from dot_gamepad import Gamepad

controller = Gamepad()

while True:
    horizontal_position, vertical_position = controller.get_joystick_position()
    print(horizontal_position, vertical_position)
