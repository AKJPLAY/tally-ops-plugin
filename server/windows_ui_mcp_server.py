"""Local Windows UI Automation MCP Server (0 Colab units, DPI-aware Win32)."""
import ctypes
import os
import subprocess
import time
from ctypes import wintypes
from typing import Optional

from mcp.server.fastmcp import FastMCP
from PIL import ImageGrab

ctypes.windll.user32.SetProcessDPIAware()
user32 = ctypes.windll.user32

mcp = FastMCP("windows-ui-local")

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

VK_MAP = {
    "backspace": 0x08, "tab": 0x09, "enter": 0x0D, "esc": 0x1B, "space": 0x20,
    "pageup": 0x21, "pagedown": 0x22, "end": 0x23, "home": 0x24,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "delete": 0x2E,
}

class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]

class INPUT(ctypes.Structure):
    class _I(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]
    _anonymous_ = ("_i",)
    _fields_ = [("type", wintypes.DWORD), ("_i", _I)]

def _send_vk(vk: int, ctrl: bool = False):
    def _k(v, flags=0):
        inp = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=v, wScan=0, dwFlags=flags, time=0, dwExtraInfo=None))
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
    if ctrl:
        _k(0x11, 0)
    _k(vk, 0)
    _k(vk, KEYEVENTF_KEYUP)
    if ctrl:
        _k(0x11, KEYEVENTF_KEYUP)
    time.sleep(0.06)

def _type_unicode(text: str):
    for ch in text:
        code = ord(ch)
        down = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=None))
        up = INPUT(type=INPUT_KEYBOARD, ki=KEYBDINPUT(wVk=0, wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=None))
        user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(INPUT))
        user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(INPUT))
        time.sleep(0.012)

@mcp.tool()
def win_list_windows(filter_text: str = "") -> list[dict]:
    """List visible Windows applications with their hwnd, title, and bounding rect."""
    results = []
    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lp):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                title = buf.value
                if not filter_text or filter_text.lower() in title.lower():
                    rect = wintypes.RECT()
                    user32.GetWindowRect(hwnd, ctypes.byref(rect))
                    results.append({
                        "hwnd": hwnd,
                        "title": title,
                        "left": rect.left, "top": rect.top,
                        "width": rect.right - rect.left, "height": rect.bottom - rect.top,
                    })
        return True
    user32.EnumWindows(cb, 0)
    return results

@mcp.tool()
def win_focus_window(hwnd: int, maximize: bool = False) -> dict:
    """Bring a window to the foreground (and optionally maximize it)."""
    user32.ShowWindow(hwnd, 3 if maximize else 9)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.4)
    return {"ok": True, "hwnd": hwnd, "maximized": maximize}

@mcp.tool()
def win_capture_screen(output_path: str, hwnd: Optional[int] = None, maximize: bool = False) -> dict:
    """Capture the full screen (optionally focusing a window first) and save as JPEG."""
    if hwnd is not None:
        user32.ShowWindow(hwnd, 3 if maximize else 9)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.5)
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    img = ImageGrab.grab()
    img.save(output_path, "JPEG", quality=85)
    return {"ok": True, "path": output_path, "width": img.size[0], "height": img.size[1]}

@mcp.tool()
def win_click(x: int, y: int, clicks: int = 1, delay_sec: float = 0.2) -> dict:
    """Click or double-click at physical screen coordinates (x, y)."""
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.06)
    for _ in range(clicks):
        user32.mouse_event(2, 0, 0, 0, 0)
        user32.mouse_event(4, 0, 0, 0, 0)
        time.sleep(0.05)
    time.sleep(delay_sec)
    return {"ok": True, "x": x, "y": y, "clicks": clicks}

@mcp.tool()
def win_type(text: str, x: Optional[int] = None, y: Optional[int] = None, clear_first: bool = False, press_enter: bool = False) -> dict:
    """Type Unicode text (optionally clicking (x, y) and clearing with Ctrl+A + Backspace first)."""
    if x is not None and y is not None:
        win_click(x, y, clicks=1, delay_sec=0.12)
    if clear_first:
        _send_vk(0x41, ctrl=True)
        _send_vk(0x08)
    _type_unicode(text)
    if press_enter:
        _send_vk(0x0D)
    return {"ok": True, "typed_len": len(text)}

@mcp.tool()
def win_key(key_name: str, ctrl: bool = False, repeat: int = 1) -> dict:
    """Press a named key (enter, tab, esc, up, down, left, right, home, end, pageup, pagedown, backspace, delete) or single letter with ctrl=True."""
    k = key_name.lower()
    vk = VK_MAP.get(k)
    if vk is None and len(k) == 1:
        vk = ord(k.upper())
    if vk is None:
        return {"ok": False, "error": f"Unknown key: {key_name}"}
    for _ in range(repeat):
        _send_vk(vk, ctrl=ctrl)
    return {"ok": True, "key": key_name, "ctrl": ctrl, "repeat": repeat}

@mcp.tool()
def win_scroll(x: int, y: int, delta: int = -360, steps: int = 1) -> dict:
    """Scroll mouse wheel at (x, y). Negative delta scrolls down, positive scrolls up."""
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    for _ in range(steps):
        user32.mouse_event(0x0800, 0, 0, int(delta), 0)
        time.sleep(0.12)
    return {"ok": True, "x": x, "y": y, "delta": delta, "steps": steps}

if __name__ == "__main__":
    mcp.run()
