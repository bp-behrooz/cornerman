"""Reference pty host for Cornerman. Standard library only.

    python3 daemon/cornerman.py [port] [host]
"""

import os
import sys

_DAEMON_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT_DIR = os.path.dirname(_DAEMON_DIR)
if _DAEMON_DIR in sys.path:
    sys.path.remove(_DAEMON_DIR)
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from daemon.http.daemon_server import DaemonServer  # noqa: E402

VERSION = "0.1.0"

if __name__ == "__main__":
    sys.exit(DaemonServer.main(sys.argv, version=VERSION))
