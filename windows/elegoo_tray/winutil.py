"""Small Windows-specific helpers."""
from __future__ import annotations

import ctypes
import subprocess
import sys
import winreg
from ctypes import wintypes
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "ElegooPrinter"


def round_corners(widget) -> None:
    """Asks Windows 11 for rounded corners and a shadow on a frameless window. Does nothing on Windows 10."""
    try:
        preference = ctypes.c_int(2)  # DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(int(widget.winId())), 33, ctypes.byref(preference), ctypes.sizeof(preference))
    except (OSError, AttributeError):
        pass


def launch_command() -> str:
    """Command line that starts this app without a console window."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    script = Path(__file__).resolve().parent.parent / "printer_tray.py"
    return f'"{windowless if windowless.exists() else python}" "{script}"'


def launch_at_login() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, RUN_NAME)[0])
    except OSError:
        return False


def set_launch_at_login(on: bool) -> None:
    """Raises OSError if the registry refuses."""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if on:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(key, RUN_NAME)
            except FileNotFoundError:
                pass


def reveal(path: Path) -> None:
    """Opens Explorer with the file selected."""
    subprocess.Popen(["explorer", f"/select,{path}"])
