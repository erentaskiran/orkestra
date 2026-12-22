#!/usr/bin/env python3
"""ork: orkestra's state and git tool. The code is in the package orkloop beside this file; orkloop/cli.py starts it."""
import os
import sys

if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from orkloop.cli import main
from orkloop.state import core

core.load_env(__file__)


if __name__ == "__main__":
    sys.exit(main())
