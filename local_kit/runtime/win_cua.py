#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Windows Desktop UI Automation & Input Helper (win_cua.py)
Provides window enumeration, occluded-friendly PrintWindow screenshots,
Windows UI Automation tree inspection via win_uia.ps1, and SendInput control
with safety blocks matching desktop automation best practices.
"""

import ctypes
from ctypes import wintypes
import json
import os
import pathlib
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Optional, Tuple

import win32api
import win32con
import win32gui
import win32process
import win32ui
from PIL import Image

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
WIN_UIA_PS1 = SCRIPT_DIR / "win_uia.ps1"

# Processes that must never be automated via GUI CUA for safety
BLOCKED_PROCESSES = {
    "windowsterminal.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "consent.exe",
    "credentialuibroker.exe",
    "lockapp.exe",
    "sechealthui.exe",
    "keepass.exe",
    "1password.exe",
    "bitwarden.exe",
}

BLOCKED_TITLE_KEYWORDS = (
    "windows security",
    "user account control",
    "windows powershell",
    "command prompt",
    "administrator: ",
    "1password",
    "bitwarden",
    "keepass",
)

# Make process DPI-aware so GetWindowRect / SendInput coordinates stay consistent
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _get_process_name(pid: int) -> str:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if ctypes.windll.kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return pathlib.Path(buf.value).name.lower()
        return ""
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def _check_window_safety(hwnd: int) -> Tuple[bool, str]:
    if not win32gui.IsWindow(hwnd):
        return False, f"Invalid window handle: {hwnd}"
    title = (win32gui.GetWindowText(hwnd) or "").strip()
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    proc_name = _get_process_name(pid)
    if proc_name in BLOCKED_PROCESSES:
        return False, f"Blocked process for GUI safety: {proc_name}"
    low_title = title.lower()
    for kw in BLOCKED_TITLE_KEYWORDS:
        if kw in low_title:
            return False, f"Blocked window title for GUI safety: {title}"
    return True, proc_name


def list_windows(filter_query: str = "") -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []
    q = (filter_query or "").strip().lower()

    def enum_cb(hwnd: int, _lparam: Any) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = (win32gui.GetWindowText(hwnd) or "").strip()
        if not title:
            return
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        w = right - left
        h = bottom - top
        if w <= 20 or h <= 20:
            return
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        proc = _get_process_name(pid)
        if q and q not in title.lower() and q not in proc:
            return
        results.append(
            {
                "hwnd": hwnd,
                "pid": pid,
                "process": proc,
                "title": title[:160],
                "rect": [left, top, w, h],
                "minimized": bool(win32gui.IsIconic(hwnd)),
            }
        )

    win32gui.EnumWindows(enum_cb, None)
    return results


def activate_window(hwnd: int) -> Dict[str, Any]:
    ok, info = _check_window_safety(hwnd)
    if not ok:
        return {"ok": False, "error": info}
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.15)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        try:
            fg_hwnd = win32gui.GetForegroundWindow()
            cur_tid = win32api.GetCurrentThreadId()
            fg_tid = win32process.GetWindowThreadProcessId(fg_hwnd)[0] if fg_hwnd else 0
            if fg_tid and fg_tid != cur_tid:
                ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, True)
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
            if fg_tid and fg_tid != cur_tid:
                ctypes.windll.user32.AttachThreadInput(cur_tid, fg_tid, False)
        except Exception as exc:
            return {"ok": False, "error": f"Failed to focus window {hwnd}: {exc}"}
    time.sleep(0.1)
    return {"ok": True, "hwnd": hwnd, "title": win32gui.GetWindowText(hwnd)}


def launch_app(target: str) -> Dict[str, Any]:
    low = (target or "").lower()
    if any(b.replace(".exe", "") in low for b in ("cmd.exe", "powershell", "pwsh", "wt.exe")):
        return {"ok": False, "error": "Launching terminal apps via GUI CUA is blocked by safety policy."}
    proc = subprocess.Popen([target], shell=False)
    time.sleep(1.0)
    return {"ok": True, "pid": proc.pid, "target": target}


def capture_window_screenshot(hwnd: int, out_path: Optional[str] = None) -> Dict[str, Any]:
    ok, info = _check_window_safety(hwnd)
    if not ok:
        return {"ok": False, "error": info}
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.2)

    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width = max(1, right - left)
    height = max(1, bottom - top)

    if not out_path:
        fd, out_path = tempfile.mkstemp(prefix="win_cua_", suffix=".png")
        os.close(fd)

    hwnd_dc = win32gui.GetWindowDC(hwnd)
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    save_bitmap = win32ui.CreateBitmap()
    save_bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
    save_dc.SelectObject(save_bitmap)

    # PW_RENDERFULLCONTENT = 2 allows capturing DirectComposition/Chromium/Edge windows even if occluded
    res = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)
    if res != 1:
        res = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 0)

    bmpinfo = save_bitmap.GetInfo()
    bmpstr = save_bitmap.GetBitmapBits(True)
    img = Image.frombuffer("RGB", (bmpinfo["bmWidth"], bmpinfo["bmHeight"]), bmpstr, "raw", "BGRX", 0, 1)

    win32gui.DeleteObject(save_bitmap.GetHandle())
    save_dc.DeleteDC()
    mfc_dc.DeleteDC()
    win32gui.ReleaseDC(hwnd, hwnd_dc)

    img.save(out_path, format="PNG")
    return {
        "ok": True,
        "hwnd": hwnd,
        "path": out_path,
        "width": width,
        "height": height,
        "origin_x": left,
        "origin_y": top,
        "print_window_result": res,
    }


def _run_uia(action: str, hwnd: int, max_depth: int = 5, max_nodes: int = 120, target_index: int = -1, value: str = "") -> Dict[str, Any]:
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(WIN_UIA_PS1),
        "-Action",
        action,
        "-Hwnd",
        str(hwnd),
        "-MaxDepth",
        str(max_depth),
        "-MaxNodes",
        str(max_nodes),
        "-TargetIndex",
        str(target_index),
        "-Value",
        value,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=25)
    raw = (proc.stdout or "").strip()
    if raw:
        try:
            return json.loads(raw.splitlines()[-1])
        except Exception:
            pass
    return {"ok": False, "error": proc.stderr or raw or f"PowerShell exited {proc.returncode}"}


def inspect_window_uia(hwnd: int, max_depth: int = 5, max_nodes: int = 120) -> Dict[str, Any]:
    ok, info = _check_window_safety(hwnd)
    if not ok:
        return {"ok": False, "error": info}
    res = _run_uia("inspect_tree", hwnd, max_depth=max_depth, max_nodes=max_nodes)
    if isinstance(res.get("nodes"), dict):
        res["nodes"] = [res["nodes"]]
        res["count"] = len(res["nodes"])
    return res


# ---------------------------------------------------------------------------
# SendInput structs for reliable mouse + Unicode keyboard input
# ---------------------------------------------------------------------------
ULONG_PTR = ctypes.POINTER(ctypes.c_ulong)


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000


def _to_virtual_abs(screen_x: int, screen_y: int) -> Tuple[int, int]:
    vx = win32api.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
    vy = win32api.GetSystemMetrics(77)   # SM_YVIRTUALSCREEN
    vw = max(2, win32api.GetSystemMetrics(78))  # SM_CXVIRTUALSCREEN
    vh = max(2, win32api.GetSystemMetrics(79))  # SM_CYVIRTUALSCREEN
    abs_x = int((screen_x - vx) * 65535 / (vw - 1))
    abs_y = int((screen_y - vy) * 65535 / (vh - 1))
    return abs_x, abs_y


def _send_inputs(inputs: List[INPUT]) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    ctypes.windll.user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def click_screen_xy(hwnd: int, screen_x: int, screen_y: int, button: str = "left", clicks: int = 1) -> Dict[str, Any]:
    act = activate_window(hwnd)
    if not act.get("ok"):
        return act
    abs_x, abs_y = _to_virtual_abs(screen_x, screen_y)

    if button == "right":
        down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
    else:
        down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP

    move = INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(dx=abs_x, dy=abs_y, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)))
    _send_inputs([move])
    time.sleep(0.05)
    for _ in range(max(1, clicks)):
        dn = INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(dwFlags=down_flag)))
        up = INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(dwFlags=up_flag)))
        _send_inputs([dn, up])
        time.sleep(0.05)
    return {"ok": True, "hwnd": hwnd, "screen_x": screen_x, "screen_y": screen_y, "button": button, "clicks": clicks}


def click_window_relative(hwnd: int, rel_x: int, rel_y: int, button: str = "left", clicks: int = 1) -> Dict[str, Any]:
    ok, info = _check_window_safety(hwnd)
    if not ok:
        return {"ok": False, "error": info}
    left, top, _, _ = win32gui.GetWindowRect(hwnd)
    return click_screen_xy(hwnd, left + int(rel_x), top + int(rel_y), button=button, clicks=clicks)


def click_element_index(hwnd: int, index: int, button: str = "left", clicks: int = 1, max_depth: int = 5, max_nodes: int = 120) -> Dict[str, Any]:
    ok, info = _check_window_safety(hwnd)
    if not ok:
        return {"ok": False, "error": info}
    if button == "left" and clicks == 1:
        res = _run_uia("invoke_index", hwnd, max_depth=max_depth, max_nodes=max_nodes, target_index=index)
        if not res.get("ok"):
            return res
        if res.get("invoked_pattern"):
            return {"ok": True, "method": "UIA_Pattern", "name": res.get("name"), "control_type": res.get("control_type")}
        center = res.get("center")
        if center and len(center) == 2:
            return click_screen_xy(hwnd, int(center[0]), int(center[1]), button=button, clicks=clicks)
        return {"ok": False, "error": "Element has no bounding center"}
    tree = inspect_window_uia(hwnd, max_depth=max_depth, max_nodes=max_nodes)
    if not tree.get("ok"):
        return tree
    node = next((n for n in tree.get("nodes", []) if n["index"] == index), None)
    if not node or not node.get("center"):
        return {"ok": False, "error": f"Element index {index} not found or has no coordinates"}
    cx, cy = node["center"]
    return click_screen_xy(hwnd, int(cx), int(cy), button=button, clicks=clicks)


def set_value_index(hwnd: int, index: int, value: str, max_depth: int = 5, max_nodes: int = 120) -> Dict[str, Any]:
    ok, info = _check_window_safety(hwnd)
    if not ok:
        return {"ok": False, "error": info}
    return _run_uia("set_value_index", hwnd, max_depth=max_depth, max_nodes=max_nodes, target_index=index, value=value)


def type_text(hwnd: int, text: str) -> Dict[str, Any]:
    act = activate_window(hwnd)
    if not act.get("ok"):
        return act
    inputs: List[INPUT] = []
    for ch in text:
        code = ord(ch)
        if ch == "\n":
            inputs.append(INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wVk=win32con.VK_RETURN))))
            inputs.append(INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wVk=win32con.VK_RETURN, dwFlags=KEYEVENTF_KEYUP))))
        else:
            inputs.append(INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wScan=code, dwFlags=KEYEVENTF_UNICODE))))
            inputs.append(INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wScan=code, dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))))
    if inputs:
        _send_inputs(inputs)
    return {"ok": True, "hwnd": hwnd, "typed_chars": len(text)}


VK_MAP = {
    "enter": win32con.VK_RETURN,
    "return": win32con.VK_RETURN,
    "tab": win32con.VK_TAB,
    "escape": win32con.VK_ESCAPE,
    "esc": win32con.VK_ESCAPE,
    "space": win32con.VK_SPACE,
    "backspace": win32con.VK_BACK,
    "delete": win32con.VK_DELETE,
    "up": win32con.VK_UP,
    "down": win32con.VK_DOWN,
    "left": win32con.VK_LEFT,
    "right": win32con.VK_RIGHT,
    "home": win32con.VK_HOME,
    "end": win32con.VK_END,
    "pageup": win32con.VK_PRIOR,
    "pagedown": win32con.VK_NEXT,
    "ctrl": win32con.VK_CONTROL,
    "control": win32con.VK_CONTROL,
    "alt": win32con.VK_MENU,
    "shift": win32con.VK_SHIFT,
    "f1": win32con.VK_F1,
    "f2": win32con.VK_F2,
    "f3": win32con.VK_F3,
    "f4": win32con.VK_F4,
    "f5": win32con.VK_F5,
    "f6": win32con.VK_F6,
    "f7": win32con.VK_F7,
    "f8": win32con.VK_F8,
    "f9": win32con.VK_F9,
    "f10": win32con.VK_F10,
    "f11": win32con.VK_F11,
    "f12": win32con.VK_F12,
}


def press_key(hwnd: int, key_chord: str) -> Dict[str, Any]:
    parts = [p.strip().lower() for p in (key_chord or "").split("+") if p.strip()]
    if any(p in ("win", "windows", "meta", "super", "os", "cmd") for p in parts):
        return {"ok": False, "error": "Windows/Meta key shortcuts are blocked by safety policy."}
    act = activate_window(hwnd)
    if not act.get("ok"):
        return act

    vks: List[int] = []
    for p in parts:
        if p in VK_MAP:
            vks.append(VK_MAP[p])
        elif len(p) == 1 and p.isalnum():
            vks.append(ord(p.upper()))
        else:
            return {"ok": False, "error": f"Unsupported key token: {p}"}
    if not vks:
        return {"ok": False, "error": "Empty key chord"}

    inputs: List[INPUT] = []
    for vk in vks:
        inputs.append(INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk))))
    for vk in reversed(vks):
        inputs.append(INPUT(type=INPUT_KEYBOARD, union=_INPUT_UNION(ki=KEYBDINPUT(wVk=vk, dwFlags=KEYEVENTF_KEYUP))))
    _send_inputs(inputs)
    return {"ok": True, "hwnd": hwnd, "key_chord": key_chord}


def scroll_window(hwnd: int, rel_x: int, rel_y: int, delta_y: int = -360) -> Dict[str, Any]:
    act = activate_window(hwnd)
    if not act.get("ok"):
        return act
    left, top, _, _ = win32gui.GetWindowRect(hwnd)
    abs_x, abs_y = _to_virtual_abs(left + rel_x, top + rel_y)
    move = INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(dx=abs_x, dy=abs_y, dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)))
    wheel = INPUT(type=INPUT_MOUSE, union=_INPUT_UNION(mi=MOUSEINPUT(mouseData=ctypes.c_uint32(delta_y).value, dwFlags=MOUSEEVENTF_WHEEL)))
    _send_inputs([move, wheel])
    return {"ok": True, "hwnd": hwnd, "rel_x": rel_x, "rel_y": rel_y, "delta_y": delta_y}
