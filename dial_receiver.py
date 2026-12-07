#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Dial Remote - computer receiver
===============================
Makes this computer show up as a Bluetooth LE device called "Dial Remote"
and runs what the Dial Remote page on your phone sends:
  - open a website (url) or an app (app)
  - system commands (sys): shut down, restart, sleep, lock, volume, media keys
  - volume knob, trackpad (move, click, scroll, drag) and keyboard (typing, shortcuts)

Install (once):
    pip install bless pynput

    - pynput is needed for the keyboard on every system, and for the trackpad on
      Mac and Linux (Windows moves the mouse without it).
    - Mac: allow Terminal in System Settings > Privacy & Security > Accessibility.
    - Linux: trackpad and keyboard work under X11 (not Wayland).

Run:
    python dial_receiver.py

Options:
    --dry-run           print commands instead of running them (safe testing)
    --new-pin           make a new PIN
    --no-pin            turn the PIN off (not recommended)
    --try TYPE VALUE    run one command without Bluetooth, e.g.
                            python dial_receiver.py --try url https://youtube.com
                            python dial_receiver.py --try app calculator
                            python dial_receiver.py --try sys lock
                            python dial_receiver.py --try vol +3
                            python dial_receiver.py --try key ctrl+c
                            python dial_receiver.py --try text "hello"

Works on: Windows 10/11, macOS, Linux (BlueZ).
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import platform
import secrets
import shlex
import shutil
import struct
import subprocess
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

# Must match the values in the phone page
SERVICE_UUID = "b8f4a3e0-2f1c-4d5a-9c7e-1d2a3b4c5d60"
CMD_UUID = "b8f4a3e0-2f1c-4d5a-9c7e-1d2a3b4c5d61"     # commands + typing (JSON lines)
STATUS_UUID = "b8f4a3e0-2f1c-4d5a-9c7e-1d2a3b4c5d62"  # replies to the phone
INPUT_UUID = "b8f4a3e0-2f1c-4d5a-9c7e-1d2a3b4c5d63"   # mouse + volume (small, fast packets)
DEVICE_NAME = "Dial Remote"

# Fast-channel packets (little-endian):  [op][pin uint32][payload]
OP_MOVE, OP_SCROLL, OP_BUTTON, OP_VOLUME = 0xA1, 0xA2, 0xA3, 0xA4
PKT_LEN = {OP_MOVE: 9, OP_SCROLL: 9, OP_BUTTON: 7, OP_VOLUME: 6}

OS = platform.system()  # "Windows" | "Darwin" | "Linux"
CONFIG_PATH = Path(__file__).resolve().with_name("dial_config.json")
MAX_PIN_FAILS = 5
LOCKOUT_SECONDS = 60
MAX_TEXT = 2000

# ------------------------------------------------------------------
# Short app names the phone sends (add your own here)
# ------------------------------------------------------------------
APP_ALIASES: dict[str, dict[str, object]] = {
    "Windows": {
        "calculator": "calc.exe",
        "files": "explorer.exe",
        "notepad": "notepad.exe",
        "terminal": "wt.exe" if shutil.which("wt.exe") else "cmd.exe",
        "settings": "ms-settings:",
        "taskmgr": "taskmgr.exe",
        "paint": "mspaint.exe",
        "chrome": "chrome",
        "edge": "msedge",
        "firefox": "firefox",
        "spotify": "spotify:",
        "vscode": "code",
        "word": "winword",
        "excel": "excel",
    },
    "Darwin": {
        "calculator": "Calculator",
        "files": "Finder",
        "notepad": "TextEdit",
        "terminal": "Terminal",
        "settings": "System Settings",
        "taskmgr": "Activity Monitor",
        "chrome": "Google Chrome",
        "edge": "Microsoft Edge",
        "firefox": "Firefox",
        "safari": "Safari",
        "spotify": "Spotify",
        "vscode": "Visual Studio Code",
        "word": "Microsoft Word",
        "excel": "Microsoft Excel",
        "paint": "Preview",
    },
    "Linux": {
        "calculator": "gnome-calculator",
        "files": ["xdg-open", str(Path.home())],
        "notepad": "gedit",
        "terminal": "x-terminal-emulator",
        "settings": "gnome-control-center",
        "taskmgr": "gnome-system-monitor",
        "chrome": "google-chrome",
        "edge": "microsoft-edge",
        "firefox": "firefox",
        "spotify": "spotify",
        "vscode": "code",
        "word": "libreoffice --writer",
        "excel": "libreoffice --calc",
        "paint": "pinta",
    },
}

_OSA_MEDIA = (
    'if application "Spotify" is running then\n'
    '  tell application "Spotify" to {cmd}\n'
    'else if application "Music" is running then\n'
    '  tell application "Music" to {cmd}\n'
    "end if"
)

# System commands per OS
SYS_COMMANDS: dict[str, dict[str, list[str]]] = {
    "Windows": {
        "shutdown": ["shutdown", "/s", "/t", "0"],
        "restart": ["shutdown", "/r", "/t", "0"],
        # Note: with Hibernate enabled this hibernates. For plain sleep run
        # "powercfg -h off" once as Administrator.
        "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
        "lock": ["rundll32.exe", "user32.dll,LockWorkStation"],
        # volume and media keys are sent as key presses (below)
    },
    "Darwin": {
        "shutdown": ["osascript", "-e", 'tell application "System Events" to shut down'],
        "restart": ["osascript", "-e", 'tell application "System Events" to restart'],
        "sleep": ["pmset", "sleepnow"],
        # turns the display off; locks if "Require password immediately" is on
        "lock": ["pmset", "displaysleepnow"],
        "vol_up": ["osascript", "-e", "set volume output volume ((output volume of (get volume settings)) + 10)"],
        "vol_down": ["osascript", "-e", "set volume output volume ((output volume of (get volume settings)) - 10)"],
        "mute": ["osascript", "-e", "set volume output muted (not (output muted of (get volume settings)))"],
        "play_pause": ["osascript", "-e", _OSA_MEDIA.format(cmd="playpause")],
        "next": ["osascript", "-e", _OSA_MEDIA.format(cmd="next track")],
        "prev": ["osascript", "-e", _OSA_MEDIA.format(cmd="previous track")],
    },
    "Linux": {
        "shutdown": ["systemctl", "poweroff"],
        "restart": ["systemctl", "reboot"],
        "sleep": ["systemctl", "suspend"],
        "lock": ["loginctl", "lock-session"],
        "vol_up": ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "+5%"],
        "vol_down": ["pactl", "set-sink-volume", "@DEFAULT_SINK@", "-5%"],
        "mute": ["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"],
        "play_pause": ["playerctl", "play-pause"],
        "next": ["playerctl", "next"],
        "prev": ["playerctl", "previous"],
    },
}

# Windows media keys (virtual-key codes)
WIN_MEDIA_KEYS = {
    "vol_up": 0xAF,
    "vol_down": 0xAE,
    "mute": 0xAD,
    "play_pause": 0xB3,
    "next": 0xB0,
    "prev": 0xB1,
}

# Keyboard names the phone uses -> pynput Key attribute names
SPECIAL_KEYS = {
    "enter": "enter", "esc": "esc", "backspace": "backspace", "tab": "tab", "space": "space",
    "delete": "delete", "home": "home", "end": "end", "pageup": "page_up", "pagedown": "page_down",
    "up": "up", "down": "down", "left": "left", "right": "right", "insert": "insert",
    "menu": "menu", "capslock": "caps_lock", "printscreen": "print_screen",
    **{f"f{i}": f"f{i}" for i in range(1, 13)},
}
MOD_KEYS = {"ctrl": "ctrl", "alt": "alt", "opt": "alt", "shift": "shift",
            "win": "cmd", "cmd": "cmd", "super": "cmd", "meta": "cmd"}


class CommandError(Exception):
    """An error with a short code sent back to the phone
    (unsupported / notfound / url / bad / fail / nokbd / nomouse)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


# ------------------------------------------------------------------
# Running commands
# ------------------------------------------------------------------
class Executor:
    def __init__(self, dry_run: bool = False, os_name: str = OS):
        self.dry = dry_run
        self.os = os_name

    def run(self, typ: str, value: str) -> None:
        if typ == "url":
            self.open_url(value)
        elif typ == "app":
            self.open_app(value)
        elif typ == "sys":
            self.system(value)
        else:
            raise CommandError("bad", f"unknown type {typ!r}")

    # --- helpers ---
    def _spawn(self, argv: list[str], hidden: bool = False) -> None:
        if self.dry:
            log(f"  [dry-run] {argv}")
            return
        kwargs: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if self.os == "Windows":
            if hidden:
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            subprocess.Popen(argv, **kwargs)
        except FileNotFoundError as e:
            raise CommandError("notfound", str(e)) from e

    # --- url ---
    def open_url(self, url: str) -> None:
        url = url.strip()
        p = urlparse(url)
        if p.scheme not in ("http", "https") or not p.netloc or len(url) > 2000:
            raise CommandError("url", f"rejected url {url!r}")
        if self.dry:
            log(f"  [dry-run] open browser -> {url}")
            return
        webbrowser.open(url, new=2)

    # --- app ---
    def open_app(self, name: str) -> None:
        name = name.strip()
        if not name or len(name) > 300 or any(c in name for c in "\r\n\0"):
            raise CommandError("bad", "empty or invalid app name")
        target = APP_ALIASES.get(self.os, {}).get(name.lower(), name)

        if self.os == "Windows":
            if self.dry:
                log(f"  [dry-run] os.startfile({target!r})")
                return
            try:
                os.startfile(target)  # type: ignore[attr-defined]  # looks in App Paths and PATH
                return
            except OSError:
                path = shutil.which(str(target))
                if not path:
                    raise CommandError("notfound", f"{target} not found")
                self._spawn([path])
            return

        if self.os == "Darwin":
            argv = ["open", "-a", str(target)]
            if self.dry:
                log(f"  [dry-run] {argv}")
                return
            r = subprocess.run(argv, capture_output=True, timeout=20)
            if r.returncode != 0:
                raise CommandError("notfound", r.stderr.decode(errors="replace").strip())
            return

        # Linux
        argv = list(target) if isinstance(target, list) else shlex.split(str(target))
        if not argv or (not self.dry and not shutil.which(argv[0])):
            raise CommandError("notfound", f"{argv[:1]} not installed")
        self._spawn(argv)

    # --- system ---
    def system(self, name: str) -> None:
        if self.os == "Windows" and name in WIN_MEDIA_KEYS:
            self._press_key_windows(WIN_MEDIA_KEYS[name])
            return
        cmd = SYS_COMMANDS.get(self.os, {}).get(name)
        if not cmd:
            raise CommandError("unsupported", f"{name} not available on {self.os}")
        if self.os == "Linux" and not self.dry and not shutil.which(cmd[0]):
            raise CommandError("unsupported", f"{cmd[0]} not installed")
        self._spawn(cmd, hidden=True)

    # --- volume steps from the knob: n>0 louder, n<0 quieter ---
    def volume(self, n: int) -> None:
        n = max(-25, min(25, int(n)))
        if not n:
            return
        if self.os == "Windows":  # each press = 2%
            vk = WIN_MEDIA_KEYS["vol_up" if n > 0 else "vol_down"]
            for _ in range(abs(n)):
                self._press_key_windows(vk)
            return
        sign = "+" if n > 0 else "-"
        if self.os == "Darwin":
            cmd = ["osascript", "-e",
                   f"set volume output volume ((output volume of (get volume settings)) {sign} {abs(n) * 3})"]
        else:
            cmd = ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{sign}{abs(n) * 2}%"]
            if not self.dry and not shutil.which("pactl"):
                raise CommandError("unsupported", "pactl not installed")
        self._spawn(cmd, hidden=True)

    def _press_key_windows(self, vk: int) -> None:
        if self.dry:
            log(f"  [dry-run] press media key 0x{vk:02X}")
            return
        import ctypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP = 0x1, 0x2
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY, 0)
        user32.keybd_event(vk, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)


# ------------------------------------------------------------------
# Mouse: Windows with no extra library, Mac and Linux through pynput
# ------------------------------------------------------------------
class Mouse:
    def __init__(self, os_name: str = OS, dry: bool = False):
        self.os, self.dry = os_name, dry
        self.kind: str | None = None
        self.why = ""
        self._acc_x = self._acc_y = 0.0
        self._Q = None
        if dry:
            self.kind = "dry"
        elif os_name == "Windows":
            self.kind = "win"
        else:
            try:
                from pynput.mouse import Button, Controller  # type: ignore

                self._ctl, self._B = Controller(), Button
                self.kind = "pynput"
            except Exception as e:  # noqa: BLE001
                self.why = str(e) or e.__class__.__name__
            if os_name == "Darwin":
                try:
                    import Quartz  # type: ignore  # installed with pynput on Mac

                    self._Q = Quartz
                except Exception:  # noqa: BLE001
                    self._Q = None

    @property
    def ready(self) -> bool:
        return self.kind is not None

    def move(self, dx: int, dy: int) -> None:
        if self.kind == "dry":
            return
        if self.kind == "win":
            self._win(0x0001, dx, dy, 0)  # MOUSEEVENTF_MOVE (relative)
        else:
            self._ctl.move(dx, dy)

    def scroll(self, sx: int, sy: int) -> None:
        """sy>0 = up, sx>0 = right. Units = finger pixels on the phone."""
        if self.kind == "dry":
            return
        if self.kind == "win":
            if sy:
                self._win(0x0800, 0, 0, int(round(sy * 2.4)))  # MOUSEEVENTF_WHEEL (120 = one notch)
            if sx:
                self._win(0x1000, 0, 0, int(round(sx * 2.4)))  # MOUSEEVENTF_HWHEEL
            return
        if self._Q is not None:  # Mac: smooth pixel scrolling
            Q = self._Q
            ev = Q.CGEventCreateScrollWheelEvent(None, Q.kCGScrollEventUnitPixel, 2,
                                                 int(round(sy * 2)), int(round(-sx * 2)))
            Q.CGEventPost(Q.kCGHIDEventTap, ev)
            return
        self._acc_x += sx / 40
        self._acc_y += sy / 40
        nx, ny = int(self._acc_x), int(self._acc_y)
        self._acc_x -= nx
        self._acc_y -= ny
        if nx or ny:
            self._ctl.scroll(nx, ny)

    def button(self, btn: int, act: int) -> None:
        """btn: 0 left, 1 right, 2 middle — act: 0 click, 1 press, 2 release."""
        if self.kind == "dry":
            return
        if self.kind == "win":
            down, up = {0: (0x2, 0x4), 1: (0x8, 0x10), 2: (0x20, 0x40)}[btn]
            if act in (0, 1):
                self._win(down, 0, 0, 0)
            if act in (0, 2):
                self._win(up, 0, 0, 0)
            return
        b = {0: self._B.left, 1: self._B.right, 2: self._B.middle}[btn]
        if act == 0:
            self._ctl.click(b)
        elif act == 1:
            self._ctl.press(b)
        else:
            self._ctl.release(b)

    @staticmethod
    def _win(flags: int, dx: int, dy: int, data: int) -> None:
        import ctypes

        ctypes.windll.user32.mouse_event(flags, int(dx), int(dy), int(data), 0)  # type: ignore[attr-defined]


# ------------------------------------------------------------------
# Keyboard (pynput): types any text as-is, in any language, and presses shortcuts
# ------------------------------------------------------------------
class Keyboard:
    def __init__(self, dry: bool = False):
        self.dry = dry
        self.kind: str | None = None
        self.why = ""
        if dry:
            self.kind = "dry"
            return
        try:
            from pynput.keyboard import Controller, Key  # type: ignore

            self._kb, self._K = Controller(), Key
            self.kind = "pynput"
        except Exception as e:  # noqa: BLE001
            self.why = str(e) or e.__class__.__name__

    @property
    def ready(self) -> bool:
        return self.kind is not None

    def type(self, text: str) -> None:
        if self.kind == "dry":
            log(f"  [dry-run] type {len(text)} chars")
            return
        self._kb.type(text)

    def combo(self, combo: str) -> None:
        """'ctrl+c', 'win+space', 'enter', 'backspace*3' (key pressed 3 times)."""
        name, _, rep = combo.partition("*")
        times = max(1, min(int(rep), 200)) if rep.isdigit() else 1
        parts = [p for p in name.lower().split("+") if p]
        if not parts:
            raise CommandError("bad", "empty key")
        *mods, key = parts
        if any(m not in MOD_KEYS for m in mods):
            raise CommandError("bad", f"unknown modifier in {combo!r}")
        if key not in SPECIAL_KEYS and key not in MOD_KEYS and len(key) != 1:
            raise CommandError("bad", f"unknown key {key!r}")
        if self.kind == "dry":
            log(f"  [dry-run] key {combo}")
            return
        K = self._K
        mod_keys = [getattr(K, MOD_KEYS[m]) for m in mods]
        if key in SPECIAL_KEYS:
            k = getattr(K, SPECIAL_KEYS[key], None)
        elif key in MOD_KEYS:
            k = getattr(K, MOD_KEYS[key])
        else:
            k = key
        if k is None:
            raise CommandError("unsupported", f"{key} key not available on {OS}")
        for _ in range(times):
            for m in mod_keys:
                self._kb.press(m)
            try:
                self._kb.press(k)
                self._kb.release(k)
            finally:
                for m in reversed(mod_keys):
                    self._kb.release(m)


# ------------------------------------------------------------------
# Incoming messages: join the pieces + check the PIN
# command:  {"p": "1234", "i": 7, "t": "url", "v": "https://..."} followed by a newline
#           t = url | app | sys | text | key
# reply:    ok:7   or   err:7:pin
# ------------------------------------------------------------------
class Receiver:
    def __init__(self, executor: Executor, pin: str, mouse: Mouse | None = None,
                 keyboard: Keyboard | None = None):
        self.ex = executor
        self.pin = pin
        self.pin_num = int(pin) if pin.isdigit() else -1
        self.mouse = mouse if mouse is not None else Mouse(executor.os, executor.dry)
        self.kbd = keyboard if keyboard is not None else Keyboard(executor.dry)
        self.buf = bytearray()
        self.last_chunk = 0.0
        self.fails = 0
        self.locked_until = 0.0
        self.lock = threading.Lock()
        self._last_err: dict[str, float] = {}

    def _fail(self, now: float) -> None:
        self.fails += 1
        log(f"x wrong PIN ({self.fails}/{MAX_PIN_FAILS})")
        if self.fails >= MAX_PIN_FAILS:
            self.fails = 0
            self.locked_until = now + LOCKOUT_SECONDS
            log(f"x too many wrong PINs - locked for {LOCKOUT_SECONDS}s")

    def _once(self, code: str) -> list[str]:
        """Send an error back at most once every 3 seconds (the mouse sends a lot)."""
        now = time.monotonic()
        if now - self._last_err.get(code, -99) < 3:
            return []
        self._last_err[code] = now
        return [f"err:0:{code}"]

    def input(self, data: bytes) -> list[str]:
        """Fast channel: mouse moves, scrolling, clicks, volume steps."""
        op = data[0] if data else 0
        if PKT_LEN.get(op) != len(data):
            return []
        pin_sent = struct.unpack_from("<I", data, 1)[0]
        now = time.monotonic()
        with self.lock:
            if now < self.locked_until:
                return self._once("locked")
            if self.pin and pin_sent != self.pin_num:
                self._fail(now)
                return self._once("pin")
            self.fails = 0
        try:
            if op == OP_VOLUME:
                n = struct.unpack_from("<b", data, 5)[0]
                self.ex.volume(n)
                log(f"> volume {n:+d}")
                return []
            if not self.mouse.ready:
                return self._once("nomouse")
            if op == OP_MOVE:
                self.mouse.move(*struct.unpack_from("<hh", data, 5))
            elif op == OP_SCROLL:
                self.mouse.scroll(*struct.unpack_from("<hh", data, 5))
            elif op == OP_BUTTON:
                btn, act = data[5], data[6]
                if btn <= 2 and act <= 2:
                    self.mouse.button(btn, act)
        except CommandError as e:
            return self._once(e.code)
        except Exception as e:  # noqa: BLE001
            log(f"x input 0x{op:02X} -> {e!r}")
            return self._once("fail")
        return []

    def feed(self, chunk: bytes) -> list[str]:
        now = time.monotonic()
        if now - self.last_chunk > 3:
            self.buf.clear()
        self.last_chunk = now
        self.buf += chunk
        if len(self.buf) > 8192:
            self.buf.clear()
            return ["err:0:bad"]
        replies = []
        while b"\n" in self.buf:
            line, _, rest = bytes(self.buf).partition(b"\n")
            self.buf = bytearray(rest)
            if line.strip():
                replies.append(self.handle(line))
        return replies

    def handle(self, line: bytes) -> str:
        try:
            msg = json.loads(line.decode("utf-8"))
            if not isinstance(msg, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return "err:0:bad"

        mid = msg.get("i", 0)
        mid = int(mid) if isinstance(mid, (int, float)) and 0 <= mid < 100000 else 0

        now = time.monotonic()
        with self.lock:
            if now < self.locked_until:
                return f"err:{mid}:locked"
            if self.pin:
                sent = str(msg.get("p", "")).encode("utf-8")
                if not hmac.compare_digest(sent, self.pin.encode("utf-8")):
                    self._fail(now)
                    return f"err:{mid}:pin"
            self.fails = 0

        typ, val = msg.get("t"), msg.get("v")
        if typ not in ("url", "app", "sys", "text", "key") or not isinstance(val, str):
            return f"err:{mid}:bad"
        try:
            if typ in ("text", "key"):
                if not self.kbd.ready:
                    raise CommandError("nokbd", self.kbd.why)
                if typ == "text":
                    if len(val) > MAX_TEXT:
                        raise CommandError("bad", "text too long")
                    self.kbd.type(val)
                    log(f"> typed {len(val)} chars")  # the text itself is never logged
                else:
                    self.kbd.combo(val)
                    log(f"> key {val}")
                return f"ok:{mid}"
            self.ex.run(typ, val)
        except CommandError as e:
            log(f"x {typ} -> {e.code}: {e}")
            return f"err:{mid}:{e.code}"
        except Exception as e:  # noqa: BLE001
            log(f"x {typ} -> {e!r}")
            return f"err:{mid}:fail"
        log(f"> {typ} {val}")
        return f"ok:{mid}"


# ------------------------------------------------------------------
# Settings (the PIN is saved in dial_config.json next to this file)
# ------------------------------------------------------------------
def load_config(new_pin: bool = False, no_pin: bool = False) -> dict:
    cfg: dict = {}
    if CONFIG_PATH.exists():
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cfg = {}
    changed = False
    if no_pin:
        cfg["pin"], changed = "", True
    elif new_pin or not isinstance(cfg.get("pin"), str):
        cfg["pin"], changed = f"{secrets.randbelow(10000):04d}", True
    if changed:
        try:
            CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        except OSError as e:
            log(f"! could not save config: {e}")
    return cfg


# ------------------------------------------------------------------
# Bluetooth LE server
# ------------------------------------------------------------------
async def serve(receiver: Receiver) -> None:
    try:
        from bless import (  # type: ignore
            BlessServer,
            GATTAttributePermissions,
            GATTCharacteristicProperties,
        )
    except ImportError:
        print("\nMissing library. Install it first:\n\n    pip install bless pynput\n")
        sys.exit(1)

    loop = asyncio.get_running_loop()
    worker = ThreadPoolExecutor(max_workers=1)        # commands + typing, in order
    input_worker = ThreadPoolExecutor(max_workers=1)  # mouse + volume on their own line so they never wait
    server = BlessServer(name=DEVICE_NAME, loop=loop)

    def notify(text: str) -> None:
        try:
            ch = server.get_characteristic(STATUS_UUID)
            ch.value = bytearray(text.encode("utf-8"))
            server.update_value(SERVICE_UUID, STATUS_UUID)
        except Exception as e:  # noqa: BLE001
            log(f"! notify failed: {e!r}")

    async def process(chunk: bytes) -> None:
        replies = await loop.run_in_executor(worker, receiver.feed, chunk)
        for r in replies:
            notify(r)

    async def process_input(data: bytes) -> None:
        replies = await loop.run_in_executor(input_worker, receiver.input, data)
        for r in replies:
            notify(r)

    def on_read(characteristic, **kwargs):
        # the phone reads this once after connecting to learn which OS it is talking to
        return bytearray(f"ready:{OS}".encode())

    def on_write(characteristic, value, **kwargs):
        data = bytes(value or b"")
        uuid = str(getattr(characteristic, "uuid", "")).lower()
        fast = uuid == INPUT_UUID or (
            uuid != CMD_UUID and data[:1] != b"{" and PKT_LEN.get(data[0] if data else 0) == len(data)
        )
        handler = process_input if fast else process
        loop.call_soon_threadsafe(lambda: asyncio.ensure_future(handler(data)))

    server.read_request_func = on_read
    server.write_request_func = on_write

    await server.add_new_service(SERVICE_UUID)
    await server.add_new_characteristic(
        SERVICE_UUID,
        CMD_UUID,
        GATTCharacteristicProperties.write | GATTCharacteristicProperties.write_without_response,
        None,
        GATTAttributePermissions.writeable,
    )
    await server.add_new_characteristic(
        SERVICE_UUID,
        STATUS_UUID,
        GATTCharacteristicProperties.read | GATTCharacteristicProperties.notify,
        None,
        GATTAttributePermissions.readable,
    )
    await server.add_new_characteristic(
        SERVICE_UUID,
        INPUT_UUID,
        GATTCharacteristicProperties.write | GATTCharacteristicProperties.write_without_response,
        None,
        GATTAttributePermissions.writeable,
    )
    await server.start()

    pin = receiver.pin or "(off)"
    m, k = receiver.mouse, receiver.kbd
    mouse_line = f"ready ({m.kind})" if m.ready else f"OFF - run: pip install pynput   [{m.why}]"
    kbd_line = f"ready ({k.kind})" if k.ready else f"OFF - run: pip install pynput   [{k.why}]"
    print(
        "\n" + "-" * 46 +
        f"\n  Dial Remote is running on {OS}" +
        ("  [DRY RUN]" if receiver.ex.dry else "") +
        f"\n  PIN: {pin}" +
        f"\n  Trackpad: {mouse_line}" +
        f"\n  Keyboard: {kbd_line}" +
        "\n  On your phone: open the page and tap Connect" +
        "\n  Press Ctrl+C to stop\n" + "-" * 46 + "\n",
        flush=True,
    )
    try:
        await asyncio.Event().wait()
    finally:
        await server.stop()
        worker.shutdown(wait=False)
        input_worker.shutdown(wait=False)


def main() -> None:
    try:
        sys.stdout.reconfigure(errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass

    ap = argparse.ArgumentParser(description="Dial Remote - Bluetooth receiver")
    ap.add_argument("--dry-run", action="store_true", help="print commands instead of running them")
    ap.add_argument("--new-pin", action="store_true", help="generate a new PIN")
    ap.add_argument("--no-pin", action="store_true", help="turn the PIN off (not recommended)")
    ap.add_argument("--try", nargs=2, metavar=("TYPE", "VALUE"), dest="try_cmd",
                    help="run one command without Bluetooth, e.g. --try app calculator")
    args = ap.parse_args()

    ex = Executor(dry_run=args.dry_run)

    if args.try_cmd:
        typ, val = args.try_cmd
        try:
            if typ == "vol":
                ex.volume(int(val))
            elif typ in ("text", "key"):
                kb = Keyboard(args.dry_run)
                if not kb.ready:
                    raise CommandError("nokbd", kb.why)
                kb.type(val) if typ == "text" else kb.combo(val)
            else:
                ex.run(typ, val)
            log(f"> {typ} {val}  OK")
        except CommandError as e:
            log(f"x {typ} {val} -> {e.code}: {e}")
            sys.exit(2)
        return

    cfg = load_config(new_pin=args.new_pin, no_pin=args.no_pin)
    receiver = Receiver(ex, cfg.get("pin", ""))
    try:
        asyncio.run(serve(receiver))
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
