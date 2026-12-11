#!/bin/sh
# Runs the bridge with the system interpreter, which has python-evdev.
# (A virtualenv's python3 on PATH usually does not.)
here=$(dirname "$(readlink -f "$0")")
cd "$here" && exec /usr/bin/python3 -m wheelbridge "$@"
