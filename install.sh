#!/bin/sh
# Preflight kit installer for macOS and Linux.
#   ./install.sh --dry-run     show what would change, change nothing
#   ./install.sh               install (backs up your settings first)
# Run it yourself in a normal terminal. The real work is in install.py.
here=$(cd "$(dirname "$0")" && pwd)
for py in python3 python; do
  if command -v "$py" >/dev/null 2>&1; then
    exec "$py" "$here/install.py" "$@"
  fi
done
echo "Python 3 is needed (the guard is a Python script). Install it from https://www.python.org/ and run this again." >&2
exit 1
