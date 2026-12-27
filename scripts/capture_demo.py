"""Launch demo-multiround.cmd in a console window, keep it on top, crop-screenshot it."""

import ctypes
import ctypes.wintypes as wt
import os
import subprocess
import sys
import time

from PIL import ImageGrab

CMD = r"C:\Users\Administrator\dsh-mini\demo-multiround.cmd"
OUT = r"C:\Users\Administrator\Downloads\demo_multiround_screenshot.png"
TITLE_PART = "multi-round demo"

user32 = ctypes.windll.user32
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
user32.SetWindowPos.restype = ctypes.c_bool
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = ctypes.c_bool
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = ctypes.c_bool

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass


def find_window():
    hwnds = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    def cb(hwnd, lparam):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if TITLE_PART in buf.value:
                hwnds.append(hwnd)
        return True

    user32.EnumWindows(cb, 0)
    return hwnds[0] if hwnds else None


def set_top(hwnd, top: bool):
    user32.SetWindowPos(
        hwnd,
        wt.HWND(-1 if top else -2),
        0, 0, 0, 0,
        0x0002 | 0x0001 | 0x0040,  # NOMOVE | NOSIZE | SHOWWINDOW
    )


def main():
    run_seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 11.0
    attach = len(sys.argv) > 2 and sys.argv[2] == "attach"
    if not attach:
        # "start" spawns a fresh console whose stdin is the real console,
        # so the trailing `pause` in the demo keeps the window open.
        subprocess.Popen(
            ["cmd", "/c", "start", "", "cmd", "/k", CMD],
            creationflags=subprocess.DETACHED_PROCESS,
            close_fds=True,
        )
    hwnd = None
    for _ in range(40):
        time.sleep(0.15)
        hwnd = find_window()
        if hwnd:
            break
    if not hwnd:
        print("window not found")
        sys.exit(1)
    print("hwnd", hwnd)
    set_top(hwnd, True)
    user32.SetForegroundWindow(hwnd)
    time.sleep(run_seconds)
    if not user32.IsWindow(hwnd):
        print("window vanished")
        sys.exit(1)
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    print("rect", rect.left, rect.top, rect.right, rect.bottom)
    if rect.right <= rect.left:
        print("bad rect")
        sys.exit(1)
    img = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom))
    img.save(OUT)
    set_top(hwnd, False)
    print("saved", OUT, img.size)


if __name__ == "__main__":
    main()
