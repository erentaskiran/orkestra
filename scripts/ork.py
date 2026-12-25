#!/usr/bin/env python3
"""ork.py at a place that stays: aliases, wrappers, hooks and systemd units name it. It runs cli/ork.py, which has the code."""
import os
import runpy

runpy.run_path(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "cli", "ork.py"), run_name=__name__)
