#!/bin/bash -e
# Runs the gamepad on a Dot robot (dot-gamepad.service) with the layouts in ~/gamepad/layouts, where VS Code can edit them.
# As root (systemd), it runs itself as the robot's user, whose home folder it is: the first one, as dot-backup
# picks. Looked up at every start, so it follows when that user is renamed or replaced.
if [ "$(id -u)" = 0 ]; then
  IFS=: read -r user _ _ gid _ home _ < <(getent passwd | awk -F: '$3 >= 1000 && $3 < 60000' | sort -t: -k3 -n) ||
    { echo "There's no user on this robot to run the gamepad as."; exit 1; }
  exec setpriv --reuid="$user" --regid="$gid" --init-groups env HOME="$home" USER="$user" /bin/bash "$0" "$@"
fi

here=$(dirname "$(readlink -f "$0")")
layouts=$HOME/gamepad/layouts
export STATE_DIRECTORY=$HOME/.local/state/dot-gamepad  # what's picked on the page
mkdir -p "$HOME/gamepad" "$STATE_DIRECTORY"
# The first time: examples to look at and copy, and a folder for the layouts to use, with one to start with
[ -d "$HOME/gamepad/examples" ] || cp -R "$here/examples" "$HOME/gamepad/examples"
[ -d "$layouts" ] || { mkdir "$layouts"; cp "$here/examples/joystick.yaml" "$layouts/"; }
# -s: not the user's own pip packages, which may be other versions
exec /usr/bin/python3 -s "$here/server.py" --host 127.0.0.1 "$@" "$layouts/joystick.yaml"
