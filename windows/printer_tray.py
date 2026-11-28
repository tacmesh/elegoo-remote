#!/usr/bin/env python3
"""Windows tray app for Elegoo SDCP resin printers, the counterpart of the macOS menu bar app.

Install: pip install -r requirements.txt
Run:     pythonw printer_tray.py          (python printer_tray.py --help lists the test options)
"""
import sys

from elegoo_tray.app import main

if __name__ == "__main__":
    sys.exit(main())
