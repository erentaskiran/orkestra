#!/bin/sh
ork=/usr/lib/orkestra-desktop/ork
if [ -d "$ork" ]; then find "$ork" -depth -name __pycache__ -exec rm -rf {} + || true; fi
