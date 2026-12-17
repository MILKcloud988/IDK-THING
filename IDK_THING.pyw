# Windows GUI version (.pyw): ensure the app runs under pythonw.exe even if
# it was accidentally started with python.exe / the py launcher.
import os
import sys
import subprocess
import importlib.util
import hmac
import tempfile
import traceback
from pathlib import Path


def _restart_without_console():
    """Relaunch under pythonw.exe so a console window is not attached."""
    if sys.platform != "win32":
        return

    current_exe = os.path.basename(sys.executable).lower()
    if current_exe == "pythonw.exe":
        return

    candidates = [
        os.path.join(os.path.dirname(sys.executable), "pythonw.exe"),
        os.path.join(sys.prefix, "pythonw.exe"),
        os.path.join(getattr(sys, "base_prefix", sys.prefix), "pythonw.exe"),
    ]
    pythonw_exe = next((p for p in candidates if os.path.isfile(p)), None)
    if not pythonw_exe:
        return

    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    flags = (
        subprocess.DETACHED_PROCESS
        | subprocess.CREATE_NEW_PROCESS_GROUP
        | subprocess.CREATE_NO_WINDOW
    )
    try:
        subprocess.Popen(
            [pythonw_exe, os.path.abspath(__file__), *sys.argv[1:]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            startupinfo=startup,
            creationflags=flags,
            close_fds=True,
        )
        raise SystemExit(0)
    except OSError:
        # Continue normally if Windows blocks the background relaunch.
        return


_restart_without_console()

# ==========================================
# INSTALL REQUIRED PACKAGES
# ==========================================

PACKAGES = {
    "google.genai": "google-genai",
    "pyautogui": "pyautogui",
    "PIL": "pillow",
    "keyring": "keyring",
    "pynput": "pynput",
    "pypresence": "pypresence",
}

missing = []

for module, package in PACKAGES.items():
    try:
        installed = importlib.util.find_spec(module) is not None
    except ModuleNotFoundError:
        installed = False

    if not installed:
        missing.append(package)

if missing:
    # Install missing packages without opening a PowerShell/CMD console window.
    # This also keeps pip output out of the GUI app when launched with pythonw.exe.
    install_command = [
        sys.executable, "-m", "pip", "install", *missing
    ]
    install_options = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        hidden_startup = subprocess.STARTUPINFO()
        hidden_startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        hidden_startup.wShowWindow = subprocess.SW_HIDE
        install_options["startupinfo"] = hidden_startup
        install_options["creationflags"] = subprocess.CREATE_NO_WINDOW
    subprocess.check_call(install_command, **install_options)

import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk, colorchooser, simpledialog
import threading
import time
import io
import json
import ctypes
import colorsys
import os
import urllib.request
from urllib.parse import urlsplit
from PIL import Image, ImageTk, ImageSequence, ImageEnhance, ImageChops

import pyautogui
import keyring
from pynput import keyboard, mouse
from pypresence import Presence

from google import genai
from google.genai import types


# ==========================================
# WINDOWS DPI SUPPORT
# ==========================================

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


# ==========================================
# SETTINGS
# ==========================================

MODEL = "gemini-3.5-flash-lite"

SERVICE_NAME = "AcellusStudyHelper"
ACCOUNT_NAME = "GeminiAPIKey"
ACELLUS_LOGIN_SERVICE = "IDKTHING_AcellusStudentLogin"
ACELLUS_ID_ACCOUNT = "AcellusStudentID"
ACELLUS_PASSWORD_ACCOUNT = "AcellusStudentPassword"

# Discord Rich Presence application created in the Discord Developer Portal.
DISCORD_CLIENT_ID = "1578346184215634020"
DISCORD_LARGE_IMAGE = "idk_logo"  # Upload an asset with this exact key in the portal.

AUTO_CONFIDENCE = 0.90
AUTO_SCAN_INTERVAL_MS = 3000
ACELLUS_LOGIN_WATCH_INTERVAL_MS = 2500  # Check for the Student Sign-In page even when Auto Scan is off.
ACELLUS_APP_WATCH_INTERVAL_MS = 10000  # Refresh native-app presence for login/scanning logic.
# Acellus is launched once at IDK THING startup. The watcher below only updates
# presence state; it does not repeatedly relaunch Acellus after that first attempt.
ACELLUS_STORE_PRODUCT_URI = "ms-windows-store://pdp/?ProductId=9nxwfbjhrxkc"
ACELLUS_STORE_LISTING_URL = "https://apps.microsoft.com/detail/9nxwfbjhrxkc?hl=en-US&gl=US"
# Known Acellus Windows Store AUMID; Windows registration is checked first.
ACELLUS_PACKAGE_NAME = "GoldKeyCorporation.Acellus"
ACELLUS_PACKAGE_FAMILY = "GoldKeyCorporation.Acellus_v2rn50m687qry"
ACELLUS_EXECUTABLE_NAME = "AcellusWinUI3.exe"
ACELLUS_KNOWN_AUMIDS = ("GoldKeyCorporation.Acellus_v2rn50m687qry!App",)


# Password-protected debug console. The password is stored in Windows Credential
# Manager through keyring; it is deliberately NOT embedded in this Python file.
DEBUG_PASSWORD_SERVICE = "IDKTHING_DebugConsole"
DEBUG_PASSWORD_ACCOUNT = "ConsolePassword"
DEBUG_DATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.dirname(os.path.abspath(__file__))),
    "IDKTHING",
)
try:
    os.makedirs(DEBUG_DATA_DIR, exist_ok=True)
except Exception:
    DEBUG_DATA_DIR = tempfile.gettempdir()
DEBUG_LOG_PATH = os.path.join(DEBUG_DATA_DIR, "idk_thing_debug.log")
DEBUG_CONSOLE_CMD_PATH = os.path.join(tempfile.gettempdir(), f"idk_thing_debug_{os.getpid()}.cmd")
DEBUG_CONSOLE_PS1_PATH = os.path.join(tempfile.gettempdir(), f"idk_thing_debug_{os.getpid()}.ps1")
debug_console_process = None


def _idk_debug_log(message):
    """Append diagnostics without ever writing passwords or student credentials."""
    try:
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(DEBUG_LOG_PATH, "a", encoding="utf-8") as log_file:
            log_file.write(f"[{timestamp}] {message}\n")
            log_file.flush()
    except Exception:
        pass


def _idk_log_exception(context, error):
    _idk_debug_log(f"{context}: {type(error).__name__}: {error}")
    try:
        _idk_debug_log(traceback.format_exc().rstrip())
    except Exception:
        pass

AUTO_SUBMIT_CONFIDENCE = 0.98
DONE_BUTTON_CONFIDENCE = 0.90
MIN_INPUT_READ_CONFIDENCE = 0.95
ESSAY_AUTO_SUBMIT_DELAY_SECONDS = 0.8

# Require two consecutive detections before disabling Auto Scan. With the
# normal 3-second auto-scan interval, this adds roughly 3 seconds of confirmation
# time after the first detection and helps avoid stopping on one unclear frame.
AUTO_SCAN_OFF_CONFIRMATIONS = 2

# After video-like motion has been observed, Auto Scan turns itself back on
# once the lesson area has remained still for this long. This is an estimate
# of video completion; a paused video will look the same as a finished one.
VIDEO_RESUME_QUIET_SECONDS = 8.0
VIDEO_RESUME_MONITOR_INTERVAL_MS = 2500

# Video guard: inspect the central Acellus lesson video player, not the whole
# desktop. The reference layout places the player around the center of the page.
# Coordinates are fractions of the full screen, so this scales with resolution.
VIDEO_REGION = (0.10, 0.08, 0.98, 0.94)  # Main Acellus lesson/player area from the supplied recording
VIDEO_CHECK_SAMPLE_SECONDS = 0.40
VIDEO_CHECK_SIZE = (320, 180)
VIDEO_PIXEL_CHANGE_THRESHOLD = 5
# A small fraction of pixels inside the video area must change in at least
# two of the three intervals. This catches modest presenter/hand movement.
VIDEO_MOTION_RATIO_THRESHOLD = 0.00020
VIDEO_REQUIRED_MOTION_INTERVALS = 2

# Theme settings are saved beside this script so your selected color
# is restored the next time you open the app.
THEME_FILE = os.path.join(DEBUG_DATA_DIR, "idk_thing_theme.json")  # Per-Windows-user settings; never stored beside the shared script.
DEFAULT_HUE = 228
try:
    with open(THEME_FILE, "r", encoding="utf-8") as theme_file:
        _saved_theme = json.load(theme_file)
        SAVED_HUE = int(_saved_theme.get("hue", DEFAULT_HUE)) % 360
        SAVED_HUE_2 = int(_saved_theme.get("hue_2", 320)) % 360
        SAVED_THEME_MODE = _saved_theme.get("mode", "Single color")
        SAVED_BACKGROUND = _saved_theme.get("background", "")
        SAVED_BG_BRIGHTNESS = 100  # Start with the wallpaper fully visible; the slider can darken it.
        SAVED_COLOR_1 = _saved_theme.get("color_1", "#3978f6")
        SAVED_COLOR_2 = _saved_theme.get("color_2", "#a855f7")
        SAVED_BUTTON_OPACITY = max(0, min(100, int(_saved_theme.get("button_opacity", 100))))
        # Always start with Acellus Auto Login enabled by default.
        # The Home/Settings toggle can still be switched OFF during this run,
        # but the next launch starts ON again as requested.
        SAVED_AUTO_LOGIN = True
        SAVED_ACELLUS_APP_PATH = str(_saved_theme.get("acellus_app_path", "") or "")
except Exception:
    SAVED_HUE = DEFAULT_HUE
    SAVED_HUE_2 = 320
    SAVED_THEME_MODE = "Single color"
    SAVED_BACKGROUND = ""
    SAVED_BG_BRIGHTNESS = 100
    SAVED_COLOR_1 = "#3978f6"
    SAVED_COLOR_2 = "#a855f7"
    SAVED_BUTTON_OPACITY = 100
    SAVED_AUTO_LOGIN = True
    SAVED_ACELLUS_APP_PATH = ""

# Always start with panel/control surfaces at full opacity, even when an
# older theme file saved a lower background-blend value.
SAVED_BUTTON_OPACITY = 100

# Use the exact rainbow-cat image as the app's default full-window wallpaper.
# It is downloaded by the existing background-URL loader when the app starts.
SAVED_BACKGROUND = "https://cdn.phototourl.com/anon/2026-12-04-e5be7265-c2f3-4708-8fa9-3dd47cb21de9.png"

def hue_to_hex(hue, saturation=0.48, value=0.88):
    red, green, blue = colorsys.hsv_to_rgb((float(hue) % 360) / 360.0, saturation, value)
    return "#{:02x}{:02x}{:02x}".format(int(red * 255), int(green * 255), int(blue * 255))

def _blend_hex(first, second, amount=0.5):
    def rgb(value):
        value = value.lstrip("#")
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    a, b = rgb(first), rgb(second)
    return "#" + "".join(f"{round(x * (1 - amount) + y * amount):02x}" for x, y in zip(a, b))

def hex_to_hue(value):
    value = value.lstrip("#")
    red, green, blue = (int(value[i:i + 2], 16) / 255 for i in (0, 2, 4))
    hue, _, _ = colorsys.rgb_to_hsv(red, green, blue)
    return (hue * 360.0) % 360

def _circular_mean_hue(first, second):
    a = float(first) * 3.141592653589793 / 180.0
    b = float(second) * 3.141592653589793 / 180.0
    x = __import__("math").cos(a) + __import__("math").cos(b)
    y = __import__("math").sin(a) + __import__("math").sin(b)
    if abs(x) < 1e-9 and abs(y) < 1e-9:
        return float(first) % 360
    return (__import__("math").degrees(__import__("math").atan2(y, x)) + 360) % 360

def palette_for_hue(hue, hue_2=None, mode="Single color", color_1=None, color_2=None):
    generated_first = hue_to_hex(hue, 0.78, 0.98)
    generated_second = hue_to_hex(hue if hue_2 is None else hue_2, 0.82, 1.0)
    first = color_1 or generated_first
    second = color_2 or generated_second

    if mode == "Two-color mix":
        accent = _blend_hex(first, second, 0.5)
        background_hue = _circular_mean_hue(hex_to_hue(first), hex_to_hue(second))
    elif mode == "RGB cycle":
        accent = generated_first
        background_hue = hue
    elif mode == "Ocean":
        accent, background_hue = "#20d9d2", 190
    elif mode == "Sunset":
        accent, background_hue = "#ff668f", 330
    elif mode == "Neon":
        accent, background_hue = "#b6ff3b", 90
    else:
        # Single color mode is driven directly by the main hue slider.
        # Do not pin it to SAVED_COLOR_1; that made the slider appear stuck.
        accent = generated_first
        background_hue = float(hue) % 360

    return {
        "BG": hue_to_hex(background_hue, 0.32, 0.075),
        "PANEL": hue_to_hex(background_hue, 0.30, 0.135),
        "FIELD": hue_to_hex(background_hue, 0.28, 0.19),
        "PURPLE": accent,
        "ACTIVE": _blend_hex(accent, "#ffffff", 0.12),
    }

_INITIAL_PALETTE = palette_for_hue(SAVED_HUE, SAVED_HUE_2, SAVED_THEME_MODE, SAVED_COLOR_1, SAVED_COLOR_2)
BG = _INITIAL_PALETTE["BG"]
PANEL = _INITIAL_PALETTE["PANEL"]
FIELD = _INITIAL_PALETTE["FIELD"]
PURPLE = _INITIAL_PALETTE["PURPLE"]
BASE_PURPLE = hue_to_hex(DEFAULT_HUE, 0.48, 0.88)
BASE_ACTIVE_PURPLE = hue_to_hex(DEFAULT_HUE, 0.42, 0.96)
GREEN = "#36c98b"
WHITE = "#f4f6ff"
MUTED = "#aeb8d2"

client = None
busy = False
closing = False
automation_stopped = False
acellus_login_in_progress = False
# Prevent repeated credential entry while the same Student Sign-In page remains visible.
acellus_login_page_handled = False
acellus_login_last_attempt_at = 0.0
acellus_login_cancel_event = threading.Event()
acellus_login_watch_in_progress = False
acellus_login_watch_last_notice = None
# After credentials are typed and Sign In is clicked, keep the watcher alive
# briefly to confirm the sign-in page actually disappeared before locking Auto Login.
acellus_login_waiting_for_page_change = False
acellus_login_submitted_at = 0.0
# Lock Auto Login OFF only after a non-login page is confirmed. A failed submit
# therefore remains diagnosable instead of silently disabling the feature.
acellus_auto_login_locked_after_success = False
# Acellus app watchdog state. It launches Acellus at startup and reopens it if
# its window disappears. It deliberately does not restart IDK THING itself,
# which would risk an endless helper-process restart loop.
acellus_app_is_running = False
acellus_app_launch_in_progress = False
acellus_app_last_launch_attempt = 0.0
acellus_app_last_notice = None
acellus_app_startup_launch_attempted = False
acellus_app_launch_request_lock = threading.Lock()
# Once the native Acellus app has been seen, keep IDK THING and Acellus paired.
paired_acellus_seen = False
paired_acellus_missing_checks = 0
PAIRED_APP_WATCH_INTERVAL_MS = 2500
# Open the Store listing at most once if Acellus is not installed/registered.
acellus_app_store_fallback_attempted = False
# Home-tab switch for automatic video pause/resume behavior.
# Enabled by default to preserve the current behavior.
video_auto_control_enabled = True

# Set when video-like motion / repeated no-question scans disable Auto Scan.
video_scan_lock = False
video_motion_detection_streak = 0
no_question_detection_streak = 0
video_lock_reason = None
video_resume_should_enable_auto_scan = False
video_resume_monitor_active = False
video_resume_monitor_inflight = False
video_motion_seen_while_locked = False
video_last_motion_at = None
# True while the video monitor has minimized the app to keep it from flashing
# over the Acellus player during repeated screen samples.
video_monitor_window_minimized = False
escape_event = threading.Event()
escape_listener = None

# Discord RPC runs on its own daemon thread so it never freezes the Tkinter UI.
rpc_stop_event = threading.Event()
rpc_client = None
rpc_thread = None

last_answer = ""
last_essay = ""
pending_action = None
last_auto_continue_signature = None
last_auto_signature = None
last_submit_signature = None
last_apply_signature = None
last_apply_submit_status = "not_run"
last_apply_input_status = "not_checked"
last_auto_essay_signature = None

# Manual essay typing state. The user selects the Acellus editor with a click;
# text is then sent as keyboard events, never via the clipboard.
essay_click_listener = None
essay_typing_active = False
essay_typing_text = ""
essay_typing_target = None


# ==========================================
# MAIN WINDOW AND TABBED LAYOUT
# ==========================================

root = tk.Tk()
# Route otherwise-hidden GUI and thread exceptions into the protected debug log.
def _report_tk_callback_exception(exc_type, exc_value, exc_traceback):
    _idk_debug_log("Tkinter callback exception: " + "".join(traceback.format_exception(exc_type, exc_value, exc_traceback)).rstrip())


def _report_thread_exception(args):
    _idk_debug_log("Background thread exception: " + "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)).rstrip())


root.report_callback_exception = _report_tk_callback_exception
if hasattr(threading, "excepthook"):
    threading.excepthook = _report_thread_exception
_idk_debug_log("IDK THING started. Debug logging is active.")

root.title("IDK THING — umm... I guess do what you want")
root.geometry("900x760")
root.minsize(720, 600)
root.configure(bg=BG)
root.attributes("-topmost", True)
# Keep the application window fully opaque. Window-level alpha makes the
# Windows desktop show through the entire app, which hides the intended image.
# The wallpaper is drawn by the app's own image layers instead.
try:
    root.attributes("-alpha", 1.0)
except tk.TclError:
    pass

# Thin accent frame around the full app content area.
edge_border = tk.Frame(
    root,
    bg=BG,
    bd=0,
    highlightthickness=3,
    highlightbackground=PURPLE,
    highlightcolor=PURPLE
)
# Place the border close to the outer edge of the app's content area.
edge_border.pack(fill="both", expand=True, padx=2, pady=2)

style = ttk.Style(root)
style.theme_use("clam")
style.configure(
    "IDK.TNotebook",
    background=BG,
    borderwidth=0
)
style.configure(
    "IDK.TNotebook.Tab",
    background=PANEL,
    foreground=WHITE,
    padding=(18, 10),
    font=("Segoe UI", 10, "bold")
)
style.map(
    "IDK.TNotebook.Tab",
    background=[("selected", PURPLE)],
    foreground=[("selected", "white")]
)

header = tk.Frame(edge_border, bg=BG)
header.pack(fill="x", padx=20, pady=(14, 8))

tk.Label(
    header, text="IDK THING", font=("Segoe UI", 24, "bold"),
    fg=PURPLE, bg=BG
).pack()
tk.Label(
    header, text="made by yours truly", font=("Segoe UI", 10, "italic"),
    fg=MUTED, bg=BG
).pack(pady=(1, 0))

# ==========================================
# MODERN SIDEBAR NAVIGATION
# ==========================================

app_body = tk.Frame(edge_border, bg=BG)
app_body.pack(fill="both", expand=True, padx=12, pady=(0, 12))

sidebar = tk.Frame(app_body, bg=PANEL, width=175)
sidebar.pack(side="left", fill="y", padx=(0, 10))
sidebar.pack_propagate(False)

content_area = tk.Frame(app_body, bg=BG)
content_area.pack(side="left", fill="both", expand=True)

# Hide the original notebook tabs; the sidebar controls page selection.
style.layout("IDK.TNotebook.Tab", [])

notebook = ttk.Notebook(content_area, style="IDK.TNotebook")
notebook.pack(fill="both", expand=True)

home_tab = tk.Frame(notebook, bg=BG)
settings_tab = tk.Frame(notebook, bg=BG)
answers_tab = tk.Frame(notebook, bg=BG)
essay_tab = tk.Frame(notebook, bg=BG)

notebook.add(home_tab, text="HOME")
notebook.add(settings_tab, text="SETTINGS")
notebook.add(answers_tab, text="ANSWERS")
notebook.add(essay_tab, text="ESSAYS")

# ==========================================
# SIDEBAR BRANDING
# ==========================================

tk.Label(
    sidebar,
    text="IDK THING",
    bg=PANEL,
    fg=PURPLE,
    font=("Segoe UI", 17, "bold")
).pack(anchor="w", padx=15, pady=(22, 2))

tk.Label(
    sidebar,
    text="CONTROL CENTER",
    bg=PANEL,
    fg=MUTED,
    font=("Segoe UI", 8, "bold")
).pack(anchor="w", padx=16, pady=(0, 25))

tk.Label(
    sidebar,
    text="NAVIGATION",
    bg=PANEL,
    fg=MUTED,
    font=("Segoe UI", 8, "bold")
).pack(anchor="w", padx=15, pady=(0, 8))

# ==========================================
# SIDEBAR BUTTONS
# ==========================================

sidebar_buttons = {}


def select_sidebar_page(tab, button):
    notebook.select(tab)
    for item in sidebar_buttons.values():
        item.configure(bg=PANEL, fg=MUTED)
    button.configure(bg=PURPLE, fg="white")


def sidebar_button(label, tab):
    button = tk.Button(
        sidebar,
        text=label,
        command=lambda: select_sidebar_page(tab, button),
        bg=PANEL,
        fg=MUTED,
        activebackground=PURPLE,
        activeforeground="white",
        font=("Segoe UI", 10, "bold"),
        relief="flat",
        bd=0,
        anchor="w",
        padx=16,
        pady=13,
        cursor="hand2"
    )
    button.pack(fill="x", padx=8, pady=3)
    sidebar_buttons[label] = button
    return button


home_nav = sidebar_button("⌂   HOME", home_tab)
settings_nav = sidebar_button("⚙   SETTINGS", settings_tab)
answers_nav = sidebar_button("▤   ANSWERS", answers_tab)
essays_nav = sidebar_button("✎   ESSAYS", essay_tab)

tk.Frame(sidebar, bg=FIELD, height=1).pack(fill="x", padx=12, pady=18)

tk.Label(
    sidebar,
    text="IDK THING",
    bg=PANEL,
    fg=MUTED,
    font=("Segoe UI", 8)
).pack(side="bottom", pady=12)

# Start on HOME.
select_sidebar_page(home_tab, home_nav)

# Only the Settings page is vertically scrollable. The other pages use
# ordinary frames so they do not display unnecessary scrollbars.
_tab_scroll_canvases = {}
_tab_scroll_canvases_by_content = {}
_tab_scrollbars_by_canvas = {}

def _update_tab_wallpaper_position(canvas):
    """Keep a tab's wallpaper aligned with the visible viewport while scrolling."""
    try:
        content = _tab_scroll_canvases_by_content.get(canvas)
        if content is None or not content.winfo_exists():
            return
        label = background_labels.get(content) if "background_labels" in globals() else None
        if label is None or not label.winfo_exists():
            return
        width = max(1, canvas.winfo_width())
        height = max(1, canvas.winfo_height())
        y_offset = int(canvas.canvasy(0))
        label.place(x=0, y=y_offset, width=width, height=height)
        label.lower()
    except Exception:
        pass

def _set_tab_scrollbar(canvas, first, last):
    scrollbar = _tab_scrollbars_by_canvas.get(canvas)
    if scrollbar is not None:
        scrollbar.set(first, last)
    _update_tab_wallpaper_position(canvas)

def make_scrollable_tab(tab):
    """Create the one scrollable page: Settings."""
    shell = tk.Frame(tab, bg=BG, bd=0, highlightthickness=0)
    shell.pack(fill="both", expand=True)
    canvas = tk.Canvas(shell, bg=BG, bd=0, highlightthickness=0)
    scrollbar = ttk.Scrollbar(shell, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=lambda first, last, c=canvas: _set_tab_scrollbar(c, first, last))
    scrollbar.pack(side="right", fill="y")
    canvas.pack(side="left", fill="both", expand=True)

    content = tk.Frame(canvas, bg=BG, bd=0, highlightthickness=0)
    window_id = canvas.create_window((0, 0), window=content, anchor="nw")

    def update_scroll_region(_event=None):
        canvas.configure(scrollregion=canvas.bbox("all"))
        _update_tab_wallpaper_position(canvas)

    def fit_content_width(event):
        canvas.itemconfigure(window_id, width=event.width)
        _update_tab_wallpaper_position(canvas)

    content.bind("<Configure>", update_scroll_region)
    canvas.bind("<Configure>", fit_content_width)
    _tab_scroll_canvases[str(tab)] = canvas
    _tab_scroll_canvases_by_content[canvas] = content
    _tab_scrollbars_by_canvas[canvas] = scrollbar
    return content


def make_static_tab(tab):
    """Create a page that fills its tab without a scrollbar."""
    content = tk.Frame(tab, bg=BG, bd=0, highlightthickness=0)
    content.pack(fill="both", expand=True)
    return content

def _scroll_active_tab(event):
    """Scroll only the selected tab when the pointer is over its viewport."""
    try:
        selected = notebook.select()
        canvas = _tab_scroll_canvases.get(selected)
        if canvas is None or not canvas.winfo_exists():
            return

        # The content frame is embedded in the Canvas but is not a Tk child
        # of it, so widget-parent checks fail. Use screen coordinates instead.
        left = canvas.winfo_rootx()
        top = canvas.winfo_rooty()
        right = left + canvas.winfo_width()
        bottom = top + canvas.winfo_height()
        if not (left <= event.x_root <= right and top <= event.y_root <= bottom):
            return

        delta = getattr(event, "delta", 0)
        if delta:
            steps = int(-delta / 120)
            if steps == 0:
                steps = -1 if delta > 0 else 1
            canvas.yview_scroll(steps * 3, "units")
        elif getattr(event, "num", None) == 4:
            canvas.yview_scroll(-3, "units")
        elif getattr(event, "num", None) == 5:
            canvas.yview_scroll(3, "units")
        return "break"
    except Exception:
        return

root.bind_all("<MouseWheel>", _scroll_active_tab, add="+")
root.bind_all("<Button-4>", _scroll_active_tab, add="+")
root.bind_all("<Button-5>", _scroll_active_tab, add="+")

home_content = make_static_tab(home_tab)
settings_content = make_scrollable_tab(settings_tab)
answers_content = make_static_tab(answers_tab)
essay_content = make_static_tab(essay_tab)

# ==========================================
# OPTIONAL IMAGE / GIF BACKGROUND
# ==========================================

def is_background_url(value):
    return str(value).strip().lower().startswith(("http://", "https://"))


background_path = (
    SAVED_BACKGROUND
    if SAVED_BACKGROUND and (is_background_url(SAVED_BACKGROUND) or os.path.isfile(SAVED_BACKGROUND))
    else ""
)
background_is_animated = False
background_frames = []
background_delays = []
background_frame_index = 0
background_labels = {}
background_photo_refs = {}
background_animation_job = None

# The wallpaper belongs ONLY to the Home page. The header, navigation sidebar,
# Settings, Answers, Essays, and the space around the Home page keep the normal
# solid theme background. This prevents the image from bleeding outside Home.
outer_background_labels = {}
home_background_label = tk.Label(
    home_content,
    bd=0,
    highlightthickness=0,
    padx=0,
    pady=0,
    bg=BG
)
home_background_label.place(x=0, y=0, relwidth=1, relheight=1)
home_background_label.lower()
background_labels[home_content] = home_background_label


def save_background_setting(path_value):
    try:
        try:
            with open(THEME_FILE, "r", encoding="utf-8") as theme_file:
                settings_data = json.load(theme_file)
        except Exception:
            settings_data = {}
        settings_data["hue"] = int(accent_color_var.get()) if "accent_color_var" in globals() else SAVED_HUE
        settings_data["background"] = path_value or ""
        temporary_file = THEME_FILE + ".tmp"
        with open(temporary_file, "w", encoding="utf-8") as theme_file:
            json.dump(settings_data, theme_file, indent=2)
        os.replace(temporary_file, THEME_FILE)
    except Exception as error:
        print("Could not save background setting:", error)


def _render_background_frame(frame_index):
    """Fill the entire visible Home content area with the selected wallpaper."""
    if not background_frames:
        return

    try:
        if not home_content.winfo_exists() or not home_background_label.winfo_exists():
            return

        # Let Tk finish processing notebook/page geometry before sizing the image.
        root.update_idletasks()
        width = int(home_content.winfo_width())
        height = int(home_content.winfo_height())

        # During startup Tk can briefly report a tiny size. Retry after the page
        # has been laid out instead of leaving a small image in one corner.
        if width < 100 or height < 100:
            root.after(160, _render_background_frame, frame_index)
            return

        source_frame = background_frames[frame_index % len(background_frames)]
        brightness = (
            background_brightness_var.get() / 100.0
            if "background_brightness_var" in globals()
            else SAVED_BG_BRIGHTNESS / 100.0
        )
        processed = ImageEnhance.Brightness(source_frame).enhance(brightness)

        # Stretch the complete image to the exact Home page dimensions. The
        # label itself is anchored to all four edges, so it cannot remain in
        # its original image-sized corner when the window is resized.
        fitted = processed.resize((width, height), Image.Resampling.LANCZOS)
        photo = ImageTk.PhotoImage(fitted)

        home_background_label.configure(image=photo, bg=BG)
        home_background_label.image = photo  # Keep a strong reference for Tk.
        background_photo_refs[home_content] = photo
        home_background_label.place(
            x=0, y=0, relwidth=1.0, relheight=1.0,
            width=0, height=0, bordermode="outside"
        )
        home_background_label.lower()
    except Exception as error:
        print("Could not render Home tab background:", error)


def _animate_background():
    global background_frame_index, background_animation_job
    if not background_frames or not background_is_animated:
        background_animation_job = None
        return
    background_frame_index = (background_frame_index + 1) % len(background_frames)
    _render_background_frame(background_frame_index)
    delay = background_delays[background_frame_index] if background_delays else 100
    background_animation_job = root.after(max(40, delay), _animate_background)


def set_background_image(path_value, image_data=None):
    global background_path, background_frames, background_delays
    global background_frame_index, background_animation_job, background_is_animated
    if background_animation_job is not None:
        try:
            root.after_cancel(background_animation_job)
        except Exception:
            pass
        background_animation_job = None
    background_frames = []
    background_delays = []
    background_frame_index = 0
    background_is_animated = False
    background_photo_refs.clear()

    if not path_value:
        background_path = ""
        home_background_label.configure(image="")
        home_background_label.image = None
        save_background_setting("")
        background_status_var.set("Using the normal theme background.")
        return

    try:
        if image_data is not None:
            image_source = io.BytesIO(image_data)
        elif is_background_url(path_value):
            raise ValueError("The image URL has not finished downloading yet.")
        else:
            image_source = path_value

        with Image.open(image_source) as source:
            background_is_animated = (source.format == "GIF" and getattr(source, "n_frames", 1) > 1)
            for frame in ImageSequence.Iterator(source):
                # Limit frame size and count to keep wallpaper memory usage reasonable.
                frame_image = frame.convert("RGBA")
                frame_image.thumbnail((1280, 800), Image.Resampling.BILINEAR)
                background_frames.append(frame_image.copy())
                background_delays.append(max(40, int(frame.info.get("duration", source.info.get("duration", 100)))))
                if len(background_frames) >= 60:
                    break
        if not background_frames:
            raise ValueError("The selected image contains no readable frames.")

        background_path = path_value
        _render_background_frame(0)
        save_background_setting(background_path)
        if background_is_animated and len(background_frames) > 1:
            background_animation_job = root.after(max(40, background_delays[0]), _animate_background)
        display_name = os.path.basename(urlsplit(path_value).path) if is_background_url(path_value) else os.path.basename(path_value)
        background_status_var.set("Background: " + (display_name or "online image"))
    except Exception as error:
        background_path = ""
        background_frames = []
        background_delays = []
        background_is_animated = False
        messagebox.showerror("Background image", "Could not load that image or GIF:\n" + str(error))
        background_status_var.set("Could not load the selected background.")


def choose_background_image():
    from tkinter import filedialog
    selected = filedialog.askopenfilename(
        title="Choose a background image",
        filetypes=[("Images and GIFs", "*.png *.jpg *.jpeg *.gif"), ("All files", "*.*")]
    )
    if selected:
        set_background_image(selected)


def load_background_from_url():
    url = background_url_var.get().strip()
    if not url:
        messagebox.showwarning("Background URL", "Paste a direct image URL first.")
        return
    if not is_background_url(url):
        messagebox.showwarning("Background URL", "The URL must start with http:// or https://")
        return
    background_status_var.set("Downloading background image...")
    threading.Thread(target=_download_background_worker, args=(url,), daemon=True).start()


def _download_background_worker(url):
    image_data = None
    error_message = None
    try:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0 IDK-THING"}
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            content_type = response.headers.get("Content-Type", "").lower()
            image_data = response.read(25 * 1024 * 1024 + 1)
        if len(image_data) > 25 * 1024 * 1024:
            raise ValueError("The image is larger than the 25 MB limit.")
        if content_type and not content_type.startswith("image/"):
            raise ValueError("That link did not return an image. Use a direct PNG, JPG, or GIF URL.")
        with Image.open(io.BytesIO(image_data)) as check_image:
            check_image.verify()
    except Exception as error:
        error_message = str(error)
    root.after(0, lambda: _finish_background_download(url, image_data, error_message))


def _finish_background_download(url, image_data, error_message):
    if error_message:
        background_status_var.set("Could not download background image.")
        messagebox.showerror("Background URL", "Could not load that URL:\n" + error_message)
        return
    set_background_image(url, image_data=image_data)


background_resize_job = None

def refresh_background_on_resize(_event=None):
    global background_resize_job
    if not background_frames:
        return
    if background_resize_job is not None:
        try:
            root.after_cancel(background_resize_job)
        except Exception:
            pass
    background_resize_job = root.after(120, _render_background_frame, background_frame_index)

home_content.bind("<Configure>", refresh_background_on_resize, add="+")
home_tab.bind("<Configure>", refresh_background_on_resize, add="+")
home_tab.bind("<Map>", refresh_background_on_resize, add="+")

# Re-render after page switches and window resizes. A few delayed layout passes
# cover the initial Tk/ttk notebook geometry settling on Windows.
notebook.bind("<<NotebookTabChanged>>", refresh_background_on_resize, add="+")
root.bind("<Configure>", refresh_background_on_resize, add="+")
root.after_idle(lambda: root.after(180, _render_background_frame, background_frame_index))
root.after(450, _render_background_frame, background_frame_index)
root.after(900, _render_background_frame, background_frame_index)

# ==========================================
# API KEY FUNCTIONS
# ==========================================

def save_api_key():

    key = api_entry.get().strip()

    if not key:
        messagebox.showwarning(
            "API Key",
            "Enter your Gemini API key first."
        )
        return

    try:

        keyring.set_password(
            SERVICE_NAME,
            ACCOUNT_NAME,
            key
        )

        status_var.set(
            "API key saved securely."
        )

        messagebox.showinfo(
            "Saved",
            "Your API key was saved in Windows Credential Manager."
        )

    except Exception as error:

        messagebox.showerror(
            "Save Error",
            str(error)
        )


def load_api_key():

    try:

        saved = keyring.get_password(
            SERVICE_NAME,
            ACCOUNT_NAME
        )

        if saved:

            api_entry.insert(
                0,
                saved
            )

            status_var.set(
                "Saved API key loaded."
            )

    except Exception as error:

        status_var.set(
            "Could not load API key: " + str(error)
        )


def delete_api_key():

    global client

    try:

        saved = keyring.get_password(
            SERVICE_NAME,
            ACCOUNT_NAME
        )

        if not saved:

            messagebox.showinfo(
                "API Key",
                "No saved API key was found."
            )

            return

        if messagebox.askyesno(
            "Delete Key",
            "Delete your saved Gemini API key?"
        ):

            keyring.delete_password(
                SERVICE_NAME,
                ACCOUNT_NAME
            )

            api_entry.delete(
                0,
                tk.END
            )

            client = None

            status_var.set(
                "Saved API key deleted."
            )

    except Exception as error:

        messagebox.showerror(
            "Delete Error",
            str(error)
        )


# ==========================================
# GEMINI CONNECTION
# ==========================================

def save_acellus_login():
    """Save the student's Acellus ID and password in the OS credential vault."""
    student_id = acellus_id_entry.get().strip()
    password = acellus_password_entry.get()
    if not student_id or not password:
        messagebox.showwarning("Acellus Login", "Enter both your Acellus ID and password first.")
        return
    try:
        keyring.set_password(ACELLUS_LOGIN_SERVICE, ACELLUS_ID_ACCOUNT, student_id)
        keyring.set_password(ACELLUS_LOGIN_SERVICE, ACELLUS_PASSWORD_ACCOUNT, password)
        status_var.set("Acellus login saved securely in Windows Credential Manager.")
        messagebox.showinfo(
            "Acellus Login Saved",
            "Your Acellus ID and password were saved in Windows Credential Manager. "
            "They are not stored in the Python script or theme settings file."
        )
    except Exception as error:
        messagebox.showerror("Acellus Login Save Error", str(error))


def load_acellus_login():
    """Load saved Acellus credentials into the Settings fields."""
    try:
        saved_id = keyring.get_password(ACELLUS_LOGIN_SERVICE, ACELLUS_ID_ACCOUNT)
        saved_password = keyring.get_password(ACELLUS_LOGIN_SERVICE, ACELLUS_PASSWORD_ACCOUNT)
        if saved_id:
            acellus_id_entry.delete(0, tk.END)
            acellus_id_entry.insert(0, saved_id)
        if saved_password:
            acellus_password_entry.delete(0, tk.END)
            acellus_password_entry.insert(0, saved_password)
        if saved_id and saved_password:
            status_var.set("Saved Acellus login loaded from Windows Credential Manager.")
    except Exception as error:
        status_var.set("Could not load saved Acellus login: " + str(error))


def delete_acellus_login():
    """Delete saved Acellus credentials from the OS credential vault."""
    if not messagebox.askyesno("Delete Acellus Login", "Delete the saved Acellus ID and password?"):
        return
    errors = []
    for account in (ACELLUS_ID_ACCOUNT, ACELLUS_PASSWORD_ACCOUNT):
        try:
            keyring.delete_password(ACELLUS_LOGIN_SERVICE, account)
        except keyring.errors.PasswordDeleteError:
            pass
        except Exception as error:
            errors.append(str(error))
    acellus_id_entry.delete(0, tk.END)
    acellus_password_entry.delete(0, tk.END)
    if errors:
        messagebox.showerror("Delete Acellus Login", "Could not delete every saved item:\n" + "\n".join(errors))
    else:
        status_var.set("Saved Acellus login deleted.")


def _save_acellus_auto_login_preference():
    """Persist only the ON/OFF preference; credentials stay in keyring."""
    try:
        try:
            with open(THEME_FILE, "r", encoding="utf-8") as theme_file:
                settings_data = json.load(theme_file)
        except Exception:
            settings_data = {}
        settings_data["acellus_auto_login_enabled"] = bool(acellus_auto_login_var.get())
        settings_data["acellus_auto_login_home_toggle_initialized"] = True
        temporary_file = THEME_FILE + ".tmp"
        with open(temporary_file, "w", encoding="utf-8") as theme_file:
            json.dump(settings_data, theme_file, indent=2)
        os.replace(temporary_file, THEME_FILE)
    except Exception as error:
        print("Could not save Acellus auto-login preference:", error)


def on_acellus_auto_login_toggle():
    # Do not allow either mirrored checkbox to re-enable login after a successful
    # credential entry during this run. Both controls share the same variable.
    if acellus_auto_login_locked_after_success:
        acellus_auto_login_var.set(False)
        return
    if not acellus_auto_login_var.get():
        acellus_login_cancel_event.set()
        # Turning Auto Login off and back on is an explicit request to re-arm
        # the current visible sign-in page (useful after correcting credentials).
        if not acellus_auto_login_locked_after_success:
            globals()["acellus_login_page_handled"] = False
            globals()["acellus_login_waiting_for_page_change"] = False
            globals()["acellus_login_submitted_at"] = 0.0
            globals()["acellus_login_last_attempt_at"] = 0.0
        status_var.set("Automatic Acellus login is OFF.")
    else:
        acellus_login_cancel_event.clear()
        status_var.set("Automatic Acellus login is ON. The sign-in page will be checked automatically.")
    _save_acellus_auto_login_preference()


def _lock_acellus_auto_login_after_success():
    """Uncheck and disable both mirrored Auto Login controls after sign-in."""
    global acellus_auto_login_locked_after_success
    acellus_auto_login_locked_after_success = True
    acellus_auto_login_var.set(False)
    acellus_login_cancel_event.set()

    for widget_name in ("auto_login_home_checkbox", "acellus_auto_login_checkbox"):
        widget = globals().get(widget_name)
        if widget is not None:
            try:
                widget.configure(state="disabled", disabledforeground="#737b8f")
            except Exception:
                try:
                    widget.configure(state="disabled")
                except Exception:
                    pass

    # Save OFF for this session. Startup intentionally defaults it back ON.
    _save_acellus_auto_login_preference()


def _login_coordinate(data, x_key, y_key, screen_width, screen_height):
    x_value = data.get(x_key)
    y_value = data.get(y_key)
    if not (
        isinstance(x_value, (int, float)) and isinstance(y_value, (int, float))
        and 0 <= x_value <= 1000 and 0 <= y_value <= 1000
    ):
        return None
    return (
        max(0, min(screen_width - 1, round(float(x_value) * screen_width / 1000))),
        max(0, min(screen_height - 1, round(float(y_value) * screen_height / 1000))),
    )


def _update_acellus_login_page_indicator(detected):
    """Update the Home-tab read-only indicator for actual login-page visibility."""
    try:
        if "acellus_login_page_detected_var" in globals():
            acellus_login_page_detected_var.set(bool(detected))
    except Exception:
        pass


def _acellus_login_page_disappeared():
    """Rearm the next login page and lock the toggle only after sign-in succeeds."""
    global acellus_login_page_handled, acellus_login_waiting_for_page_change
    global acellus_login_submitted_at

    acellus_login_page_handled = False
    if acellus_login_waiting_for_page_change:
        acellus_login_waiting_for_page_change = False
        acellus_login_submitted_at = 0.0
        _idk_debug_log("Acellus Student Sign-In page disappeared after submit; treating sign-in as successful.")
        _lock_acellus_auto_login_after_success()
        status_var.set("Acellus sign-in completed. Auto Login is now OFF and locked for this session.")


def _handle_acellus_login_result(data):
    """Handle a Student Sign-In page once per page appearance."""
    global acellus_login_in_progress, acellus_login_page_handled
    global acellus_login_last_attempt_at, busy
    global pending_action, no_question_detection_streak, video_motion_detection_streak

    login_page_detected = bool(data.get("login_page", False))
    _update_acellus_login_page_indicator(login_page_detected)
    _idk_debug_log(
        "Login page analysis result: "
        f"detected={login_page_detected}; confidence={data.get('login_confidence', 'n/a')}; "
        f"button={str(data.get('login_button_label', ''))[:30]!r}; "
        f"auto_login_enabled={bool(acellus_auto_login_var.get()) if 'acellus_auto_login_var' in globals() else False}"
    )
    if not login_page_detected:
        # A confirmed non-login screen rearms the next login-page appearance.
        _acellus_login_page_disappeared()
        return False

    if acellus_login_page_handled:
        status_var.set("This Acellus login page was already handled. Waiting for it to close before trying again.")
        return True

    pending_action = None
    no_question_detection_streak = 0
    video_motion_detection_streak = 0
    busy = False
    try:
        scan_button.config(state="normal")
        apply_button.config(state="disabled")
        type_essay_button.config(state="disabled")
    except Exception:
        pass

    if not acellus_auto_login_var.get():
        status_var.set("Acellus Student Sign-In detected. Turn on AUTO LOGIN from Home or Settings to fill it automatically.")
        return True

    if acellus_login_in_progress:
        status_var.set("Acellus auto-login is already running.")
        return True

    # Avoid submitting the same login form repeatedly on consecutive auto-scans.
    now = time.monotonic()
    if now - acellus_login_last_attempt_at < 20.0:
        status_var.set("Acellus sign-in was just attempted. Waiting for the login page to update.")
        return True

    try:
        student_id = acellus_id_entry.get().strip()
        password = acellus_password_entry.get()
    except Exception:
        student_id = password = ""

    if not student_id or not password:
        try:
            student_id = keyring.get_password(ACELLUS_LOGIN_SERVICE, ACELLUS_ID_ACCOUNT) or ""
            password = keyring.get_password(ACELLUS_LOGIN_SERVICE, ACELLUS_PASSWORD_ACCOUNT) or ""
        except Exception:
            student_id = password = ""

    if not student_id or not password:
        _idk_debug_log(
            "Login page detected but credentials are missing from both Settings fields and Windows Credential Manager. "
            f"student_id_present={bool(student_id)}; password_present={bool(password)}"
        )
        status_var.set("Acellus sign-in detected, but saved credentials are missing. Open Settings and click SAVE LOGIN.")
        return True

    try:
        login_confidence = float(data.get("login_confidence", 0))
    except (TypeError, ValueError):
        login_confidence = 0.0
    login_button_label = " ".join(str(data.get("login_button_label", "")).casefold().split()).strip(" .,:;!?-")
    if login_button_label not in {"sign in", "log in"}:
        _idk_debug_log(f"Login detection rejected: button label was {login_button_label!r}, expected Sign In or Log In.")
        status_var.set("Acellus sign-in detected, but the Sign In button was not identified clearly. No fields were changed.")
        return True
    if login_confidence < 0.97:
        _idk_debug_log(f"Login detection rejected: confidence {login_confidence:.3f} is below 0.97.")
        status_var.set("Acellus sign-in detected, but field coordinates were not clear enough. No login was attempted.")
        return True

    screen_width, screen_height = pyautogui.size()
    id_point = _login_coordinate(data, "acellus_id_x", "acellus_id_y", screen_width, screen_height)
    password_point = _login_coordinate(data, "acellus_password_x", "acellus_password_y", screen_width, screen_height)
    button_point = _login_coordinate(data, "login_button_x", "login_button_y", screen_width, screen_height)
    if not id_point or not password_point or not button_point:
        _idk_debug_log(
            f"Login detection rejected: missing coordinates; id={bool(id_point)}; "
            f"password={bool(password_point)}; sign_in={bool(button_point)}."
        )
        status_var.set("Acellus sign-in detected, but one or more field locations were missing. No login was attempted.")
        return True

    # Require distinct, plausible field locations; reject coordinates that cluster on one control.
    if abs(id_point[1] - password_point[1]) < 18 or abs(password_point[1] - button_point[1]) < 18:
        _idk_debug_log(
            f"Login detection rejected: coordinates too close; id={id_point}; "
            f"password={password_point}; sign_in={button_point}."
        )
        status_var.set("Acellus sign-in coordinates did not look like separate ID, password, and Sign In controls. No login was attempted.")
        return True

    acellus_login_in_progress = True
    acellus_login_page_handled = True  # One login attempt per visible login-page session.
    acellus_login_last_attempt_at = now
    acellus_login_cancel_event.clear()
    busy = True
    _idk_debug_log(
        f"Starting Acellus credential entry: id_point={id_point}; "
        f"password_point={password_point}; sign_in_point={button_point}; "
        f"screen={screen_width}x{screen_height}. Credentials are not logged."
    )
    status_var.set("Acellus Student Sign-In detected — filling the saved ID and password...")
    try:
        root.attributes("-topmost", False)
        root.withdraw()
        root.update_idletasks()
        threading.Thread(
            target=_acellus_login_worker,
            args=(student_id, password, id_point, password_point, button_point),
            name="IDK-THING-Acellus-Auto-Login",
            daemon=True
        ).start()
    except Exception as error:
        acellus_login_in_progress = False
        busy = False
        try:
            root.deiconify()
            root.attributes("-topmost", True)
        except Exception:
            pass
        status_var.set("Could not start Acellus auto-login: " + str(error))
    return True


def _acellus_login_worker(student_id, password, id_point, password_point, button_point):
    """Fill Student Sign-In and click the detected Sign In button."""
    success = False
    error_message = None
    try:
        if closing or acellus_login_cancel_event.is_set() or escape_event.is_set():
            raise InterruptedError("Acellus auto-login was cancelled.")

        _idk_debug_log("Auto-login worker: clicking the Acellus ID field.")
        pyautogui.click(*id_point)
        time.sleep(0.18)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.press("backspace")
        if not type_text_interruptibly(student_id, interval=0.010):
            raise InterruptedError("Acellus ID entry was cancelled.")
        _idk_debug_log("Auto-login worker: Acellus ID field typing completed.")

        if closing or acellus_login_cancel_event.is_set() or escape_event.is_set():
            raise InterruptedError("Acellus auto-login was cancelled.")
        _idk_debug_log("Auto-login worker: clicking the Acellus password field.")
        pyautogui.click(*password_point)
        time.sleep(0.18)
        pyautogui.hotkey("ctrl", "a")
        pyautogui.press("backspace")
        if not type_text_interruptibly(password, interval=0.012):
            raise InterruptedError("Acellus password entry was cancelled.")
        _idk_debug_log("Auto-login worker: password field typing completed. Password is not logged.")

        if closing or acellus_login_cancel_event.is_set() or escape_event.is_set():
            raise InterruptedError("Acellus auto-login was cancelled before Sign In.")
        time.sleep(0.25)
        _idk_debug_log("Auto-login worker: clicking the detected Sign In button.")
        pyautogui.click(*button_point)
        time.sleep(0.8)
        success = True
        _idk_debug_log("Auto-login worker: ID/password entry and Sign In click completed; awaiting page-change confirmation.")
    except InterruptedError as error:
        error_message = str(error)
        _idk_debug_log("Auto-login worker cancelled: " + error_message)
    except Exception as error:
        error_message = str(error)
        _idk_log_exception("Acellus auto-login worker failed", error)
    if not closing:
        try:
            root.after(0, _finish_acellus_login, success, error_message)
        except Exception:
            pass


def _finish_acellus_login(success, error_message=None):
    global acellus_login_in_progress, busy
    global acellus_login_waiting_for_page_change, acellus_login_submitted_at
    global acellus_login_page_handled, acellus_login_last_attempt_at
    acellus_login_in_progress = False
    busy = False
    if closing:
        return
    try:
        root.deiconify()
        root.attributes("-topmost", True)
        scan_button.config(state="normal")
    except Exception:
        pass
    if success:
        # Do not lock Auto Login merely because clicks were sent. Confirm that
        # Acellus actually left the Student Sign-In page on a subsequent check.
        acellus_login_waiting_for_page_change = True
        acellus_login_submitted_at = time.monotonic()
        status_var.set("Credentials typed and Sign In clicked. Checking whether Acellus accepted the login...")
    elif error_message:
        acellus_login_page_handled = False
        acellus_login_last_attempt_at = time.monotonic()
        _idk_debug_log("Acellus login action did not complete. The page remains eligible for a later retry.")
        status_var.set("Acellus auto-login stopped: " + error_message)


# ==========================================
# PASSWORD-PROTECTED DEBUG CMD CONSOLE
# ==========================================

def _close_debug_console():
    """Close the CMD debug window and its PowerShell log-tail child process."""
    global debug_console_process
    process = debug_console_process
    debug_console_process = None
    if process is not None:
        try:
            if process.poll() is None and sys.platform == "win32":
                startup = subprocess.STARTUPINFO()
                startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startup.wShowWindow = subprocess.SW_HIDE
                subprocess.run(
                    ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    startupinfo=startup,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=8,
                    check=False,
                )
            elif process.poll() is None:
                process.terminate()
        except Exception as error:
            _idk_log_exception("Could not close debug CMD window", error)
    for path in (DEBUG_CONSOLE_CMD_PATH, DEBUG_CONSOLE_PS1_PATH):
        try:
            if os.path.isfile(path):
                os.remove(path)
        except Exception:
            pass
    _idk_debug_log("Debug CMD console closed.")


def delete_debug_console_password():
    """Delete the saved password and immediately close any open debug console."""
    try:
        saved = keyring.get_password(DEBUG_PASSWORD_SERVICE, DEBUG_PASSWORD_ACCOUNT)
        if not saved:
            _close_debug_console()
            debug_password_entry.delete(0, tk.END)
            status_var.set("No saved debug password was found. Debug console is closed.")
            return
        if not messagebox.askyesno(
            "Delete Debug Password",
            "Delete the saved debug password? This will also close the debug CMD window.",
            parent=root,
        ):
            return
        keyring.delete_password(DEBUG_PASSWORD_SERVICE, DEBUG_PASSWORD_ACCOUNT)
        debug_password_entry.delete(0, tk.END)
        _close_debug_console()
        _idk_debug_log("Saved debug-console password was deleted.")
        status_var.set("Debug password deleted. The debug CMD window has been closed.")
    except Exception as error:
        _idk_log_exception("Could not delete debug-console password", error)
        messagebox.showerror("Debug Password", str(error), parent=root)


def _start_debug_console():
    """Open a persistent CMD window that streams the live log directly.

    Do not create/execute a temporary .cmd file here: passing a quoted batch
    path as an argument to cmd.exe /k caused CMD to receive literal escaped
    quotes on some Windows builds. Instead, start PowerShell directly inside
    the new CMD console and tail the log with Get-Content -Wait.
    """
    global debug_console_process
    if sys.platform != "win32":
        raise OSError("The CMD debug console is available on Windows only.")
    if debug_console_process is not None and debug_console_process.poll() is None:
        status_var.set("The IDK THING debug CMD console is already open.")
        return

    comspec = os.environ.get("COMSPEC") or os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"
    )
    if not os.path.isfile(comspec):
        comspec = "cmd.exe"

    safe_log_path = str(DEBUG_LOG_PATH).replace("'", "''")
    ps_command = (
        "$ErrorActionPreference = 'Continue'; "
        "Write-Host 'IDK THING live diagnostics. Passwords and student credentials are never printed.' -ForegroundColor Cyan; "
        f"$LogFile = '{safe_log_path}'; "
        "if (-not (Test-Path -LiteralPath $LogFile)) { "
        "New-Item -ItemType File -Path $LogFile -Force | Out-Null }; "
        "Write-Host ('Watching live log: ' + $LogFile) -ForegroundColor DarkGray; "
        "Get-Content -LiteralPath $LogFile -Tail 100 -Wait -ErrorAction Continue"
    )
    # Supplying a single, explicitly quoted Windows command line avoids
    # list2cmdline re-escaping quotes inside cmd.exe's /k command string.
    command_line = (
        f'"{comspec}" /k powershell.exe -NoLogo -NoProfile -NoExit '
        f'-Command "{ps_command}"'
    )
    _idk_debug_log("Starting persistent CMD console with direct PowerShell live-log tail.")
    debug_console_process = subprocess.Popen(
        command_line,
        executable=comspec,
        creationflags=(
            getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        ),
        close_fds=False,
    )
    _idk_debug_log(
        f"Password authenticated; persistent live-log CMD console started (PID {debug_console_process.pid})."
    )
    status_var.set("Debug CMD opened. Live diagnostics are streaming in the console.")

def open_debug_console():
    """Authenticate or perform first-use password setup, then open the CMD window.

    There is intentionally no Save/Update Password button. On first use, the
    password typed into the existing masked entry is confirmed once and saved
    directly to Windows Credential Manager. It is never written to this script.
    """
    typed_password = debug_password_entry.get()
    debug_password_entry.delete(0, tk.END)
    if not typed_password:
        messagebox.showwarning("Debug Console", "Enter a password first.", parent=root)
        return

    try:
        saved_password = keyring.get_password(DEBUG_PASSWORD_SERVICE, DEBUG_PASSWORD_ACCOUNT)
    except Exception as error:
        _idk_log_exception("Could not read debug-console password", error)
        messagebox.showerror(
            "Debug Console",
            "Could not access Windows Credential Manager.\n\n" + str(error),
            parent=root,
        )
        return

    if not saved_password:
        confirmation = simpledialog.askstring(
            "Create Debug Password",
            "No debug password is saved yet. Re-enter your chosen password to confirm it:",
            show="*",
            parent=root,
        )
        if confirmation is None:
            status_var.set("Debug password setup cancelled.")
            return
        if not hmac.compare_digest(str(typed_password), str(confirmation)):
            messagebox.showerror(
                "Debug Console",
                "The passwords did not match. Enter your chosen password again.",
                parent=root,
            )
            return
        if len(typed_password) < 4:
            messagebox.showwarning(
                "Debug Console",
                "Choose a password with at least 4 characters.",
                parent=root,
            )
            return
        try:
            keyring.set_password(DEBUG_PASSWORD_SERVICE, DEBUG_PASSWORD_ACCOUNT, typed_password)
            _idk_debug_log("First-use debug-console password was created in Windows Credential Manager.")
            status_var.set("Debug password created securely. Opening debug CMD...")
        except Exception as error:
            _idk_log_exception("Could not save first-use debug-console password", error)
            messagebox.showerror(
                "Debug Console",
                "Could not save the password in Windows Credential Manager.\n\n" + str(error),
                parent=root,
            )
            return
    elif not hmac.compare_digest(str(typed_password), str(saved_password)):
        _idk_debug_log("A debug-console authentication attempt was rejected.")
        messagebox.showerror("Debug Console", "Incorrect debug password.", parent=root)
        return

    try:
        _start_debug_console()
    except Exception as error:
        _idk_log_exception("Could not open debug CMD console", error)
        messagebox.showerror("Debug Console", "Could not open the CMD debug console.\n\n" + str(error), parent=root)


# ==========================================
# ACELLUS APP STARTUP + WATCHDOG
# ==========================================

def _acellus_process_is_running():
    """Check for AcellusWinUI3.exe directly, including packaged apps with generic host windows."""
    if sys.platform != "win32":
        return False
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_HIDE
    try:
        result = subprocess.run(
            ["tasklist.exe", "/FI", "IMAGENAME eq AcellusWinUI3.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=6,
            startupinfo=startupinfo,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        output = (result.stdout or "").casefold()
        return "acelluswinui3.exe" in output and "no tasks are running" not in output
    except Exception as error:
        _idk_debug_log("Acellus process check failed: " + str(error))
        return False


def _wait_for_acellus_start(timeout_seconds=8.0):
    """Wait for the AcellusWinUI3.exe process or a visible native Acellus app window.

    Browser tabs with Acellus in their title are not accepted as the desktop app.
    """
    deadline = time.monotonic() + max(0.5, float(timeout_seconds))
    while time.monotonic() < deadline and not closing:
        if _acellus_process_is_running() or _acellus_app_window_is_open():
            return True
        time.sleep(0.5)
    return False


def _acellus_app_window_is_open():
    """Return True only for a visible native Acellus app window.

    A browser tab can have a title such as "Acellus - Brave". That is not
    proof that the Windows Acellus application is open, so browser processes
    are explicitly ignored even when their window title contains "Acellus".
    """
    if sys.platform != "win32":
        return False

    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        found = []
        browser_processes = {
            "brave.exe", "chrome.exe", "msedge.exe", "firefox.exe",
            "opera.exe", "vivaldi.exe", "browser.exe"
        }
        enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def enum_callback(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True

                length = user32.GetWindowTextLengthW(hwnd)
                title = ""
                if length > 0:
                    title_buffer = ctypes.create_unicode_buffer(length + 1)
                    user32.GetWindowTextW(hwnd, title_buffer, length + 1)
                    title = title_buffer.value.strip()

                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if not pid.value:
                    return True

                PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
                process = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
                if not process:
                    return True

                try:
                    size = ctypes.c_ulong(32768)
                    exe_buffer = ctypes.create_unicode_buffer(size.value)
                    if not kernel32.QueryFullProcessImageNameW(process, 0, exe_buffer, ctypes.byref(size)):
                        return True
                    exe_path = exe_buffer.value
                    exe_name = os.path.basename(exe_path).casefold()
                finally:
                    kernel32.CloseHandle(process)

                # Ignore Brave/Chrome/Edge/etc. even if the tab title says Acellus.
                if exe_name in browser_processes:
                    if title and "acellus" in title.casefold():
                        _idk_debug_log(
                            "Ignoring browser tab as Acellus app: "
                            f"hwnd={int(hwnd)}; pid={pid.value}; title={title!r}; exe={exe_path!r}"
                        )
                    return True

                # The installed Acellus desktop app is expected to run as AcellusWinUI3.exe.
                if exe_name == "acelluswinui3.exe":
                    found.append((title, exe_path, pid.value))
                    _idk_debug_log(
                        "Native Acellus application window detected: "
                        f"hwnd={int(hwnd)}; pid={pid.value}; title={title!r}; exe={exe_path!r}"
                    )
                    return False

                # Some packaged Windows apps expose their top-level window through
                # ApplicationFrameHost. Accept it only when it has an Acellus title.
                if exe_name == "applicationframehost.exe" and title and "acellus" in title.casefold():
                    found.append((title, exe_path, pid.value))
                    _idk_debug_log(
                        "Acellus packaged-app host window detected: "
                        f"hwnd={int(hwnd)}; pid={pid.value}; title={title!r}; exe={exe_path!r}"
                    )
                    return False
            except Exception as error:
                _idk_debug_log("Acellus window enumeration item failed: " + str(error))
            return True

        callback = enum_proc_type(enum_callback)
        user32.EnumWindows(callback, 0)
        return bool(found)
    except Exception as error:
        _idk_debug_log("Acellus native-window check failed: " + str(error))
        return False


def _powershell_startapp_info():
    """Find the installed Acellus Start-menu app and its Windows AUMID."""
    if sys.platform != "win32":
        return None
    command = r"""
$entries = @(Get-StartApps | Where-Object {
    ($_.Name -match 'Acellus' -or $_.AppID -match 'Acellus|GoldKeyCorporation') -and $_.AppID
})
if ($entries.Count -gt 0) {
    $entry = $entries | Sort-Object @{Expression={ if ($_.Name -eq 'Acellus') { 0 } elseif ($_.Name -match '^Acellus') { 1 } else { 2 } }} | Select-Object -First 1
    [pscustomobject]@{ Name = $entry.Name; AppID = $entry.AppID } | ConvertTo-Json -Compress
    exit 0
}
$packages = @(Get-AppxPackage | Where-Object {
    $_.Name -match 'Acellus|GoldKeyCorporation' -or $_.PackageFamilyName -match 'Acellus|GoldKeyCorporation'
})
foreach ($pkg in $packages) {
    try {
        $manifest = Get-AppxPackageManifest $pkg
        $apps = @($manifest.Package.Applications.Application)
        foreach ($app in $apps) {
            if ($app.Id) {
                [pscustomobject]@{ Name = $pkg.Name; AppID = ($pkg.PackageFamilyName + '!' + $app.Id) } | ConvertTo-Json -Compress
                exit 0
            }
        }
    } catch {}
}
"""
    startupinfo = None
    creationflags = 0
    if hasattr(subprocess, "STARTUPINFO"):
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=20,
            startupinfo=startupinfo,
            creationflags=creationflags,
            check=False,
        )
        output = (result.stdout or "").strip()
        if not output:
            return None
        # PowerShell may emit multiple JSON lines on some Windows builds.
        for line in reversed([line.strip() for line in output.splitlines() if line.strip()]):
            try:
                parsed = json.loads(line)
            except Exception:
                continue
            if isinstance(parsed, list):
                parsed = parsed[0] if parsed else None
            if isinstance(parsed, dict) and parsed.get("AppID"):
                return parsed
    except Exception as error:
        print("Could not query the Acellus Start-menu app:", error)
    return None



def _powershell_windowsapps_acellus_info():
    """Find AcellusWinUI3.exe inside WindowsApps and return its registered app identity.

    This does not depend on the package name containing 'Acellus'. It inspects
    installed package manifests and matches the actual executable filename.
    """
    if sys.platform != "win32":
        return []

    command = r"""
$ErrorActionPreference = 'SilentlyContinue'
$root = Join-Path $env:ProgramFiles 'WindowsApps'
$results = @()
$packages = @(Get-AppxPackage)

foreach ($pkg in $packages) {
    $install = [string]$pkg.InstallLocation
    if (-not $install) { continue }
    if (-not $install.StartsWith($root, [System.StringComparison]::OrdinalIgnoreCase)) { continue }
    try {
        $manifest = Get-AppxPackageManifest -Package $pkg
        foreach ($app in @($manifest.Package.Applications.Application)) {
            $relativeExe = [string]$app.Executable
            $exePath = ''
            if ($relativeExe) {
                $exePath = Join-Path $install $relativeExe
            }
            $fallbackExe = Join-Path $install 'AcellusWinUI3.exe'
            $matchesAcellusExe = ($relativeExe -and ([System.IO.Path]::GetFileName($relativeExe) -ieq 'AcellusWinUI3.exe'))
            if ($matchesAcellusExe -or (Test-Path -LiteralPath $fallbackExe -PathType Leaf)) {
                if (-not (Test-Path -LiteralPath $exePath -PathType Leaf)) { $exePath = $fallbackExe }
                $results += [pscustomobject]@{
                    Name = [string]$pkg.Name
                    PackageFamilyName = [string]$pkg.PackageFamilyName
                    AppID = if ($app.Id -and $pkg.PackageFamilyName) { [string]$pkg.PackageFamilyName + '!' + [string]$app.Id } else { '' }
                    InstallLocation = $install
                    Executable = $exePath
                    ManifestExecutable = $relativeExe
                }
            }
        }
    } catch {}
}

# Fallback for a package folder whose registration metadata is unusual: inspect
# the immediate WindowsApps package folders for an AcellusWinUI3.exe and read its manifest.
if ($results.Count -eq 0 -and (Test-Path -LiteralPath $root)) {
    $folders = @(Get-ChildItem -LiteralPath $root -Directory -ErrorAction SilentlyContinue)
    foreach ($folder in $folders) {
        $candidateExe = Join-Path $folder.FullName 'AcellusWinUI3.exe'
        if (-not (Test-Path -LiteralPath $candidateExe -PathType Leaf)) {
            # Some packages put the executable under a subfolder. Restrict the
            # recursive search to folders whose package directory name already
            # resembles Acellus/GoldKey to avoid walking every WindowsApps app.
            if ($folder.Name -notmatch 'Acellus|GoldKey') { continue }
            $foundExe = Get-ChildItem -LiteralPath $folder.FullName -Filter 'AcellusWinUI3.exe' -File -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
            if (-not $foundExe) { continue }
            $candidateExe = $foundExe.FullName
        }
        $manifestPath = Join-Path $folder.FullName 'AppxManifest.xml'
        $appId = ''
        $packageName = $folder.Name
        try {
            [xml]$manifest = Get-Content -LiteralPath $manifestPath -Raw
            $packageName = [string]$manifest.Package.Identity.Name
            $app = @($manifest.Package.Applications.Application) | Select-Object -First 1
            if ($app.Id) { $appId = [string]$app.Id }
        } catch {}
        $pkg = $packages | Where-Object { $_.InstallLocation -eq $folder.FullName -or $_.Name -eq $packageName } | Select-Object -First 1
        $family = if ($pkg) { [string]$pkg.PackageFamilyName } else { '' }
        $results += [pscustomobject]@{
            Name = $packageName
            PackageFamilyName = $family
            AppID = if ($family -and $appId) { $family + '!' + $appId } else { '' }
            InstallLocation = $folder.FullName
            Executable = $candidateExe
            ManifestExecutable = 'AcellusWinUI3.exe'
        }
    }
}

if ($results.Count -gt 0) {
    ConvertTo-Json -InputObject @($results) -Compress -Depth 4
}
"""

    startupinfo = None
    creationflags = 0
    if hasattr(subprocess, "STARTUPINFO"):
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    _idk_debug_log("Searching registered WindowsApps manifests for an application whose executable is AcellusWinUI3.exe.")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-NonInteractive", "-Command", command],
            capture_output=True,
            text=True,
            timeout=40,
            startupinfo=startupinfo,
            creationflags=creationflags,
            check=False,
        )
        output = (result.stdout or "").strip()
        stderr = (result.stderr or "").strip()
        _idk_debug_log(f"WindowsApps PowerShell lookup exit code: {result.returncode}")
        if stderr:
            _idk_debug_log("WindowsApps PowerShell stderr: " + stderr[-3000:])
        if not output:
            _idk_debug_log("WindowsApps lookup returned no matching AcellusWinUI3.exe package. This may be a WindowsApps permission or package-registration issue.")
            return []
        parsed = json.loads(output)
        if isinstance(parsed, dict):
            parsed = [parsed]
        if not isinstance(parsed, list):
            _idk_debug_log("WindowsApps lookup returned an unexpected JSON shape.")
            return []
        clean = []
        for item in parsed:
            if isinstance(item, dict) and (item.get("AppID") or item.get("Executable")):
                clean.append(item)
                _idk_debug_log(
                    "Found WindowsApps Acellus candidate: "
                    + f"name={item.get('Name', '')}; app_id={item.get('AppID', '')}; "
                    + f"exe={item.get('Executable', '')}"
                )
        return clean
    except Exception as error:
        _idk_log_exception("Could not inspect the Acellus WindowsApps package", error)
        return []


def _find_acellus_exe_anywhere_in_windowsapps(max_seconds=18.0, max_directories=12000):
    """Bounded direct search for AcellusWinUI3.exe under %ProgramFiles%\\WindowsApps.

    Package folder names are not always branded with the app name, so this
    supplements package-manifest enumeration with a direct filename search.
    Permission-denied folders are skipped and the search stops on time/entry caps.
    """
    if sys.platform != "win32":
        return None
    root = os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "WindowsApps")
    if not os.path.isdir(root):
        _idk_debug_log("WindowsApps direct scan skipped; folder does not exist: " + root)
        return None

    deadline = time.monotonic() + max(1.0, float(max_seconds))
    visited = 0
    try:
        top_level = []
        with os.scandir(root) as entries:
            for entry in entries:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        top_level.append(entry.path)
                except OSError:
                    continue
    except OSError as error:
        _idk_debug_log("Cannot list WindowsApps for direct AcellusWinUI3.exe search: " + str(error))
        return None

    # Search likely publisher/package folders first, then all remaining folders.
    top_level.sort(key=lambda value: (0 if any(token in os.path.basename(value).casefold()
                                                   for token in ("acellus", "goldkey")) else 1,
                                      os.path.basename(value).casefold()))
    for package_dir in top_level:
        if time.monotonic() >= deadline or visited >= max_directories:
            break
        stack = [(package_dir, 0)]
        while stack and time.monotonic() < deadline and visited < max_directories:
            current, depth = stack.pop()
            visited += 1
            try:
                with os.scandir(current) as entries:
                    subdirs = []
                    for entry in entries:
                        try:
                            if entry.is_file(follow_symlinks=False) and entry.name.casefold() == "AcellusWinUI3.exe":
                                found = entry.path
                                _idk_debug_log(
                                    f"Direct WindowsApps scan found AcellusWinUI3.exe: {found} "
                                    f"(visited {visited} directories)."
                                )
                                return found
                            if depth < 5 and entry.is_dir(follow_symlinks=False):
                                if entry.name.casefold() not in {"assets", "images", "resources", "localcache", "tempstate"}:
                                    subdirs.append(entry.path)
                        except OSError:
                            continue
                # Depth-first, package-local traversal; reverse for stable order.
                stack.extend((child, depth + 1) for child in reversed(subdirs))
            except OSError:
                continue

    _idk_debug_log(
        "Direct WindowsApps AcellusWinUI3.exe scan found no match "
        f"(visited {visited} directories; time limit {max_seconds:.1f}s)."
    )
    return None


def _find_acellus_start_menu_shortcut():
    """Find a classic Acellus Start-menu shortcut as a fallback."""
    roots = []
    appdata = os.environ.get("APPDATA")
    programdata = os.environ.get("PROGRAMDATA")
    if appdata:
        roots.append(os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs"))
    if programdata:
        roots.append(os.path.join(programdata, "Microsoft", "Windows", "Start Menu", "Programs"))
    for root_path in roots:
        if not os.path.isdir(root_path):
            continue
        for current_root, _dirs, files in os.walk(root_path):
            for filename in files:
                if filename.lower().endswith(".lnk") and "acellus" in filename.casefold():
                    return os.path.join(current_root, filename)
    return None


def _open_windows_app_id(app_id):
    """Activate a packaged Windows app through its registered AppsFolder AUMID."""
    if sys.platform != "win32":
        raise OSError("The Acellus Windows app launcher is only available on Windows.")
    app_id = str(app_id or "").strip()
    if not app_id:
        raise ValueError("The Acellus Windows app registration did not provide an AppID.")
    target = "shell:AppsFolder\\" + app_id
    shell32 = ctypes.windll.shell32
    shell_execute = shell32.ShellExecuteW
    # Set the Windows API signature explicitly: HINSTANCE is pointer-sized on
    # 64-bit Windows. ctypes' default c_int can truncate its return value.
    shell_execute.argtypes = [
        ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p,
        ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_int,
    ]
    shell_execute.restype = ctypes.c_void_p

    # First ask the Windows shell to open the AppsFolder target directly.
    result = shell_execute(None, "open", target, None, None, 1)
    result_value = ctypes.cast(result, ctypes.c_void_p).value if result else 0
    _idk_debug_log(f"ShellExecute AppsFolder result for {app_id}: {result_value}")
    if result_value and result_value > 32:
        return True

    # Fallback: start Explorer with the AppsFolder URI as its argument.
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = subprocess.SW_SHOWNORMAL
    process = subprocess.Popen(
        ["explorer.exe", target],
        startupinfo=startupinfo,
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        close_fds=True,
    )
    _idk_debug_log(f"Explorer fallback launched for app ID {app_id}; explorer PID {process.pid}.")
    return True

def _acellus_registry_executable_candidates():
    """Collect Acellus executable paths registered by conventional Windows installers."""
    if sys.platform != "win32":
        return []
    candidates = []
    try:
        import winreg
        uninstall_roots = [
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        ]
        for hive, subkey in uninstall_roots:
            try:
                with winreg.OpenKey(hive, subkey) as parent:
                    count = winreg.QueryInfoKey(parent)[0]
                    for index in range(count):
                        try:
                            child_name = winreg.EnumKey(parent, index)
                            with winreg.OpenKey(parent, child_name) as child:
                                values = {}
                                for value_name in ("DisplayName", "InstallLocation", "DisplayIcon"):
                                    try:
                                        values[value_name] = winreg.QueryValueEx(child, value_name)[0]
                                    except OSError:
                                        pass
                                display_name = str(values.get("DisplayName", ""))
                                if "acellus" not in display_name.casefold():
                                    continue
                                install_dir = str(values.get("InstallLocation", "") or "").strip().strip('"')
                                if install_dir and os.path.isdir(install_dir):
                                    candidates.extend(_find_acellus_executables_in_folder(install_dir, max_seconds=1.0, max_dirs=250))
                                display_icon = str(values.get("DisplayIcon", "") or "").strip()
                                if display_icon:
                                    icon_path = display_icon
                                    if icon_path.startswith('"'):
                                        end_quote = icon_path.find('"', 1)
                                        if end_quote > 1:
                                            icon_path = icon_path[1:end_quote]
                                    else:
                                        icon_path = icon_path.split(",", 1)[0].strip()
                                    if os.path.isfile(icon_path) and icon_path.lower().endswith(".exe"):
                                        candidates.append(icon_path)
                        except OSError:
                            continue
            except OSError:
                continue

        app_paths = [
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\App Paths\AcellusWinUI3.exe"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\App Paths\AcellusWinUI3.exe"),
        ]
        for hive, key_path in app_paths:
            try:
                with winreg.OpenKey(hive, key_path) as key:
                    executable = str(winreg.QueryValue(key, None) or "").strip().strip('"')
                    if os.path.isfile(executable):
                        candidates.append(executable)
            except OSError:
                pass
    except Exception:
        pass
    return candidates


def _find_acellus_executables_in_folder(folder, max_seconds=2.0, max_dirs=500):
    """Search a selected or likely install folder for an Acellus executable."""
    if not folder or not os.path.isdir(folder):
        return []
    import time as _time
    deadline = _time.monotonic() + max(0.1, float(max_seconds))
    visited = 0
    found = []
    skip_names = {"windowsapps", "packages", "node_modules", ".git", "cache", "caches", "temp"}
    for current_root, dirs, files in os.walk(folder):
        visited += 1
        if visited > max_dirs or _time.monotonic() > deadline:
            break
        depth = os.path.relpath(current_root, folder).count(os.sep)
        dirs[:] = [d for d in dirs if d.casefold() not in skip_names and depth < 5]
        for filename in files:
            lower = filename.casefold()
            if not lower.endswith(".exe") or "acellus" not in lower:
                continue
            if any(bad in lower for bad in ("uninstall", "unins", "setup", "update", "crash", "report")):
                continue
            full_path = os.path.join(current_root, filename)
            if os.path.isfile(full_path):
                found.append(full_path)
        if found:
            break
    return found


def _find_acellus_local_executable(extra_folder=None):
    """Try registry entries and common local Windows install folders."""
    candidates = _acellus_registry_executable_candidates()
    if candidates:
        return candidates[0]

    roots = []
    if extra_folder and os.path.isdir(extra_folder):
        roots.append(extra_folder)
    for env_name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA"):
        base = os.environ.get(env_name)
        if not base or not os.path.isdir(base):
            continue
        if env_name == "LOCALAPPDATA":
            roots.extend([
                os.path.join(base, "Programs"),
                os.path.join(base, "Acellus"),
                os.path.join(base, "Apps"),
            ])
        else:
            roots.append(base)
    for root_path in roots:
        for executable in _find_acellus_executables_in_folder(root_path, max_seconds=1.2, max_dirs=400):
            return executable
    return None


def _launch_saved_acellus_path(path_value):
    """Launch an explicitly selected Acellus EXE, shortcut, URL, or install folder."""
    if sys.platform != "win32":
        raise OSError("Local Acellus launching is supported on Windows only.")
    path_value = os.path.expandvars(os.path.expanduser(str(path_value or "").strip().strip('"')))
    if not path_value:
        raise FileNotFoundError("No local Acellus path has been selected.")
    if os.path.isdir(path_value):
        executable = _find_acellus_local_executable(path_value)
        if not executable:
            raise FileNotFoundError("No Acellus .exe was found inside the selected folder.")
        path_value = executable
    if not os.path.isfile(path_value):
        raise FileNotFoundError("The selected Acellus file does not exist: " + path_value)

    extension = os.path.splitext(path_value)[1].casefold()
    if extension in (".lnk", ".url", ".appref-ms"):
        os.startfile(path_value)
    elif extension == ".exe":
        no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        detached = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            [path_value],
            cwd=os.path.dirname(path_value) or None,
            creationflags=detached,
            close_fds=True,
        )
    else:
        raise ValueError("Choose an Acellus .exe, .lnk, .url, or .appref-ms file.")


def save_acellus_app_path(path_value):
    """Save a local app path in the theme settings; it is not a secret."""
    global SAVED_ACELLUS_APP_PATH
    SAVED_ACELLUS_APP_PATH = str(path_value or "").strip()
    try:
        try:
            with open(THEME_FILE, "r", encoding="utf-8") as theme_file:
                data = json.load(theme_file)
        except Exception:
            data = {}
        data["acellus_app_path"] = SAVED_ACELLUS_APP_PATH
        temporary = THEME_FILE + ".tmp"
        with open(temporary, "w", encoding="utf-8") as theme_file:
            json.dump(data, theme_file, indent=2)
        os.replace(temporary, THEME_FILE)
    except Exception as error:
        print("Could not save Acellus app location:", error)


def browse_for_acellus_app():
    """Let the user point directly to the Acellus local file or shortcut."""
    from tkinter import filedialog
    selected = filedialog.askopenfilename(
        title="Select the Acellus app or shortcut",
        filetypes=[
            ("Acellus app or shortcut", "*.exe *.lnk *.url *.appref-ms"),
            ("Program files", "*.exe"),
            ("Windows shortcuts", "*.lnk"),
            ("All files", "*.*"),
        ],
        parent=root,
    )
    if selected:
        acellus_app_path_var.set(selected)
        save_acellus_app_path(selected)
        status_var.set("Saved Acellus location: " + os.path.basename(selected))


def _launch_acellus_app_worker():
    """Send exactly one launch request to the installed Acellus app.

    The previous fallback chain could invoke the same packaged app through its
    AUMID, then its EXE, then StartApps/AUMID again. Windows can accept the first
    request before the process becomes visible, so those fallbacks could open
    duplicate Acellus windows. This worker deliberately chooses one method and
    never sends a second launch request in the same attempt.
    """
    global acellus_app_store_fallback_attempted

    if not acellus_app_launch_request_lock.acquire(blocking=False):
        _idk_debug_log("Duplicate Acellus launch worker blocked: another launch request is already in progress.")
        return

    success = False
    detail = None
    errors = []
    try:
        _idk_debug_log("Acellus single-instance launch worker started.")

        # Recheck after acquiring the lock. The startup watchdog or a manual
        # button could have observed the app just before this worker began.
        if _acellus_app_window_is_open() or _acellus_process_is_running():
            success = True
            detail = "Acellus was already running; no additional launch request was sent."
            _idk_debug_log(detail)
        else:
            selected_path = str(SAVED_ACELLUS_APP_PATH or "").strip()
            if selected_path and os.path.exists(os.path.expandvars(os.path.expanduser(selected_path.strip('"')))):
                # A user-selected location is treated as the one authoritative
                # launch target. Do not fall through to another launcher if the
                # process takes time to appear.
                _idk_debug_log("Using the saved Acellus launch target once: " + selected_path)
                try:
                    _launch_saved_acellus_path(selected_path)
                    accepted = True
                except Exception as error:
                    accepted = False
                    errors.append("Saved Acellus path: " + str(error))
                    _idk_log_exception("Saved Acellus launch target failed", error)

                if accepted:
                    _idk_debug_log("Saved Acellus target accepted one launch request; waiting without fallback launches.")
                    success = _wait_for_acellus_start(25.0)
                    detail = (
                        "Acellus opened from the saved location."
                        if success else
                        "Windows accepted one launch request from the saved location, but AcellusWinUI3.exe was not detected within 25 seconds. No second launch was sent to avoid duplicates."
                    )
            else:
                # The user's installed package and manifest were confirmed as:
                # GoldKeyCorporation.Acellus / AcellusWinUI3.exe / Id=App.
                app_id = ACELLUS_KNOWN_AUMIDS[0] if ACELLUS_KNOWN_AUMIDS else (
                    ACELLUS_PACKAGE_FAMILY + "!App"
                )
                _idk_debug_log(
                    "Using the confirmed Acellus Windows App ID exactly once: " + app_id
                )
                try:
                    accepted = bool(_open_windows_app_id(app_id))
                except Exception as error:
                    accepted = False
                    errors.append("Acellus AppID launch: " + str(error))
                    _idk_log_exception("Acellus AppID launch failed", error)

                if accepted:
                    _idk_debug_log(
                        "Windows accepted the single Acellus AppID request. "
                        "Waiting up to 25 seconds; no EXE/StartApps/shortcut fallback will be launched."
                    )
                    success = _wait_for_acellus_start(25.0)
                    detail = (
                        "Acellus opened successfully through its registered Windows app entry point."
                        if success else
                        "Windows accepted one Acellus launch request, but AcellusWinUI3.exe or its native window was not detected within 25 seconds. No second launch was sent to prevent duplicate windows."
                    )
                else:
                    detail = "Windows did not accept the Acellus AppID launch request. No fallback launch was sent, to prevent opening multiple windows."
                    errors.append(detail)

        if not success and errors:
            _idk_debug_log("Acellus single launch diagnostics: " + " | ".join(errors))
        _idk_debug_log(
            "Acellus single launch result: " + ("detected" if success else "not confirmed")
            + ". " + str(detail or "")
        )
    except Exception as error:
        detail = "Acellus launch failed: " + str(error)
        _idk_log_exception("Acellus single launch worker failed", error)
    finally:
        acellus_app_launch_request_lock.release()
        if not closing:
            try:
                root.after(0, _finish_acellus_app_launch, success, detail)
            except Exception:
                pass

def _finish_acellus_app_launch(success, detail=None):
    global acellus_app_launch_in_progress, acellus_app_last_notice
    acellus_app_launch_in_progress = False
    if closing:
        return
    if success:
        _idk_debug_log("Acellus launch callback received success: " + str(detail or ""))
        acellus_app_last_notice = None
        if str(detail or "").startswith("STORE_PAGE:"):
            status_var.set(str(detail).replace("STORE_PAGE:", "", 1).strip())
        else:
            status_var.set("Acellus launch requested. Waiting for its window to appear...")
    elif detail and detail != acellus_app_last_notice:
        _idk_debug_log("Acellus launch callback reported failure: " + str(detail))
        acellus_app_last_notice = detail
        status_var.set("Could not automatically open Acellus: " + detail)


def _acellus_app_watch_tick():
    """Launch Acellus once at startup, then only monitor whether it is present."""
    global acellus_app_is_running, acellus_app_launch_in_progress
    global acellus_app_last_launch_attempt, acellus_app_last_notice
    global acellus_app_startup_launch_attempted

    if closing:
        return

    # A native Acellus window is strongest evidence. Also recognize the actual
    # AcellusWinUI3.exe process in case the packaged app is starting before its window
    # is visible. Browser tabs are excluded by _acellus_app_window_is_open().
    visible_window = _acellus_app_window_is_open()
    process_running = _acellus_process_is_running()
    acellus_app_is_running = bool(visible_window or process_running)

    if acellus_app_is_running:
        _idk_debug_log(
            "Acellus startup check: already running; no launch needed. "
            f"visible_window={visible_window}; AcellusWinUI3.exe_process={process_running}"
        )
        acellus_app_last_notice = None
        acellus_app_startup_launch_attempted = True
    elif not acellus_app_startup_launch_attempted:
        # This is the only automatic startup launch attempt for this IDK THING
        # session. Future watchdog ticks update presence but never relaunch it.
        acellus_app_startup_launch_attempted = True
        if not acellus_app_launch_in_progress:
            acellus_app_launch_in_progress = True
            acellus_app_last_launch_attempt = time.monotonic()
            status_var.set("Opening Acellus once (no duplicate launch requests)...")
            _idk_debug_log("Acellus is not running; starting the one-time startup launch attempt.")
            threading.Thread(
                target=_launch_acellus_app_worker,
                name="IDK-THING-Acellus-Startup-Launcher",
                daemon=True,
            ).start()
    else:
        _idk_debug_log(
            "Acellus startup launch was already attempted; app is not currently detected. "
            "No automatic relaunch will be made. Use TRY OPEN ACELLUS NOW for a manual attempt."
        )
        acellus_app_last_notice = acellus_app_last_notice or "Acellus was not detected after the one startup launch attempt."

    # Keep the presence flag current for the login watcher and scan safety checks.
    # This timer does not perform another automatic launch.
    if not closing:
        root.after(ACELLUS_APP_WATCH_INTERVAL_MS, _acellus_app_watch_tick)



def _paired_app_watch_tick():
    """Exit IDK THING if Acellus is closed after both apps have been paired."""
    global paired_acellus_seen, paired_acellus_missing_checks

    if closing:
        return

    try:
        acellus_present = bool(_acellus_process_is_running() or _acellus_app_window_is_open())
    except Exception as error:
        _idk_debug_log("Paired-app check failed; leaving IDK THING open for safety: " + str(error))
        acellus_present = None

    if acellus_present is True:
        if not paired_acellus_seen:
            _idk_debug_log("Paired-app mode: native Acellus app detected; close monitoring is now active.")
        paired_acellus_seen = True
        paired_acellus_missing_checks = 0
    elif acellus_present is False and paired_acellus_seen:
        paired_acellus_missing_checks += 1
        _idk_debug_log(
            "Paired-app mode: Acellus is absent; confirmation check "
            f"{paired_acellus_missing_checks}/2."
        )
        if paired_acellus_missing_checks >= 2:
            _idk_debug_log("Acellus was closed. Closing IDK THING to keep both apps paired.")
            close_app()
            return

    if not closing:
        root.after(PAIRED_APP_WATCH_INTERVAL_MS, _paired_app_watch_tick)


def try_open_acellus_now():
    """Run one user-requested Acellus launch attempt, unless it is already running."""
    global acellus_app_launch_in_progress, acellus_app_last_launch_attempt
    if _acellus_app_window_is_open() or _acellus_process_is_running():
        status_var.set("Acellus Windows app is already running.")
        _idk_debug_log("Manual launch test skipped: native Acellus window/process is already running.")
        return
    _idk_debug_log("Manual launch test: no native Acellus window found; browser tabs are ignored, so launch will proceed.")
    if acellus_app_launch_in_progress:
        status_var.set("An Acellus launch attempt is already running. Check the Debug CMD window.")
        return
    acellus_app_launch_in_progress = True
    acellus_app_last_launch_attempt = time.monotonic()
    _idk_debug_log("Manual Acellus launch test requested from Settings.")
    status_var.set("Sending one Acellus launch request. Check Debug CMD for details.")
    threading.Thread(
        target=_launch_acellus_app_worker,
        name="IDK-THING-Acellus-Manual-Launch-Test",
        daemon=True,
    ).start()


# ==========================================
# CONTINUOUS ACELLUS LOGIN-PAGE WATCHER
# ==========================================

def _acellus_login_watch_tick():
    """Look for the Student Sign-In page independently of the Auto Scan switch."""
    global acellus_login_watch_in_progress, acellus_login_watch_last_notice, busy
    global acellus_app_is_running

    if closing:
        return

    try:
        login_enabled = bool(acellus_auto_login_var.get())
    except Exception:
        login_enabled = False

    if not login_enabled:
        acellus_login_watch_last_notice = None
    else:
        # Refresh native-app presence here rather than relying only on the
        # separate 10-second watchdog flag, which could be stale after launch.
        try:
            native_process = _acellus_process_is_running()
            native_window = _acellus_app_window_is_open()
            acellus_app_is_running = bool(native_process or native_window)
        except Exception as error:
            native_process = native_window = False
            _idk_debug_log("Auto-login native Acellus presence check failed: " + str(error))
            acellus_app_is_running = False

        if not acellus_app_is_running:
            notice = "Acellus Auto Login is ON and waiting for the native Acellus app to open. Browser tabs do not count."
            if notice != acellus_login_watch_last_notice:
                _idk_debug_log(
                    "Auto-login watcher waiting for native Acellus app; "
                    f"process={native_process}; window={native_window}; "
                    f"launch_in_progress={acellus_app_launch_in_progress}."
                )
                status_var.set(notice)
                acellus_login_watch_last_notice = notice
        elif acellus_app_launch_in_progress:
            notice = "Acellus is still starting. Auto Login will check the sign-in page when it finishes opening."
            if notice != acellus_login_watch_last_notice:
                status_var.set(notice)
                acellus_login_watch_last_notice = notice
        elif busy or acellus_login_in_progress or acellus_login_watch_in_progress:
            # Another scan/login check is in progress; retry on the next tick.
            pass
        elif video_scan_lock or automation_stopped or bool(globals().get("essay_typing_active", False)):
            notice = "Acellus Auto Login is temporarily paused while another automation task is active."
            if notice != acellus_login_watch_last_notice:
                status_var.set(notice)
                acellus_login_watch_last_notice = notice
        else:
            # Credentials are read from the Settings fields first, then from
            # Windows Credential Manager. The watcher never writes them to disk.
            try:
                saved_id = acellus_id_entry.get().strip()
                saved_password = acellus_password_entry.get()
            except Exception:
                saved_id = saved_password = ""
            if not saved_id or not saved_password:
                try:
                    saved_id = keyring.get_password(ACELLUS_LOGIN_SERVICE, ACELLUS_ID_ACCOUNT) or ""
                    saved_password = keyring.get_password(ACELLUS_LOGIN_SERVICE, ACELLUS_PASSWORD_ACCOUNT) or ""
                except Exception as error:
                    _idk_debug_log("Auto-login could not read Windows Credential Manager: " + str(error))
                    saved_id = saved_password = ""

            notice = None
            if not saved_id or not saved_password:
                notice = "Acellus Auto Login is enabled. Save your Acellus ID and password in Settings using SAVE LOGIN."
                if notice != acellus_login_watch_last_notice:
                    _idk_debug_log(
                        "Auto-login watcher has no complete saved credential pair; "
                        f"student_id_present={bool(saved_id)}; password_present={bool(saved_password)}."
                    )
            elif client is None:
                if api_entry.get().strip():
                    _idk_debug_log("Auto-login watcher is connecting Gemini for login-page detection.")
                    connect_gemini(show_dialog=False)
                if client is None:
                    notice = "Acellus Auto Login needs a working Gemini API key to recognize the Student Sign-In page."
                    if notice != acellus_login_watch_last_notice:
                        _idk_debug_log("Auto-login watcher cannot analyze the login screen because Gemini is not connected.")
            if notice and notice != acellus_login_watch_last_notice:
                status_var.set(notice)
                acellus_login_watch_last_notice = notice

            if saved_id and saved_password and client is not None:
                acellus_login_watch_last_notice = None
                acellus_login_watch_in_progress = True
                busy = True  # Prevent the normal scan timer from taking a second screenshot simultaneously.
                try:
                    scan_button.config(state="disabled")
                    root.update_idletasks()
                    root.withdraw()  # Keep the helper window out of the desktop capture.
                    _idk_debug_log("Auto-login watcher: capturing screen for Student Sign-In page detection.")
                    threading.Thread(
                        target=_acellus_login_watch_capture_worker,
                        name="IDK-THING-Acellus-Login-Watch-Capture",
                        daemon=True
                    ).start()
                except Exception as error:
                    acellus_login_watch_in_progress = False
                    busy = False
                    try:
                        root.deiconify()
                        root.attributes("-topmost", True)
                        scan_button.config(state="normal")
                    except Exception:
                        pass
                    _idk_log_exception("Acellus login-page watcher could not start", error)
                    status_var.set("Acellus login-page watcher could not start: " + str(error))

    if not closing:
        root.after(ACELLUS_LOGIN_WATCH_INTERVAL_MS, _acellus_login_watch_tick)

def _acellus_login_watch_capture_worker():
    """Capture the desktop for a login-only check, without sending it to question analysis."""
    image_bytes = None
    error_message = None
    try:
        time.sleep(0.45)  # Let Windows activate/reveal the Acellus window under the helper.
        screenshot = pyautogui.screenshot()
        buffer = io.BytesIO()
        screenshot.save(buffer, format="JPEG", quality=78, optimize=True)
        image_bytes = buffer.getvalue()
    except Exception as error:
        error_message = str(error)

    if not closing:
        try:
            root.after(0, _finish_acellus_login_watch_capture, image_bytes, error_message)
        except Exception:
            pass


def _finish_acellus_login_watch_capture(image_bytes, error_message=None):
    """Restore the helper after capture and run the login-only Gemini check."""
    global busy, acellus_login_watch_in_progress
    if closing:
        acellus_login_watch_in_progress = False
        busy = False
        return

    try:
        root.deiconify()
        root.attributes("-topmost", True)
        scan_button.config(state="normal")
    except Exception:
        pass

    if error_message or not image_bytes:
        acellus_login_watch_in_progress = False
        busy = False
        if error_message:
            status_var.set("Acellus login-page check failed: " + error_message)
        return

    threading.Thread(
        target=_acellus_login_watch_analysis_worker,
        args=(image_bytes,),
        name="IDK-THING-Acellus-Login-Watch-Analysis",
        daemon=True
    ).start()


def _acellus_login_watch_analysis_worker(image_bytes):
    """Ask Gemini only whether the Acellus Student Sign-In page is visible."""
    prompt = """You are detecting one specific web page from a screenshot. Return ONLY valid JSON with these keys:
login_page, login_confidence, acellus_id_x, acellus_id_y, acellus_password_x, acellus_password_y, login_button_x, login_button_y, login_button_label.

Set login_page=true ONLY when the page clearly shows all three: an 'Acellus ID' input, a 'Password' input, and a blue 'Sign In' button in the Student Sign-In card. Do not confuse this with Parent/Teacher Sign In, Student Easy Sign In, a browser page, or a video control.
If login_page=true, give the CENTER of each input and the blue Sign In button. Coordinates must be normalized 0..1000 from the full screenshot (0,0 top-left; 1000,1000 bottom-right). Set login_button_label to the exact label, normally 'Sign In'. Use login_confidence >= 0.97 only if all three centers are unmistakable.
If the page is not clearly the Acellus Student Sign-In screen, return login_page=false, login_confidence=0, null for all coordinates, and an empty login_button_label. Never guess coordinates.
"""
    data = None
    error_message = None
    try:
        if client is None:
            raise RuntimeError("Gemini is not connected.")
        response = client.models.generate_content(
            model=MODEL,
            contents=[
                types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
                prompt
            ],
            config=types.GenerateContentConfig(response_mime_type="application/json")
        )
        raw = (response.text or "{}").strip()
        raw = raw.replace("```json", "").replace("```", "").strip()
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            data = parsed
        else:
            raise ValueError("The login detector returned an invalid JSON object.")
    except Exception as error:
        error_message = str(error)

    if not closing:
        try:
            root.after(0, _finish_acellus_login_watch_analysis, data, error_message)
        except Exception:
            pass


def _finish_acellus_login_watch_analysis(data, error_message=None):
    """Pass a detected login page to the existing guarded credential filler."""
    global busy, acellus_login_watch_in_progress, acellus_login_page_handled
    acellus_login_watch_in_progress = False
    if closing:
        busy = False
        return

    busy = False
    try:
        scan_button.config(state="normal")
    except Exception:
        pass

    if error_message:
        # A failed request is not proof that the page disappeared; retain the last
        # known indicator state and let the next check retry.
        _idk_debug_log("Auto-login page analysis failed: " + str(error_message))
        if acellus_auto_login_var.get():
            status_var.set("Acellus Auto Login could not analyze the screen and will retry: " + error_message)
        return

    page_detected = isinstance(data, dict) and bool(data.get("login_page", False))
    button_for_log = str(data.get("login_button_label", ""))[:30] if isinstance(data, dict) else ""
    confidence_for_log = data.get("login_confidence", "n/a") if isinstance(data, dict) else "n/a"
    _idk_debug_log(
        "Auto-login page analysis completed: "
        f"login_page={page_detected}; confidence={confidence_for_log}; button={button_for_log!r}."
    )
    _update_acellus_login_page_indicator(page_detected)
    if not page_detected:
        # A confirmed transition away from the sign-in screen means the app
        # accepted the sign-in. Only then lock the Home/Settings toggle.
        _acellus_login_page_disappeared()
    elif acellus_login_waiting_for_page_change:
        elapsed = time.monotonic() - acellus_login_submitted_at
        if elapsed >= 18.0:
            status_var.set("The Acellus sign-in page is still visible after submitting. Check the ID/password or any on-screen error; Auto Login remains available.")
            _idk_debug_log("Acellus login page remained visible 18 seconds after submit. Auto Login was not locked OFF.")
        return
    if not acellus_auto_login_var.get():
        return
    if page_detected and _handle_acellus_login_result(data):
        return
    # A valid false result turns the Home-tab indicator off. The watcher
    # remains armed so it can detect a future Student Sign-In page.


def connect_gemini(show_dialog=True):

    global client

    key = api_entry.get().strip()

    if not key:

        if show_dialog:

            messagebox.showwarning(
                "API Key",
                "Enter your Gemini API key first."
            )

        return False

    try:

        retry_options = types.HttpRetryOptions(
            attempts=5,
            initial_delay=5.0,
            max_delay=30.0
        )

        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(
                retry_options=retry_options
            )
        )

        status_var.set(
            "Gemini connected!"
        )

        return True

    except Exception as error:

        if show_dialog:

            messagebox.showerror(
                "Connection Error",
                str(error)
            )

        else:

            set_status(
                "Gemini connection failed: " + str(error)
            )

        return False


def set_status(message):

    if not closing:

        root.after(
            0,
            lambda: status_var.set(message)
        )


# ==========================================
# BUSY HANDLING
# ==========================================

def set_busy(value):

    global busy

    busy = value

    if closing:
        return

    scan_button.config(
        state="disabled" if value else "normal"
    )

    if value:

        apply_button.config(
            state="disabled"
        )

        type_essay_button.config(
            state="disabled"
        )


def show_error(error):

    global video_motion_detection_streak, no_question_detection_streak
    video_motion_detection_streak = 0
    no_question_detection_streak = 0
    set_busy(False)

    status_var.set(
        "IDK THING scan failed."
    )

    messagebox.showerror(
        "IDK THING",
        str(error)
    )


# ==========================================
# SCREEN CAPTURE
# ==========================================

def scan_question():

    if busy or closing or video_scan_lock:
        return

    if client is None:
        if not connect_gemini():
            return

    set_busy(True)
    status_var.set("Capturing your Acellus screen...")

    # Hide the window on the Tk thread, but perform the slow screen capture
    # away from the GUI thread so the interface remains responsive.
    root.update_idletasks()
    root.withdraw()
    threading.Thread(
        target=_capture_screen_worker,
        name="IDK-THING-Screen-Capture",
        daemon=True
    ).start()


def _crop_acellus_video_region(frame):
    """Make a small grayscale sample of the main lesson area.

    The video player can move or resize with browser zoom/window size, so this
    intentionally samples most of the page instead of relying on fixed pixels.
    Browser chrome and the outermost screen edges are excluded.
    """
    width, height = frame.size
    left_fraction, top_fraction, right_fraction, bottom_fraction = VIDEO_REGION
    left = max(0, min(width - 1, int(width * left_fraction)))
    top = max(0, min(height - 1, int(height * top_fraction)))
    right = max(left + 1, min(width, int(width * right_fraction)))
    bottom = max(top + 1, min(height, int(height * bottom_fraction)))
    region = frame.crop((left, top, right, bottom))
    region = region.resize((300, 180), Image.Resampling.BILINEAR)
    return region.convert("L")


def _has_neighboring_motion_tiles(first_frame, second_frame):
    """Detect motion spread over a player-sized area, not a moving cursor."""
    difference = ImageChops.difference(first_frame, second_frame)
    columns, rows = 10, 6
    tile_width = difference.width // columns
    tile_height = difference.height // rows
    active = set()

    for row in range(rows):
        for column in range(columns):
            x1 = column * tile_width
            y1 = row * tile_height
            x2 = difference.width if column == columns - 1 else (column + 1) * tile_width
            y2 = difference.height if row == rows - 1 else (row + 1) * tile_height
            tile = difference.crop((x1, y1, x2, y2))
            histogram = tile.histogram()
            changed_pixels = sum(histogram[11:])
            total_pixels = max(1, tile.width * tile.height)
            # About 1% of a tile must change noticeably between samples.
            if changed_pixels / total_pixels >= 0.010:
                active.add((column, row))

    # A video frame occupies several neighboring tiles. A cursor blink or
    # isolated animated icon normally changes only one tile.
    return any(
        (column + 1, row) in active or (column, row + 1) in active
        for column, row in active
    )


def _video_playback_detected():
    """Detect sustained video-like motion in the lesson area.

    Samples stay local on the PC and are never saved or sent to Gemini. Motion
    must appear across neighboring screen tiles in at least two intervals,
    which is more tolerant of different Acellus player sizes and placements.
    """
    if not video_auto_control_enabled:
        return False
    samples = []
    for index in range(4):
        frame = pyautogui.screenshot()
        samples.append(_crop_acellus_video_region(frame))
        if index < 3:
            time.sleep(0.35)

    moving_intervals = sum(
        _has_neighboring_motion_tiles(samples[index], samples[index + 1])
        for index in range(len(samples) - 1)
    )
    return moving_intervals >= 2


def _capture_screen_worker():
    image_bytes = None
    error = None
    video_detected = False
    try:
        time.sleep(0.25)
        if video_auto_control_enabled:
            video_detected = _video_playback_detected()
        if not video_detected:
            screenshot = pyautogui.screenshot()
            buffer = io.BytesIO()
            screenshot.save(buffer, format="JPEG", quality=82, optimize=True)
            image_bytes = buffer.getvalue()
    except Exception as capture_error:
        error = capture_error

    if not closing:
        root.after(0, _finish_screen_capture, image_bytes, error, video_detected)


def _force_auto_scan_off_for_video(lock_reason="video"):
    """Lock Auto Scan off, visibly clear its checkbox, and monitor for video end."""
    if not video_auto_control_enabled:
        return
    global video_scan_lock, video_lock_reason
    global video_resume_should_enable_auto_scan
    global video_motion_seen_while_locked, video_last_motion_at

    # Remember whether Auto Scan was enabled before we turn it off. We should
    # never turn it on automatically if the user had already disabled it.
    if not video_scan_lock:
        try:
            video_resume_should_enable_auto_scan = bool(auto_scan_var.get()) and not automation_stopped
        except Exception:
            video_resume_should_enable_auto_scan = False
        video_lock_reason = lock_reason
        if lock_reason == "video":
            # The detector has already observed sustained movement.
            video_motion_seen_while_locked = True
            video_last_motion_at = time.monotonic()
        else:
            # A no-question result can be a video, but wait until the monitor
            # actually observes motion before counting down to automatic resume.
            video_motion_seen_while_locked = False
            video_last_motion_at = None

    video_scan_lock = True

    def apply_off_state():
        global video_scan_lock
        if closing:
            return
        video_scan_lock = True
        try:
            auto_scan_var.set(False)
            variable_name = auto_scan_checkbox.cget("variable")
            if variable_name:
                root.tk.globalsetvar(variable_name, 0)
            auto_scan_checkbox.deselect()
            auto_scan_var.set(False)
            auto_scan_checkbox.update_idletasks()
            root.update_idletasks()
        except (tk.TclError, NameError, AttributeError):
            video_scan_lock = True
            return

        try:
            if bool(auto_scan_var.get()):
                auto_scan_var.set(False)
                auto_scan_checkbox.deselect()
        except Exception:
            pass
        video_scan_lock = True

    apply_off_state()
    root.after_idle(apply_off_state)
    root.after(150, apply_off_state)
    root.after(350, _start_video_resume_monitor)


def _start_video_resume_monitor():
    """Start a background motion monitor while Auto Scan is locked off."""
    global video_resume_monitor_active
    if closing or not video_auto_control_enabled or not video_scan_lock or video_resume_monitor_active:
        return
    video_resume_monitor_active = True
    root.after(500, _video_resume_monitor_tick)


def _video_resume_monitor_tick():
    """Sample the lesson while keeping the helper minimized (no repeated flashing)."""
    global video_resume_monitor_inflight, video_resume_monitor_active
    global video_monitor_window_minimized
    if closing or not video_auto_control_enabled or not video_scan_lock:
        video_resume_monitor_active = False
        video_resume_monitor_inflight = False
        return
    if video_resume_monitor_inflight:
        root.after(500, _video_resume_monitor_tick)
        return

    video_resume_monitor_inflight = True
    try:
        # Minimize only once when playback is detected. The old code withdrew
        # and deiconified the app on every 2.5-second sample, making it flash
        # repeatedly over the lesson video.
        if not video_monitor_window_minimized:
            root.attributes("-topmost", False)
            root.iconify()  # Remains available on the Windows taskbar.
            video_monitor_window_minimized = True
        root.update_idletasks()
        threading.Thread(
            target=_video_resume_monitor_worker,
            name="IDK-THING-Video-Resume-Monitor",
            daemon=True
        ).start()
    except Exception:
        video_resume_monitor_inflight = False
        root.after(VIDEO_RESUME_MONITOR_INTERVAL_MS, _video_resume_monitor_tick)


def _video_resume_monitor_worker():
    moving = False
    error = None
    try:
        time.sleep(0.20)
        moving = _video_playback_detected()
    except Exception as monitor_error:
        error = monitor_error
    if not closing:
        try:
            root.after(0, _finish_video_resume_monitor, moving, error)
        except Exception:
            pass


def _finish_video_resume_monitor(moving, error=None):
    """Update motion timing and re-enable Auto Scan after a sustained quiet period."""
    global video_resume_monitor_inflight, video_motion_seen_while_locked
    global video_last_motion_at

    video_resume_monitor_inflight = False
    if closing:
        return

    # Do not restore the main window after each sample. It stays minimized
    # until playback has been quiet long enough and Auto Scan is resumed.
    if not video_auto_control_enabled or not video_scan_lock:
        return

    if error is None:
        now = time.monotonic()
        if moving:
            video_motion_seen_while_locked = True
            video_last_motion_at = now
            status_var.set("VIDEO STILL PLAYING — AUTO SCAN IS OFF. Waiting for playback to stop...")
        elif video_motion_seen_while_locked and video_last_motion_at is not None:
            quiet_for = now - video_last_motion_at
            if quiet_for >= VIDEO_RESUME_QUIET_SECONDS:
                _resume_auto_scan_after_video()
                return

    root.after(VIDEO_RESUME_MONITOR_INTERVAL_MS, _video_resume_monitor_tick)


def _resume_auto_scan_after_video():
    """Clear the video lock and restore Auto Scan if it was on beforehand."""
    global video_scan_lock, video_resume_monitor_active
    global video_resume_monitor_inflight, video_motion_detection_streak
    global no_question_detection_streak, video_lock_reason
    global video_resume_should_enable_auto_scan
    global video_motion_seen_while_locked, video_last_motion_at
    global video_monitor_window_minimized

    should_enable = video_resume_should_enable_auto_scan and not automation_stopped
    was_minimized_by_monitor = video_monitor_window_minimized
    video_monitor_window_minimized = False
    video_scan_lock = False
    video_resume_monitor_active = False
    video_resume_monitor_inflight = False
    video_motion_detection_streak = 0
    no_question_detection_streak = 0
    video_lock_reason = None
    video_motion_seen_while_locked = False
    video_last_motion_at = None
    video_resume_should_enable_auto_scan = False

    if was_minimized_by_monitor and not closing:
        try:
            root.deiconify()
            root.attributes("-topmost", True)
        except Exception:
            pass

    if should_enable:
        auto_scan_var.set(True)
        try:
            auto_scan_checkbox.select()
            auto_scan_checkbox.update_idletasks()
        except Exception:
            pass
        status_var.set("VIDEO STOPPED — AUTO SCAN TURNED BACK ON.")
        # Kick off the next scan shortly after the checkbox has redrawn.
        root.after(400, auto_scan_tick)
    else:
        status_var.set("Video stopped. Auto Scan remains off because it was off before playback or automation was stopped.")


def _finish_screen_capture(image_bytes, error, video_detected=False):
    global video_motion_detection_streak, no_question_detection_streak
    if closing:
        return

    root.deiconify()
    root.attributes("-topmost", True)

    if error is not None:
        show_error(error)
        return

    if video_detected and not video_auto_control_enabled:
        set_busy(False)
        status_var.set("Video auto pause/resume is turned off. Auto Scan will continue normally.")
        return

    if video_detected:
        video_motion_detection_streak += 1
        no_question_detection_streak = 0
        set_busy(False)
        if video_motion_detection_streak >= AUTO_SCAN_OFF_CONFIRMATIONS:
            _force_auto_scan_off_for_video()
            status_var.set(
                "VIDEO MOTION CONFIRMED — AUTO SCAN IS OFF. "
                f"It will turn back on after {int(VIDEO_RESUME_QUIET_SECONDS)} seconds without video motion."
            )
        else:
            status_var.set(
                f"Possible video motion ({video_motion_detection_streak}/"
                f"{AUTO_SCAN_OFF_CONFIRMATIONS}). Checking again before turning Auto Scan off..."
            )
        return

    # A normal screenshot means the motion-based video test did not confirm
    # playback on this cycle. Let the no-question fallback verify independently.
    video_motion_detection_streak = 0
    status_var.set("Screenshot captured — analyzing...")
    threading.Thread(
        target=ask_gemini,
        args=(image_bytes,),
        name="IDK-THING-Gemini-Analysis",
        daemon=True
    ).start()


# ==========================================
# GEMINI ANALYSIS
# ==========================================

def ask_gemini(image_bytes):
    global last_auto_continue_signature

    prompt = """
You are an educational assistant analyzing an Acellus assignment screenshot.
Carefully inspect the complete screen, including question text, instructions,
answer fields, diagrams, and any highlighted/focused input boxes.

Return ONLY valid JSON with these fields:
task_type, subject, question, answer, explanation, essay,
word_count_target, requirements, action_type, target_x, target_y,
text_to_type, current_input_text, current_input_confidence, fields, confidence,
submit_button_x, submit_button_y, submit_button_label,
continue_button_x, continue_button_y, continue_button_label, continue_button_confidence,
bottom_answer_bar_visible, text_box_visible,
great_job_popup, great_job_confidence, okay_button_x, okay_button_y, okay_button_label,
login_page, login_confidence, acellus_id_x, acellus_id_y,
acellus_password_x, acellus_password_y, login_button_x, login_button_y, login_button_label.


ACELLUS GREAT JOB POPUP (CHECK THIS FIRST, BEFORE QUESTION DETECTION):
- Detect the specific centered completion modal whose heading reads "Great Job!" and whose
  message says "You have made outstanding progress in this course! Come back next week to continue."
- If that exact modal is clearly visible, set great_job_popup=true. Return great_job_confidence
  from 0 to 1 and the CENTER of its orange "Okay" button as okay_button_x and okay_button_y,
  normalized from 0..1000 relative to the FULL screenshot. Set okay_button_label to the exact
  visible label, normally "Okay". Use confidence >= 0.97 only when both the modal and button
  are unmistakable. Do not return coordinates for the X close control or any other button.
- If the exact Great Job modal is not clearly visible, set great_job_popup=false,
  great_job_confidence=0, okay_button_x=null, okay_button_y=null, and okay_button_label="".
- When great_job_popup=true, do not analyze or answer schoolwork on that screen. Set
  task_type="modal", action_type="unclear", and leave question/answer/essay empty.

ACELLUS STUDENT SIGN-IN PAGE (CHECK THIS BEFORE QUESTION DETECTION):
- If the screen clearly shows the Acellus Student Sign-In page with an "Acellus ID" field,
  a "Password" field, and a "Sign In" button, set login_page=true and task_type="login".
- Return the CENTER of the Acellus ID input in acellus_id_x/acellus_id_y, the CENTER of
  the password input in acellus_password_x/acellus_password_y, and the CENTER of the
  blue Sign In button in login_button_x/login_button_y.
- Return login_button_label as the exact visible label (normally "Sign In"). Do not use
  the Parent/Teacher Sign In link or the Student Easy Sign In link.
- login_confidence must reflect certainty that all three coordinates point to the correct
  controls. Use at least 0.97 only when all three are clearly visible. If anything is uncertain,
  set login_page=true but return null coordinates and a low login_confidence.
- When login_page=true, do not invent a question or answer. Set action_type="unclear".
- If this is not clearly the Acellus Student Sign-In page, set login_page=false and return
  null for the login coordinates.

MEDIA PLAYER CONTROL EXCLUSION (VERY IMPORTANT):
- The video player's Play, Pause, Resume, rewind, fast-forward, timeline, volume, captions,
  settings, and fullscreen controls are NEVER answer choices, input fields, or submit buttons.
- Never return a pause/play icon or any video-player control as target_x/target_y or as a
  field coordinate. Never return "Pause", "Play", or "Resume" as an answer merely because
  those words appear on player controls.
- A valid answer target must belong to the actual Acellus question response area. If the
  screen only shows a video/player control and no question, use action_type="unclear".
- A video Pause button is never a Submit/Check/Accept button.

BOTTOM ANSWER BAR VISIBILITY CHECK:
- Return bottom_answer_bar_visible=true only when a separate, long, editable answer-entry
  bar is visibly present along the bottom of the Acellus question screen, typically beside
  a Submit button. This must be an actual input control, not a printed line or decoration.
- Return bottom_answer_bar_visible=false when that separate bottom input is not visible.
- Do not mistake printed answer words, labels, or answer choices for editable input controls.

GENERAL TEXT BOX VISIBILITY CHECK (DETECTION ONLY):
- Return text_box_visible=true only when at least one actual editable text input control
  is visibly present on the current Acellus screen (for example, a rectangular field with
  a text cursor, entered text, or a clear input-field border).
- Return text_box_visible=false when no actual editable text input is visible.
- Do NOT count printed blanks, answer-choice cards, labels, decorative rectangles,
  diagrams, or empty boxes that are only part of the question illustration.
- This flag reports visibility only. Do not use it to invent a target coordinate.

TASK CLASSIFICATION:
- Use task_type "essay" for essays and long writing assignments.
- Use task_type "question" for normal questions.

IMPORTANT: DISTINGUISH DISPLAYED BLANKS FROM THE REAL ANSWER INPUT.
- Some Acellus activities display empty boxes inside the question as a visual preview
  of the answer format. Those boxes are NOT necessarily clickable input fields.
- If a separate long answer-entry bar is visible along the BOTTOM of the screen,
  especially beside a Submit button, that bottom bar is the real input target.
- Return bottom_answer_bar_visible as a JSON boolean (true or false, not quoted text).
  Set it to true only when a separate, actual editable answer bar is clearly visible
  along the bottom of the screen, usually immediately beside the Submit button.
  Set it to false when that separate input bar is not visible or cannot be identified.
- In this Acellus layout, the four boxes inside the question card show the answer
  format; they are NOT the place to click or type. The long bar at the BOTTOM, beside
  the Submit button, is the actual answer-entry area.
- IMPORTANT: exactly ONE of the four displayed boxes may be green. The green box
  marks the ONE value Acellus is currently requesting. Identify which coordinate
  that green box represents from its row and position (x-intercept x, x-intercept y,
  y-intercept x, or y-intercept y).
- Click ONLY the center of the long bottom answer-entry bar and type ONLY the single
  value requested by the green box. Do NOT type all four values, and do NOT click
  any of the four display boxes. Leave Submit alone.
- For example, for -x + y = 3, the intercepts are (-3, 0) and (0, 3). If the FIRST
  x-intercept box is green, type only -3. If the second x-intercept box is green,
  type only 0. If the first y-intercept box is green, type only 0. If the second
  y-intercept box is green, type only 3.
- Treat the green highlight as the active field indicator, not as a click target.
- Only use action_type "multiple_choice" when the screen clearly shows separate
  selectable answer choices (such as A/B/C/D or distinct option cards).
- Use action_type "multi_blank" ONLY when each displayed blank is itself a clearly
  editable field that must be clicked separately.
- If multiple displayed blanks are answered one at a time through one separate
  bottom answer-entry bar, use action_type "text_entry", target that single bottom
  bar, and put ONLY the value for the currently green-highlighted box in text_to_type.
- If the question has one actual editable field, use action_type "text_entry".
- If the screen layout or field locations are uncertain, use action_type "unclear"
  and do not invent coordinates.

MATH AND COORDINATE-INTERCEPT QUESTIONS:
- Solve the math first; do not just read the color or focus state of a blank.
- For an x-intercept, set y=0 and solve for x.
- For a y-intercept, set x=0 and solve for y.
- For a coordinate pair, determine the values in their displayed order.
- Read the labels next to each blank and associate each value with the correct label.
- For example, for -x + y = 3, x-intercept is (-3, 0) and y-intercept is (0, 3).
- In that example, the four values in visual reading order are -3, 0, 0, 3.
- If a separate bottom answer-entry bar exists, inspect which one of the four
  display boxes is green and return ONLY its corresponding value in text_to_type.
  Target the bottom bar; do NOT return separate field coordinates.
- Only return field entries for separately editable blanks when no shared answer bar
  is present and the blanks are clearly clickable.

CURRENT ANSWER FIELD INSPECTION (IMPORTANT):
- For action_type "text_entry", inspect the actual editable input field whose center is
  returned in target_x and target_y.
- For action_type "essay_entry", inspect the actual essay writing editor whose center is
  returned in target_x and target_y. Read all text already present in the editor, as much
  as is visible, and return it in current_input_text. Return "" only when the editor is
  clearly empty. Return null if any existing content may be present but cannot be read
  completely and confidently.
- Return "current_input_text" as the exact text currently visible inside that field/editor.
  Return an empty string "" only when the field is visibly empty. Return null if the
  field contents are obscured, truncated, too small, or cannot be read confidently.
- Return "current_input_confidence" from 0 to 1, measuring how confidently the complete
  current field contents were read. Use 0.98 or higher only when every character is clear.
- Do not put the expected answer into current_input_text. This must describe what is
  already present in the Acellus field before any automation happens.
- Ignore placeholder text such as "Type your answer"; a field showing only a placeholder
  is empty and should return current_input_text as "".
- For action_type "multi_blank", each fields[] item must also include:
  "current_text": exact text already in that specific editable field ("" if visibly empty,
  null if unreadable), and "current_text_confidence": 0..1.
- Never infer or guess current field contents. If any field cannot be read, use null and
  a low confidence score so the helper will leave it untouched.

FIELDS FORMAT:
"fields" must be a JSON array. Each item must contain:
  "label": a short description such as "x-intercept x-coordinate",
  "text": the value to enter in that blank,
  "x": horizontal screen coordinate from 0 to 1000,
  "y": vertical screen coordinate from 0 to 1000,
  "current_text": exact existing field contents ("" if empty, null if unreadable),
  "current_text_confidence": confidence from 0 to 1.
Coordinates must point to the CENTER of the actual editable blank, not a label,
not a colored highlight outside the blank, and not Submit/Save/Done/navigation.
Use an empty array if the question does not have multiple blanks.

CONTINUE / DONE BUTTON DETECTION:
- Also inspect for the Acellus essay editor's completion button. In the essay editor layout,
  it is at the BOTTOM-RIGHT corner of the large writing panel, in its bottom footer. It is
  a bright purple rounded button with a white checkmark icon and the visible word "Done".
  It sits immediately to the RIGHT of a separate purple "Save" button. The Save button is
  NOT the Done button and must never be clicked.
- Detect that exact purple checkmark + "Done" button even when the essay text is long and
  the editor footer is near the bottom edge of the screen. The button's center is inside
  the writing panel, not the separate Score Boost panel on the right.
- Also allow an actual assignment action button whose exact visible label is "Continue",
  "Done", or "Done!". It must be a real page action button, not a video player control,
  browser control, Save button, or unrelated link.
- If one is clearly visible, return the CENTER of that button as continue_button_x and
  continue_button_y, normalized from 0..1000 relative to the FULL screenshot, and return
  continue_button_label as the exact visible label. Return continue_button_confidence
  from 0 to 1 for certainty that the coordinates point to the correct button. Use 0.98+
  only when the label and button are unmistakable.
- If no clear matching button is visible, return null for both coordinates, an empty label,
  and continue_button_confidence=0. Never guess its location.

SUBMIT BUTTON DETECTION:
- Also inspect whether a clearly labeled Submit, Check, or Accept button is visible.
- Only return submit_button_x and submit_button_y if the button label is readable and
  the button is clearly the action that checks/submits this current question.
- Never use a green answer blank, selected choice, Next, Continue, Save, or navigation
  control as the submit button.
- If no clearly labeled submit/check/accept button is visible, return null for both.
- Return submit_button_label as the exact visible label, or an empty string.

SHORT QUESTIONS:
- Multiple choice: return the correct option and its center coordinate.
- One text blank: identify the center of the actual input field and text_to_type.
- Multiple displayed blanks with one shared bottom answer bar and one green active
  box: use text_entry, target the bar, and put ONLY the value for the green box
  in text_to_type.
- Multiple blanks that are individually editable: use multi_blank and populate fields.
- For math, include a short worked explanation and make sure answer values match
  the field values.

ESSAY MODE:
- Read the writing instructions, requested topic, level, minimum word count,
  and all requirements visible on screen.
- Write a complete draft that follows those requirements and uses clear paragraphs.
- Do not invent requirements. Meet the stated minimum word count.
- Put the draft in "essay", target count in "word_count_target" (0 if none),
  and requirements in a list.
- Use action_type "essay_entry" only if the writing editor is clearly visible.
- For essay_entry, target the center of the editor, never Save/Done/Submit.

ACTION TYPES:
"multiple_choice", "text_entry", "multi_blank", "essay_entry", "unclear".

COORDINATES:
Use normalized coordinates 0..1000, where (0,0) is top-left and (1000,1000)
is bottom-right. Never guess. If unsure, use action_type "unclear".

CONFIDENCE:
Return a number from 0 to 1. Be conservative. Confidence must reflect both
answer correctness and target-coordinate accuracy. For multi_blank, use high
confidence only if every field and its label are clearly visible.

Return JSON only, with no Markdown fences.
"""

    try:

        response = client.models.generate_content(

            model=MODEL,

            contents=[
                types.Part.from_bytes(
                    data=image_bytes,
                    mime_type="image/jpeg"
                ),
                prompt
            ],

            config=types.GenerateContentConfig(
                response_mime_type="application/json"
            )
        )

        raw = (
            response.text or "{}"
        ).strip()

        raw = raw.replace(
            "```json",
            ""
        )

        raw = raw.replace(
            "```",
            ""
        ).strip()

        data = json.loads(raw)

        if (
            isinstance(data, dict)
            and data.get("great_job_popup") is True
        ):
            root.after(0, _handle_great_job_popup, data)
            return

        root.after(
            0,
            display_result,
            data
        )

    except Exception as error:

        root.after(
            0,
            show_error,
            error
        )


def _handle_great_job_popup(data):
    """Dismiss only the clearly identified Acellus Great Job modal."""
    global no_question_detection_streak, video_motion_detection_streak

    if closing:
        return

    try:
        confidence = float(data.get("great_job_confidence", 0))
    except (TypeError, ValueError):
        confidence = 0.0

    button_label = " ".join(
        str(data.get("okay_button_label", "")).casefold().split()
    ).strip(" .,:;!?-")

    screen_width, screen_height = pyautogui.size()
    button_point = _login_coordinate(
        data, "okay_button_x", "okay_button_y", screen_width, screen_height
    )

    # Require the exact completion-modal signal, a high confidence score,
    # the expected button label, and valid in-screen coordinates. Never guess.
    if (
        data.get("great_job_popup") is not True
        or confidence < 0.97
        or button_label != "okay"
        or button_point is None
    ):
        set_busy(False)
        _idk_debug_log(
            "Great Job popup candidate rejected: "
            f"confidence={confidence:.3f}; button_label={button_label!r}; "
            f"coordinates_valid={button_point is not None}. No click was made."
        )
        status_var.set(
            "Great Job popup was unclear, so no button was clicked. Auto Scan will check again."
        )
        return

    window_hidden = False
    try:
        # The helper is normally topmost. Hide it so the detected Acellus button
        # is exposed before sending the click at the screenshot's screen position.
        root.attributes("-topmost", False)
        root.withdraw()
        window_hidden = True
        root.update_idletasks()
        pyautogui.click(*button_point)
        no_question_detection_streak = 0
        video_motion_detection_streak = 0
        _idk_debug_log(
            f"Detected Acellus Great Job popup (confidence={confidence:.3f}); "
            f"clicked its Okay button at {button_point}."
        )
        status_var.set(
            "Acellus Great Job popup detected — clicked Okay. Auto Scan will continue."
        )
    except Exception as error:
        _idk_log_exception("Could not click the Acellus Great Job Okay button", error)
        status_var.set("Found the Great Job popup, but could not click Okay: " + str(error))
    finally:
        set_busy(False)
        if window_hidden and not closing:
            try:
                root.deiconify()
                root.attributes("-topmost", True)
            except Exception:
                pass


# ==========================================
# WORD COUNT
# ==========================================

def count_words(text):

    return len(
        text.strip().split()
    )


def update_word_count(event=None):

    text = essay_box.get(
        "1.0",
        "end-1c"
    )

    count = count_words(text)

    target = current_target.get()

    if target > 0:

        remaining = max(
            0,
            target - count
        )

        word_count_label.config(
            text=f"{count} / {target} words | {remaining} remaining"
        )

    else:

        word_count_label.config(
            text=f"{count} words"
        )


# ==========================================
# AUTOMATION VALIDATION HELPERS
# ==========================================

def _is_clear_submit_label(label):
    """Accept common visible variants of the three allowed submit actions."""
    normalized = " ".join(str(label or "").strip().casefold().split())
    normalized = normalized.strip(" .,:;!?-_")
    allowed = {
        "submit", "submit answer", "submit answers", "submit assignment",
        "submit response", "check", "check answer", "check answers",
        "check my answer", "check your answer", "accept", "accept answer",
        "accept and continue",
    }
    if normalized in allowed:
        return True
    # Some Acellus layouts add a short qualifier to the button label, e.g.
    # "Check the answer" or "Submit this answer". Only the three approved
    # action words are accepted, and the label must remain short.
    words = normalized.split()
    return bool(words and words[0] in {"submit", "check", "accept"} and len(words) <= 5)


def _is_clear_continue_label(label):
    """Accept exact Continue, Done, or Done! button labels from screen analysis."""
    normalized = " ".join(str(label or "").strip().casefold().split())
    normalized = normalized.strip(" .,:;!?-_")
    return normalized in {"continue", "done", "done!"}


def _click_detected_result_continue(target):
    """Click a clearly detected Acellus result-screen Continue button once."""
    global last_auto_continue_signature

    if closing or escape_event.is_set() or automation_stopped or not auto_click_var.get():
        _idk_debug_log("Result Continue click skipped: automation is stopped or Auto Click is disabled.")
        return
    if not isinstance(target, dict) or str(target.get("label", "")).strip().casefold() != "continue":
        return

    try:
        x = int(target["x"])
        y = int(target["y"])
        confidence = float(target.get("confidence", 0))
        width, height = pyautogui.size()
        if confidence < DONE_BUTTON_CONFIDENCE or not (0 <= x < width and 0 <= y < height):
            _idk_debug_log(
                f"Result Continue click skipped: confidence={confidence:.3f}, point=({x}, {y}), "
                f"screen={width}x{height}."
            )
            return

        signature = ("continue", x, y)
        if signature == last_auto_continue_signature:
            _idk_debug_log("Result Continue click skipped: this same visible button was already clicked.")
            return

        if escape_event.is_set() or automation_stopped or closing:
            return
        root.attributes("-topmost", False)
        root.withdraw()
        time.sleep(0.25)
        if escape_event.is_set() or automation_stopped or closing:
            return
        _idk_debug_log(
            f"Result-screen action: clicking detected Continue button at ({x}, {y}); "
            f"button_confidence={confidence:.3f}."
        )
        pyautogui.click(x, y)
        last_auto_continue_signature = signature
        status_var.set("Clicked the detected Acellus Continue button.")
    except Exception as error:
        _idk_debug_log(f"Result Continue click failed: {error}")
        status_var.set("Could not click the detected Continue button: " + str(error))
    finally:
        if not closing:
            try:
                root.deiconify()
                root.attributes("-topmost", True)
            except Exception:
                pass


def _is_media_control_label(value):
    """Reject player-control labels accidentally returned as a question/answer."""
    normalized = " ".join(str(value or "").casefold().split()).strip(" .,:;!?-_")
    blocked = {
        "play", "pause", "resume", "rewind", "fast forward", "skip", "mute", "unmute",
        "volume", "captions", "subtitles", "fullscreen", "full screen", "play video",
        "pause video", "resume video", "playback", "play/pause", "pause/play",
    }
    return normalized in blocked


def _auto_action_signature(action):
    """Stable fingerprint that intentionally ignores slightly varying coordinates."""
    if not isinstance(action, dict):
        return None
    question = " ".join(str(action.get("question", "")).casefold().split())
    answer = " ".join(str(action.get("answer", "") or action.get("text", "")).casefold().split())
    action_type = str(action.get("type", "")).casefold()
    fields = tuple(
        (
            " ".join(str(field.get("label", "")).casefold().split()),
            " ".join(str(field.get("text", "")).casefold().split()),
        )
        for field in action.get("fields", [])
        if isinstance(field, dict)
    )
    return action_type, question, answer, fields


def _submit_target_is_valid(action):
    if not isinstance(action, dict):
        return False
    target = action.get("submit_target")
    if not isinstance(target, dict) or not _is_clear_submit_label(target.get("label")):
        return False
    if not isinstance(target.get("x"), (int, float)) or not isinstance(target.get("y"), (int, float)):
        return False
    try:
        confidence = float(action.get("confidence", 0))
    except (TypeError, ValueError):
        return False
    return confidence >= AUTO_SUBMIT_CONFIDENCE


# ==========================================
# EXISTING ANSWER FIELD COMPARISON
# ==========================================

def _normalize_answer_for_compare(value):
    """Normalize harmless formatting differences without changing answer meaning."""
    import unicodedata
    if value is None:
        return None
    text = unicodedata.normalize("NFKC", str(value))
    text = (text.replace("\u2212", "-")
                .replace("\u2013", "-")
                .replace("\u2014", "-")
                .replace("\u00a0", " "))
    return " ".join(text.strip().casefold().split())


def _field_read_is_confident(value, confidence):
    try:
        score = float(confidence)
    except (TypeError, ValueError):
        return False
    return isinstance(value, str) and score >= MIN_INPUT_READ_CONFIDENCE


def _existing_answer_fields_match(action):
    """True only when all editable field contents were clearly read and match."""
    if not isinstance(action, dict):
        return False
    action_type = action.get("type")
    if action_type == "text_entry":
        current = action.get("current_input_text")
        expected = action.get("text", "")
        if not _field_read_is_confident(current, action.get("current_input_confidence")):
            return False
        return _normalize_answer_for_compare(current) == _normalize_answer_for_compare(expected)
    if action_type == "multi_blank":
        fields = action.get("fields", [])
        if not fields:
            return False
        for field in fields:
            if not isinstance(field, dict):
                return False
            current = field.get("current_text")
            expected = field.get("text", "")
            if not _field_read_is_confident(current, field.get("current_text_confidence")):
                return False
            if _normalize_answer_for_compare(current) != _normalize_answer_for_compare(expected):
                return False
        return True
    return False


def _all_existing_fields_are_readable(action):
    """Fail closed before clearing anything unless every target field was read clearly."""
    if not isinstance(action, dict):
        return False
    if action.get("type") == "text_entry":
        return _field_read_is_confident(
            action.get("current_input_text"), action.get("current_input_confidence")
        )
    if action.get("type") == "multi_blank":
        fields = action.get("fields", [])
        return bool(fields) and all(
            isinstance(field, dict)
            and _field_read_is_confident(
                field.get("current_text"), field.get("current_text_confidence")
            )
            for field in fields
        )
    return True


# ==========================================
# DISPLAY RESULTS
# ==========================================

def display_result(data):

    global last_answer
    global last_essay
    global pending_action
    global busy
    global last_auto_signature, last_apply_signature, last_auto_essay_signature
    global no_question_detection_streak, video_motion_detection_streak

    # Login pages must be handled before the no-question/video fallback.
    if _handle_acellus_login_result(data):
        return

    # Treat a scan with no readable question as a possible video/lesson screen.
    # This fallback does not depend on motion being detected.
    raw_question = data.get("question", "")
    question_text = " ".join(str(raw_question or "").split()).strip()
    question_lower = question_text.casefold().strip(" .,:;!?-_")
    unreadable_markers = {
        "", "none", "null", "n/a", "na", "unknown", "not readable",
        "not visible", "unreadable", "can't read", "cannot read",
        "no question", "no question visible", "no question detected",
        "no assignment visible", "unable to identify", "unclear"
    }
    essay_text = str(data.get("essay", "") or "").strip()
    task_hint = str(data.get("task_type", "")).strip().casefold()
    has_readable_question = (
        len(question_text) >= 8
        and not _is_media_control_label(question_text)
        and question_lower not in unreadable_markers
        and not any(marker in question_lower for marker in (
            "question is not readable", "question not visible",
            "no readable question", "unable to read the question"
        ))
    )
    is_readable_essay = task_hint == "essay" and len(essay_text) >= 40

    if not has_readable_question and not is_readable_essay:
        pending_action = None
        busy = False
        try:
            scan_button.config(state="normal")
            apply_button.config(state="disabled")
            type_essay_button.config(state="disabled")
        except (NameError, tk.TclError):
            pass

        if not video_auto_control_enabled:
            no_question_detection_streak = 0
            status_var.set("No readable question detected. Video auto pause/resume is turned off.")
            return

        no_question_detection_streak += 1
        if no_question_detection_streak >= AUTO_SCAN_OFF_CONFIRMATIONS:
            _force_auto_scan_off_for_video("no_question")
            status_var.set(
                "NO QUESTION DETECTED IN "
                f"{no_question_detection_streak} CONSECUTIVE SCANS — AUTO SCAN IS OFF. "
                "Waiting to detect video motion, then it will resume after playback stops."
            )
        else:
            status_var.set(
                "No readable question yet ("
                f"{no_question_detection_streak}/{AUTO_SCAN_OFF_CONFIRMATIONS}). "
                "Checking one more time before turning Auto Scan off..."
            )
        return

    # A readable question or essay breaks the consecutive no-question streak.
    no_question_detection_streak = 0
    video_motion_detection_streak = 0

    task_type = str(
        data.get("task_type", "question")
    ).lower()

    last_answer = str(
        data.get("answer", "")
    ).strip()

    last_essay = str(
        data.get("essay", "")
    ).strip()

    try:

        confidence = float(
            data.get("confidence", 0)
        )

    except (TypeError, ValueError):

        confidence = 0

    action_type = str(
        data.get("action_type", "unclear")
    ).lower()

    # Read the bottom-answer-bar flag defensively. Gemini may return a JSON
    # boolean or, occasionally, a string such as "true".
    raw_bottom_flag = data.get("bottom_answer_bar_visible", False)
    bottom_answer_bar_visible = (
        raw_bottom_flag is True
        or (
            isinstance(raw_bottom_flag, str)
            and raw_bottom_flag.strip().casefold() in ("true", "yes", "1")
        )
    )

    raw_text_box_flag = data.get("text_box_visible", False)
    text_box_visible = (
        raw_text_box_flag is True
        or (
            isinstance(raw_text_box_flag, str)
            and raw_text_box_flag.strip().casefold() in ("true", "yes", "1")
        )
    )

    _idk_debug_log(
        f"Bottom answer bar flag: {raw_bottom_flag!r}; "
        f"text_box_visible flag: {raw_text_box_flag!r}; "
        f"action_type before safeguard: {action_type!r}"
    )

    # Detection-only safety check: if an editable text box is visible,
    # do not let a multiple-choice classification click printed question text.
    if (bottom_answer_bar_visible or text_box_visible) and action_type == "multiple_choice":
        _idk_debug_log(
            "Editable answer field detected. Blocking multiple-choice click target."
        )
        action_type = "unclear"

    # Defensive rule: never automate a player-control word as an answer.
    if _is_media_control_label(data.get("text_to_type")) or _is_media_control_label(last_answer):
        action_type = "unclear"

    pending_action = None

    # Get the screen dimensions before converting any normalized coordinates.
    screen_width, screen_height = pyautogui.size()

    submit_x_raw = data.get("submit_button_x")
    submit_y_raw = data.get("submit_button_y")
    submit_label = str(data.get("submit_button_label", "")).strip().lower()
    submit_target = None
    if (
        isinstance(submit_x_raw, (int, float))
        and isinstance(submit_y_raw, (int, float))
        and 0 <= submit_x_raw <= 1000
        and 0 <= submit_y_raw <= 1000
        and _is_clear_submit_label(submit_label)
    ):
        submit_target = {
            "x": round(float(submit_x_raw) * screen_width / 1000),
            "y": round(float(submit_y_raw) * screen_height / 1000),
            "label": submit_label,
        }

    continue_x_raw = data.get("continue_button_x")
    continue_y_raw = data.get("continue_button_y")
    continue_label = str(data.get("continue_button_label", "")).strip()
    try:
        continue_button_confidence = float(data.get("continue_button_confidence", 0))
    except (TypeError, ValueError):
        continue_button_confidence = 0.0
    continue_target = None
    if (
        isinstance(continue_x_raw, (int, float))
        and isinstance(continue_y_raw, (int, float))
        and 0 <= continue_x_raw <= 1000
        and 0 <= continue_y_raw <= 1000
        and _is_clear_continue_label(continue_label)
        and continue_button_confidence >= DONE_BUTTON_CONFIDENCE
    ):
        continue_target = {
            "x": round(float(continue_x_raw) * screen_width / 1000),
            "y": round(float(continue_y_raw) * screen_height / 1000),
            "label": continue_label,
            "confidence": continue_button_confidence,
        }

    x_raw = data.get("target_x")
    y_raw = data.get("target_y")

    if action_type == "multi_blank":
        raw_fields = data.get("fields", [])
        mapped_fields = []

        if isinstance(raw_fields, list):
            for field in raw_fields:
                if not isinstance(field, dict):
                    continue
                fx = field.get("x")
                fy = field.get("y")
                value = str(field.get("text", "")).strip()
                if (
                    isinstance(fx, (int, float))
                    and isinstance(fy, (int, float))
                    and 0 <= fx <= 1000
                    and 0 <= fy <= 1000
                    and value
                ):
                    current_text = field.get("current_text")
                    try:
                        current_text_confidence = float(field.get("current_text_confidence", 0))
                    except (TypeError, ValueError):
                        current_text_confidence = 0.0
                    mapped_fields.append({
                        "label": str(field.get("label", "Answer field")),
                        "text": value,
                        "current_text": current_text if isinstance(current_text, str) else None,
                        "current_text_confidence": current_text_confidence,
                        "x": round(float(fx) * screen_width / 1000),
                        "y": round(float(fy) * screen_height / 1000),
                    })

        # Require at least two valid, individually identified blanks.
        if len(mapped_fields) >= 2:
            pending_action = {
                "type": "multi_blank",
                "fields": mapped_fields,
                "answer": last_answer,
                "confidence": confidence,
                "question": str(data.get("question", "")).strip(),
                "submit_target": submit_target
            }

    elif (
        action_type in (
            "multiple_choice",
            "text_entry",
            "essay_entry"
        )
        and isinstance(x_raw, (int, float))
        and isinstance(y_raw, (int, float))
        and 0 <= x_raw <= 1000
        and 0 <= y_raw <= 1000
    ):
        current_input_text = data.get("current_input_text")
        try:
            current_input_confidence = float(data.get("current_input_confidence", 0))
        except (TypeError, ValueError):
            current_input_confidence = 0.0
        pending_action = {
            "type": action_type,
            "x": round(float(x_raw) * screen_width / 1000),
            "y": round(float(y_raw) * screen_height / 1000),
            "text": str(data.get("text_to_type", "")).strip() or last_answer,
            "current_input_text": current_input_text if isinstance(current_input_text, str) else None,
            "current_input_confidence": current_input_confidence,
            "answer": last_answer,
            "confidence": confidence,
            "question": str(data.get("question", "")).strip(),
            "submit_target": submit_target,
            "continue_target": continue_target
        }

    # QUESTION DETAILS

    result_box.config(
        state="normal"
    )

    result_box.delete(
        "1.0",
        tk.END
    )

    result_box.insert(
        tk.END,
        "SUBJECT\n"
        + str(data.get("subject", "Unknown"))
        + "\n\n"
    )

    result_box.insert(
        tk.END,
        "ASSIGNMENT / QUESTION\n"
        + str(data.get("question", "Not readable"))
        + "\n\n"
    )

    result_box.insert(
        tk.END,
        "EXPLANATION\n"
        + str(data.get("explanation", "No explanation returned."))
    )

    requirements = data.get(
        "requirements",
        []
    )

    if isinstance(requirements, list) and requirements:

        result_box.insert(
            tk.END,
            "\n\nREQUIREMENTS IDENTIFIED\n"
        )

        for item in requirements:

            result_box.insert(
                tk.END,
                "• " + str(item) + "\n"
            )

    result_box.config(
        state="disabled"
    )

    # ESSAY MODE

    if task_type == "essay" and last_essay:

        essay_box.delete(
            "1.0",
            tk.END
        )

        essay_box.insert(
            "1.0",
            last_essay
        )

        try:

            target = int(
                data.get("word_count_target", 0)
            )

        except (TypeError, ValueError):

            target = 0

        current_target.set(
            max(0, target)
        )

        update_word_count()

        type_essay_button.config(state="normal")

        apply_button.config(
            state="disabled"
        )

        action_preview.config(
            state="normal"
        )

        action_preview.delete(
            "1.0",
            tk.END
        )

        action_preview.insert(
            tk.END,
            "Essay mode: Auto Scan checks whether the detected writing editor is empty before typing. It will not overwrite existing text. After typing, it can click a clearly labeled Continue, Done, or Done! button."
        )

        action_preview.config(
            state="disabled"
        )

        auto_essay_ready = (
            isinstance(pending_action, dict)
            and pending_action.get("type") == "essay_entry"
            and text_box_visible
            and auto_click_var.get()
            and not escape_event.is_set()
            and not automation_stopped
            and confidence >= AUTO_CONFIDENCE
        )

        if auto_essay_ready:
            status_var.set(
                "Essay and writing box detected — checking whether the editor is empty..."
            )
        else:
            status_var.set(
                "Essay draft generated — review it in the Essays tab. Automatic typing needs a clearly detected writing box and 90%+ confidence."
            )
            notebook.select(essay_tab)

    else:



        type_essay_button.config(
            state="disabled"
        )

        if pending_action:

            action_preview.config(state="normal")
            action_preview.delete("1.0", tk.END)

            if pending_action["type"] == "multi_blank":
                preview = "MULTI-BLANK FILL — automatic when enabled and confidence is high\n"
                preview += "The helper will fill each labeled blank, not click the highlighted box.\n"
                for field in pending_action["fields"]:
                    preview += f"{field['label']}: {field['text']}\n"
                preview += f"Confidence: {round(confidence * 100)}%"
            else:
                preview = (
                    "Action: " + action_type
                    + "\nConfidence: " + str(round(confidence * 100)) + "%"
                    + "\nTarget: (" + str(pending_action["x"])
                    + ", " + str(pending_action["y"]) + ")"
                )

            action_preview.insert(tk.END, preview)
            action_preview.config(state="disabled")
            apply_button.config(state="normal")

        else:

            action_preview.config(
                state="normal"
            )

            action_preview.delete(
                "1.0",
                tk.END
            )

            action_preview.insert(
                tk.END,
                "No safe answer target identified."
            )

            action_preview.config(
                state="disabled"
            )

            apply_button.config(
                state="disabled"
            )

        status_var.set(
            "Question scan complete — review the suggestion."
        )

    busy = False

    # The result/score screen appears AFTER the essay editor's Done button is used.
    # It is a separate scan from the essay-entry scan, so handle its Continue button
    # independently instead of expecting the earlier essay screenshot to contain it.
    if (
        isinstance(continue_target, dict)
        and str(continue_target.get("label", "")).strip().casefold() == "continue"
        and action_type != "essay_entry"
        and auto_click_var.get()
        and not escape_event.is_set()
        and not automation_stopped
        and not closing
    ):
        root.after(500, lambda target=dict(continue_target): _click_detected_result_continue(target))
    elif not isinstance(continue_target, dict):
        last_auto_continue_signature = None

    scan_button.config(
        state="normal"
    )

    # Automatically type an essay only when Auto Clicking/Typing is enabled,
    # Gemini explicitly identified the visible writing editor, and confidence
    # meets the same threshold used for other automatic actions. A signature
    # prevents the three-second scan loop from typing the same essay twice.
    if (
        task_type == "essay"
        and last_essay
        and isinstance(pending_action, dict)
        and pending_action.get("type") == "essay_entry"
        and text_box_visible
        and auto_click_var.get()
        and not escape_event.is_set()
        and not automation_stopped
        and confidence >= AUTO_CONFIDENCE
    ):
        essay_signature = (
            str(pending_action.get("question", "")),
            str(last_essay),
            int(pending_action.get("x", -1)),
            int(pending_action.get("y", -1)),
        )
        if essay_signature != last_auto_essay_signature:
            last_auto_essay_signature = essay_signature
            status_var.set("Essay editor detected — checking its current contents before typing...")
            root.after(650, lambda: type_essay_manually(auto=True))
        else:
            status_var.set("This essay was already auto-typed. Skipping duplicate typing.")

    # Automatic action for short questions.
    if (
        task_type != "essay"
        and pending_action
        and auto_click_var.get()
        and not escape_event.is_set()
        and not automation_stopped
        and confidence >= AUTO_CONFIDENCE
        and action_type in (
            "multiple_choice",
            "text_entry",
            "multi_blank"
        )
    ):

        signature = _auto_action_signature(pending_action)

        if signature != last_auto_signature:
            last_auto_signature = signature
            status_var.set(
                "High confidence — applying this answer once. Duplicate typing is blocked."
            )
            root.after(500, automatic_apply)
        else:
            # On later scans, compare the value currently visible in Acellus.
            # Submit only when it matches; if the prior attempt was blocked because
            # the field could not be read, allow one safe correction once it is readable.
            if _existing_answer_fields_match(pending_action):
                if (
                    auto_submit_var.get()
                    and _submit_target_is_valid(pending_action)
                    and last_submit_signature != signature
                ):
                    status_var.set("The visible answer matches the expected answer — submitting without retyping.")
                    root.after(250, lambda a=dict(pending_action), sig=signature: automatic_submit_only(a, sig))
                else:
                    status_var.set("The visible answer already matches the expected answer. No duplicate typing needed.")
            elif _all_existing_fields_are_readable(pending_action) and last_apply_signature != signature:
                last_apply_signature = signature
                status_var.set("The visible answer does not match. Correcting the field once, then checking submission.")
                root.after(250, automatic_apply)
            else:
                status_var.set(
                    "The answer field could not be verified as correct. No repeated typing or submission was attempted. "
                    "Check the field manually if it still looks wrong."
                )


# ==========================================
# APPLY SHORT ANSWER ACTION
# ==========================================

def apply_action(action):
    global last_apply_submit_status, last_submit_signature, last_apply_signature, last_apply_input_status

    last_apply_submit_status = "not_run"
    last_apply_input_status = "not_checked"
    if not action or escape_event.is_set() or automation_stopped:
        return False

    action_type = action.get("type")
    if action_type == "essay_entry":
        return False

    # Do not clear or replace text unless Gemini could read the complete current
    # contents of every target field. This avoids deleting text from the wrong box.
    if action_type in ("text_entry", "multi_blank") and not _all_existing_fields_are_readable(action):
        last_apply_input_status = "field_unreadable"
        last_apply_submit_status = "not_run"
        status_var.set(
            "Could not read the complete current answer field confidently. "
            "Left the field untouched; scan again or enter it manually."
        )
        return False

    signature = _auto_action_signature(action)

    try:
        screen_width, screen_height = pyautogui.size()

        # Validate every coordinate before minimizing the app or touching the page.
        if action_type == "multi_blank":
            targets = [(field.get("x"), field.get("y")) for field in action.get("fields", [])]
        else:
            targets = [(action.get("x"), action.get("y"))]
        if not targets or any(
            not isinstance(x, (int, float)) or not isinstance(y, (int, float))
            or not (0 <= int(x) < screen_width and 0 <= int(y) < screen_height)
            for x, y in targets
        ):
            last_apply_input_status = "invalid_coordinates"
            last_apply_submit_status = "invalid_coordinates"
            status_var.set("Answer field coordinates were invalid. Nothing was changed.")
            return False

        root.attributes("-topmost", False)
        root.withdraw()
        time.sleep(0.5)

        if action_type == "multi_blank":
            any_replaced = False
            all_already_correct = True
            for field in action["fields"]:
                if escape_event.is_set() or automation_stopped:
                    raise InterruptedError("Automation stopped by Escape.")
                current_value = field.get("current_text", "")
                expected_value = field.get("text", "")
                already_correct = (
                    _normalize_answer_for_compare(current_value)
                    == _normalize_answer_for_compare(expected_value)
                )
                if already_correct:
                    continue
                all_already_correct = False
                any_replaced = True
                pyautogui.click(int(field["x"]), int(field["y"]))
                time.sleep(0.12)
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.06)
                pyautogui.press("backspace")
                time.sleep(0.08)
                if not type_text_interruptibly(expected_value, interval=0.025):
                    raise InterruptedError("Automation stopped by Escape.")
                time.sleep(0.18)
            last_apply_input_status = "already_correct" if all_already_correct else "replaced"
        elif action_type == "text_entry":
            current_value = action.get("current_input_text", "")
            expected_value = action.get("text", "")
            if _normalize_answer_for_compare(current_value) == _normalize_answer_for_compare(expected_value):
                last_apply_input_status = "already_correct"
            else:
                last_apply_input_status = "replaced"
                pyautogui.moveTo(int(action["x"]), int(action["y"]), duration=0.25)
                if escape_event.is_set() or automation_stopped:
                    raise InterruptedError("Automation stopped by Escape.")
                pyautogui.click()
                time.sleep(0.12)
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.06)
                pyautogui.press("backspace")
                time.sleep(0.08)
                if not type_text_interruptibly(expected_value, interval=0.02):
                    raise InterruptedError("Automation stopped by Escape.")
        else:
            # Multiple-choice actions select the identified option; they do not
            # inspect or overwrite a text field.
            last_apply_input_status = "selected"
            pyautogui.moveTo(int(action["x"]), int(action["y"]), duration=0.35)
            if escape_event.is_set() or automation_stopped:
                raise InterruptedError("Automation stopped by Escape.")
            pyautogui.click()

        submit_target = action.get("submit_target")
        if not auto_submit_var.get():
            last_apply_submit_status = "disabled"
        elif _submit_target_is_valid(action):
            time.sleep(0.65)
            if escape_event.is_set() or automation_stopped:
                raise InterruptedError("Automation stopped before submitting.")
            submit_x, submit_y = int(submit_target["x"]), int(submit_target["y"])
            if not (0 <= submit_x < screen_width and 0 <= submit_y < screen_height):
                last_apply_submit_status = "invalid_coordinates"
            else:
                pyautogui.click(submit_x, submit_y)
                time.sleep(0.35)
                last_apply_submit_status = "clicked"
                last_submit_signature = signature
        else:
            last_apply_submit_status = "not_detected"

        root.deiconify()
        root.attributes("-topmost", True)
        if action_type in ("text_entry", "multi_blank"):
            last_apply_signature = signature
        return True

    except InterruptedError:
        last_apply_submit_status = "cancelled"
        root.deiconify()
        root.attributes("-topmost", True)
        status_var.set("Automation stopped. Any action already sent cannot be undone.")
        return False

    except Exception as error:
        last_apply_submit_status = "error"
        root.deiconify()
        root.attributes("-topmost", True)
        messagebox.showerror("Action Error", str(error))
        return False


def automatic_apply():
    if (
        not auto_click_var.get()
        or escape_event.is_set()
        or automation_stopped
        or not pending_action
        or closing
    ):
        return

    action = dict(pending_action)
    if apply_action(action):
        input_message = (
            "The answer already matched; nothing was retyped. "
            if last_apply_input_status == "already_correct"
            else "The previous field contents did not match, so they were cleared and replaced. "
            if last_apply_input_status == "replaced"
            else ""
        )
        if last_apply_submit_status == "clicked":
            status_var.set(input_message + "The detected Submit/Check button was clicked. Confirm Acellus accepted it.")
        elif last_apply_submit_status == "not_detected":
            status_var.set(input_message + "No sufficiently clear Submit/Check button was detected. Submit manually if needed.")
        elif last_apply_submit_status == "disabled":
            status_var.set(input_message + "Auto-submit is turned off; submit it manually.")
        elif last_apply_submit_status == "invalid_coordinates":
            status_var.set(input_message + "Submit coordinates were invalid. Submit manually.")
        else:
            status_var.set(input_message + "Answer action completed. Check the Acellus page before continuing.")
        apply_button.config(state="disabled")


def automatic_submit_only(action, signature):
    """Retry only the submit click for a previously typed answer; never retype it."""
    global last_submit_signature

    if closing or escape_event.is_set() or automation_stopped or not auto_submit_var.get():
        return
    if signature == last_submit_signature:
        return
    if not _submit_target_is_valid(action):
        return

    target = action["submit_target"]
    window_hidden = False
    try:
        width, height = pyautogui.size()
        x, y = int(target["x"]), int(target["y"])
        if not (0 <= x < width and 0 <= y < height):
            status_var.set("The detected Submit button is outside the screen. Please submit manually.")
            return
        root.attributes("-topmost", False)
        root.withdraw()
        window_hidden = True
        time.sleep(0.25)
        if escape_event.is_set() or automation_stopped or closing:
            return
        pyautogui.click(x, y)
        time.sleep(0.35)
        last_submit_signature = signature
        status_var.set("Clicked the detected Submit/Check button without retyping the answer. Confirm Acellus accepted it.")
    except Exception as error:
        status_var.set("Could not click the detected Submit button: " + str(error))
    finally:
        if window_hidden and not closing:
            try:
                root.deiconify()
                root.attributes("-topmost", True)
            except Exception:
                pass


# ==========================================
# MANUAL APPROVAL
# ==========================================

def approve_and_apply():

    if not pending_action:
        return

    action = pending_action

    if action["type"] == "essay_entry":
        return

    if not messagebox.askyesno(
        "Approve Action",
        "Apply the suggested answer action?\n\n"
        "For multi-blank questions, this fills each detected field in order.\n"
        "Check the preview and make sure Acellus is showing the same question.\n\n"
        "If AUTO SUBMIT is enabled and a clear Submit/Check/Accept button was detected, it may click that button after typing. Otherwise, nothing will be submitted."
    ):
        return

    if apply_action(action):
        if last_apply_submit_status == "clicked":
            status_var.set("Action applied and detected Submit/Check button clicked. Confirm Acellus accepted it.")
        elif last_apply_submit_status == "not_detected":
            status_var.set("Answer entered once, but Submit was not confidently detected. Please submit manually.")
        elif last_apply_submit_status == "disabled":
            status_var.set("Answer entered once. Auto-submit is off; please submit manually.")
        else:
            status_var.set("Action applied once. Check the Acellus page.")
        apply_button.config(state="disabled")


# ==========================================
# MANUAL ESSAY TYPING (NO CLIPBOARD)
# ==========================================

def type_essay_manually(auto=False):
    """Click Gemini's detected essay editor and type without clipboard use.

    auto=True is used only after Auto Scan has confidently detected the editor.
    """
    global essay_typing_active, essay_typing_text, essay_typing_target

    if essay_typing_active:
        if not auto:
            messagebox.showinfo("Essay Typing", "Essay typing is already in progress.")
        return

    if auto and (not auto_click_var.get() or escape_event.is_set() or automation_stopped or closing):
        return

    text = essay_box.get("1.0", "end-1c").strip()
    if not text:
        messagebox.showinfo("No Essay", "Generate or enter an essay first.")
        return

    action = pending_action if isinstance(pending_action, dict) else None
    if not action or action.get("type") != "essay_entry":
        messagebox.showwarning(
            "Writing Area Not Detected",
            "Gemini did not identify a writing editor for this assignment.\n\n"
            "Scan the assignment again and make sure the Acellus writing editor is visible."
        )
        return

    try:
        confidence = float(action.get("confidence", 0))
        target_x = int(action["x"])
        target_y = int(action["y"])
        screen_width, screen_height = pyautogui.size()
    except (KeyError, TypeError, ValueError, OSError) as error:
        messagebox.showerror("Essay Typing", "The detected writing target is invalid: " + str(error))
        return

    if confidence < AUTO_CONFIDENCE:
        messagebox.showwarning(
            "Low Target Confidence",
            f"The writing-area detection confidence is {confidence:.0%}.\n"
            f"At least {AUTO_CONFIDENCE:.0%} is required before automatic clicking.\n\n"
            "Scan again with the writing editor fully visible."
        )
        return

    # Do not overwrite an essay or type into an editor whose existing contents
    # could not be read reliably. The scan must explicitly confirm the editor is empty.
    existing_essay_text = action.get("current_input_text")
    try:
        existing_essay_confidence = float(action.get("current_input_confidence", 0))
    except (TypeError, ValueError):
        existing_essay_confidence = 0.0

    if not isinstance(existing_essay_text, str) or existing_essay_confidence < 0.98:
        message = (
            "I couldn't confidently check whether the essay editor already contains text.\n\n"
            "Nothing was typed so existing work is not overwritten. Scan again with the full "
            "writing editor visible."
        )
        _idk_debug_log(
            "Essay editor inspection: contents unreadable or confidence below 0.98; "
            f"confidence={existing_essay_confidence:.3f}; typing and Done click skipped."
        )
        if auto:
            status_var.set("Essay editor contents could not be verified — skipped typing and Done click to protect existing work.")
        else:
            messagebox.showwarning("Essay Editor Not Verified", message)
        return

    if existing_essay_text.strip():
        _idk_debug_log(
            "Essay editor inspection: existing text detected with "
            f"confidence={existing_essay_confidence:.3f}; typing skipped."
        )
        if auto:
            status_var.set("Essay box already has text — leaving it unchanged and checking for Done...")
            # Do not click into or modify the existing essay. Reuse the detected
            # completion-button target from this same scan and run only that step.
            _finish_manual_essay_typing(True, already_filled=True)
        else:
            messagebox.showinfo(
                "Essay Box Already Has Text",
                "The Acellus essay box already contains text.\n\n"
                "I left it unchanged and will only click a clearly detected Done button."
            )
            _finish_manual_essay_typing(True, already_filled=True)
        return

    if not (0 <= target_x < screen_width and 0 <= target_y < screen_height):
        messagebox.showerror("Essay Typing", "The detected writing-area coordinates are outside the screen.")
        return

    if not auto:
        approved = messagebox.askokcancel(
            "Automatically Type Essay",
            "IDK THING will minimize, click Gemini's detected writing-editor location, "
            "and type the essay character by character.\n\n"
            f"Detected target: ({target_x}, {target_y})\n"
            f"Detection confidence: {confidence:.0%}\n\n"
            "No clipboard paste will be used. Review the essay and make sure the correct "
            "Acellus assignment is open before continuing.\n\n"
            "If AUTO SUBMIT / CHECK / ACCEPT is enabled, it will only click a clearly "
            "identified Submit/Check/Accept button at 98% confidence after typing.\n\n"
            "Press ESC at any time to stop typing."
        )
        if not approved:
            return

    try:
        essay_typing_text = text.replace("\r\n", "\n").replace("\r", "\n")
        essay_typing_target = {"x": target_x, "y": target_y}
        essay_typing_active = True
        escape_event.clear()
        root.attributes("-topmost", False)
        root.iconify()
        status_var.set("Opening detected Acellus writing area and typing essay...")
        root.after(650, _auto_click_and_type_essay)
    except Exception as error:
        essay_typing_active = False
        essay_typing_text = ""
        essay_typing_target = None
        try:
            root.deiconify()
            root.attributes("-topmost", True)
        except Exception:
            pass
        messagebox.showerror("Essay Typing", str(error))


def _auto_click_and_type_essay():
    """Click the detected editor and start keyboard typing; this does not use paste."""
    if closing or not essay_typing_active:
        return

    target = essay_typing_target if isinstance(essay_typing_target, dict) else None
    if not target:
        _finish_manual_essay_typing(False, "The detected writing target was lost.")
        return

    try:
        if escape_event.is_set() or automation_stopped:
            _finish_manual_essay_typing(False, "Typing was cancelled before it started.")
            return
        screen_width, screen_height = pyautogui.size()
        x, y = int(target["x"]), int(target["y"])
        if not (0 <= x < screen_width and 0 <= y < screen_height):
            raise ValueError("The detected writing-area coordinates are outside the screen.")
        pyautogui.click(x, y)
        time.sleep(0.35)
        _type_essay_into_focused_editor()
    except Exception as error:
        _finish_manual_essay_typing(False, str(error))


def _start_essay_click_listener():
    global essay_click_listener
    if closing or not essay_typing_active:
        return
    try:
        essay_click_listener = mouse.Listener(on_click=_essay_manual_click_callback)
        essay_click_listener.daemon = True
        essay_click_listener.start()
    except Exception as error:
        _finish_manual_essay_typing(False, "Could not start the mouse listener: " + str(error))


def _essay_manual_click_callback(x, y, button, pressed):
    """Use the user's first left-click as the Acellus insertion-point choice."""
    if pressed and button == mouse.Button.left:
        try:
            root.after(0, _essay_manual_target_selected)
        except Exception:
            pass
        return False
    return None


def _essay_manual_target_selected():
    if closing or not essay_typing_active:
        return
    # Give the browser/editor a moment to place its caret after the user's click.
    status_var.set("Writing area selected — typing essay...")
    root.after(300, _type_essay_into_focused_editor)


def _type_essay_into_focused_editor():
    """Send keyboard events, mapping newlines to Enter; never paste text."""
    if closing or not essay_typing_active:
        return

    text = essay_typing_text
    typed_ok = True
    error_message = None
    controller = keyboard.Controller()

    try:
        for character in text:
            if escape_event.is_set() or closing:
                typed_ok = False
                break

            if character == "\n":
                controller.press(keyboard.Key.enter)
                controller.release(keyboard.Key.enter)
            elif character == "\t":
                controller.press(keyboard.Key.tab)
                controller.release(keyboard.Key.tab)
            else:
                # Controller.type sends keyboard text events, not clipboard data.
                controller.type(character)

            time.sleep(0.025)
    except Exception as error:
        typed_ok = False
        error_message = str(error)

    _finish_manual_essay_typing(typed_ok, error_message)


def _finish_manual_essay_typing(typed_ok, error_message=None, already_filled=False):
    """Finish essay entry, or click Done for a verified essay already in the editor."""
    global essay_typing_active, essay_typing_text, essay_click_listener, essay_typing_target

    listener = essay_click_listener
    essay_click_listener = None
    if listener is not None:
        try:
            listener.stop()
        except Exception:
            pass

    essay_typing_active = False
    essay_typing_text = ""
    essay_typing_target = None
    essay_was_submitted = False
    submit_note = ""

    # Keep Acellus focused while typing and while clicking its detected submit button.
    # Never submit after Escape, a typing error, or an emergency stop.
    if (
        typed_ok
        and not escape_event.is_set()
        and not automation_stopped
        and not closing
        and auto_submit_var.get()
        and not already_filled
    ):
        action = pending_action if isinstance(pending_action, dict) else None
        target = action.get("submit_target") if action else None
        try:
            confidence = float(action.get("confidence", 0)) if action else 0.0
        except (TypeError, ValueError):
            confidence = 0.0

        valid_target = (
            isinstance(action, dict)
            and action.get("type") == "essay_entry"
            and isinstance(target, dict)
            and _is_clear_submit_label(target.get("label"))
            and isinstance(target.get("x"), (int, float))
            and isinstance(target.get("y"), (int, float))
            and confidence >= AUTO_SUBMIT_CONFIDENCE
        )

        if valid_target:
            try:
                screen_width, screen_height = pyautogui.size()
                submit_x = int(target["x"])
                submit_y = int(target["y"])
                if not (0 <= submit_x < screen_width and 0 <= submit_y < screen_height):
                    raise ValueError("The detected submit button coordinates are outside the screen.")

                time.sleep(ESSAY_AUTO_SUBMIT_DELAY_SECONDS)
                if not escape_event.is_set() and not automation_stopped and not closing:
                    pyautogui.click(submit_x, submit_y)
                    time.sleep(0.25)
                    essay_was_submitted = True
            except Exception as submit_error:
                submit_note = " Auto-submit was skipped: " + str(submit_error)
        else:
            submit_note = (
                " Auto-submit was not performed because a clearly labeled Submit/Check/Accept "
                "button was not detected at 98% confidence."
            )

    # If the page exposes a separate Continue or Done button, click its detected center
    # after the essay has been typed. Only use an exact approved label and the
    # same high-confidence screen analysis; never infer a location.
    if (
        typed_ok
        and not essay_was_submitted
        and not escape_event.is_set()
        and not automation_stopped
        and not closing
    ):
        action = pending_action if isinstance(pending_action, dict) else None
        target = action.get("continue_target") if action else None
        try:
            confidence = float(action.get("confidence", 0)) if action else 0.0
        except (TypeError, ValueError):
            confidence = 0.0

        valid_continue_target = (
            isinstance(action, dict)
            and action.get("type") == "essay_entry"
            and isinstance(target, dict)
            and _is_clear_continue_label(target.get("label"))
            and isinstance(target.get("x"), (int, float))
            and isinstance(target.get("y"), (int, float))
            and float(target.get("confidence", 0)) >= DONE_BUTTON_CONFIDENCE
        )
        if valid_continue_target:
            try:
                screen_width, screen_height = pyautogui.size()
                continue_x = int(target["x"])
                continue_y = int(target["y"])
                if not (0 <= continue_x < screen_width and 0 <= continue_y < screen_height):
                    raise ValueError("The detected Continue button coordinates are outside the screen.")
                time.sleep(0.5)
                if not escape_event.is_set() and not automation_stopped and not closing:
                    _idk_debug_log(
                        f"Essay completion action: clicking detected {target.get('label')!r} "
                        f"button at ({continue_x}, {continue_y}); "
                        f"button_confidence={float(target.get('confidence', 0)):.3f}; "
                        f"essay_already_filled={already_filled}."
                    )
                    pyautogui.click(continue_x, continue_y)
                    time.sleep(0.25)
                    submit_note += " The detected Continue/Done button was clicked."
            except Exception as continue_error:
                submit_note += " Continue/Done was skipped: " + str(continue_error)

    if not closing:
        try:
            root.deiconify()
            root.attributes("-topmost", True)
        except Exception:
            pass

        if error_message:
            status_var.set("Essay typing stopped because of an error: " + error_message)
            messagebox.showerror("Essay Typing", error_message)
        elif typed_ok and not escape_event.is_set():
            if essay_was_submitted:
                status_var.set("Essay typed and the detected Submit/Check/Accept button was clicked." + submit_note)
            elif "Continue/Done button was clicked" in submit_note:
                if already_filled:
                    status_var.set("Existing essay left unchanged; detected Continue/Done button clicked." + submit_note)
                else:
                    status_var.set("Essay typed and the detected Continue/Done button was clicked." + submit_note)
            elif already_filled:
                status_var.set("Existing essay left unchanged. No clear Done button was detected; nothing was clicked." + submit_note)
            else:
                status_var.set("Essay typed into Acellus. Review it and save/submit it yourself." + submit_note)
        else:
            status_var.set("Essay typing stopped. Review the text already entered in Acellus.")


# ==========================================
# COPY SHORT ANSWER
# ==========================================

def copy_answer():

    if not last_answer:

        messagebox.showinfo(
            "No Answer",
            "Scan a question first."
        )

        return

    root.clipboard_clear()

    root.clipboard_append(
        last_answer
    )

    root.update()

    status_var.set(
        "Answer copied!"
    )


# ==========================================
# AUTOMATIC SCANNING
# ==========================================

def auto_scan_tick():

    if closing:
        return

    if not acellus_app_is_running:
        if auto_scan_var.get():
            status_var.set("Waiting for the Acellus app to open before scanning...")
    elif video_scan_lock:
        # Video playback was detected; remain idle until the user manually
        # checks AUTO SCAN again. Do not restart scans from this timer.
        pass
    elif essay_typing_active:
        status_var.set("Essay typing is in progress — auto-scan is paused to prevent duplicate actions.")
    elif auto_scan_var.get():

        if busy:

            status_var.set(
                "Scan still running..."
            )

        elif not api_entry.get().strip():

            status_var.set(
                "Enter your Gemini API key to start auto-scan."
            )

        else:

            if client is None:

                if connect_gemini(show_dialog=False):
                    scan_question()

            else:

                scan_question()

    root.after(
        AUTO_SCAN_INTERVAL_MS,
        auto_scan_tick
    )


# ==========================================
# EMERGENCY STOP (ESCAPE)
# ==========================================

def emergency_stop():
    """Latch a global stop and cancel every active automation path."""
    global automation_stopped
    global video_scan_lock, video_resume_monitor_active
    global video_resume_monitor_inflight, video_resume_should_enable_auto_scan
    global video_motion_seen_while_locked, video_last_motion_at
    global video_lock_reason, video_monitor_window_minimized
    global essay_click_listener

    # Set both stop signals. Workers that check either signal will stop at
    # their next cancellation checkpoint; actions already sent cannot be undone.
    automation_stopped = True
    escape_event.set()
    acellus_login_cancel_event.set()

    # Disable every automation switch, including the independent Acellus
    # login watcher (which is not controlled by Auto Scan).
    for variable_name in (
        "auto_scan_var",
        "auto_click_var",
        "auto_submit_var",
        "acellus_auto_login_var",
    ):
        variable = globals().get(variable_name)
        if variable is not None:
            try:
                variable.set(False)
            except Exception:
                pass

    # Prevent the video monitor from re-enabling Auto Scan after the stop.
    video_scan_lock = False
    video_resume_monitor_active = False
    video_resume_monitor_inflight = False
    video_resume_should_enable_auto_scan = False
    video_motion_seen_while_locked = False
    video_last_motion_at = None
    video_lock_reason = None

    # Stop the mouse listener used by manual essay typing. The shared Escape
    # event interrupts the typing loop and prevents its optional submit step.
    listener = essay_click_listener
    essay_click_listener = None
    if listener is not None:
        try:
            listener.stop()
        except Exception:
            pass

    # If the video monitor had hidden the app, make the control window visible.
    if video_monitor_window_minimized and not closing:
        video_monitor_window_minimized = False
        try:
            root.deiconify()
            root.attributes("-topmost", True)
        except Exception:
            pass

    try:
        status_var.set(
            "EMERGENCY STOP active — Auto Scan, Auto Login, and pending automation cancelled. "
            "Press the Auto Scan toggle to resume."
        )
    except Exception:
        pass


def resume_automation():
    global automation_stopped
    automation_stopped = False
    escape_event.clear()


def on_auto_scan_toggle():
    """Handle a real user click; checking manually cancels the resume monitor."""
    global video_scan_lock, video_resume_monitor_active
    global video_resume_should_enable_auto_scan, video_motion_seen_while_locked
    global video_last_motion_at, video_lock_reason
    resume_automation()
    if bool(auto_scan_var.get()):
        video_scan_lock = False
        video_resume_monitor_active = False
        video_resume_should_enable_auto_scan = False
        video_motion_seen_while_locked = False
        video_last_motion_at = None
        video_lock_reason = None
        status_var.set("Auto Scan enabled manually.")
    elif video_scan_lock:
        status_var.set("Video detected — Auto Scan remains off while playback is monitored.")


def on_video_auto_control_toggle():
    """Enable/disable automatic video-based Auto Scan pause and resume."""
    global video_auto_control_enabled, video_scan_lock
    global video_resume_monitor_active, video_resume_monitor_inflight
    global video_resume_should_enable_auto_scan, video_motion_seen_while_locked
    global video_last_motion_at, video_lock_reason
    global video_motion_detection_streak, no_question_detection_streak
    global video_monitor_window_minimized

    video_auto_control_enabled = bool(video_auto_control_var.get())

    if video_auto_control_enabled:
        status_var.set("Automatic video pause/resume enabled.")
        return

    # Cancel any active video lock. Restore Auto Scan only if it was enabled
    # before the video lock began, and do not override the emergency stop.
    should_restore_auto_scan = video_resume_should_enable_auto_scan and not automation_stopped
    if video_monitor_window_minimized:
        video_monitor_window_minimized = False
        try:
            root.deiconify()
            root.attributes("-topmost", True)
        except Exception:
            pass
    video_scan_lock = False
    video_resume_monitor_active = False
    video_resume_monitor_inflight = False
    video_resume_should_enable_auto_scan = False
    video_motion_seen_while_locked = False
    video_last_motion_at = None
    video_lock_reason = None
    video_motion_detection_streak = 0
    no_question_detection_streak = 0

    if should_restore_auto_scan:
        auto_scan_var.set(True)
        try:
            auto_scan_checkbox.select()
            auto_scan_checkbox.update_idletasks()
        except Exception:
            pass
        status_var.set("Automatic video pause/resume disabled. Auto Scan restored.")
        root.after(400, auto_scan_tick)
    else:
        status_var.set("Automatic video pause/resume disabled. Auto Scan was left unchanged.")


def on_global_key_press(key):
    if key == keyboard.Key.esc:
        escape_event.set()
        if not closing:
            try:
                root.after(0, emergency_stop)
            except Exception:
                pass


def type_text_interruptibly(value, interval=0.025):
    for character in str(value):
        if escape_event.is_set() or closing:
            return False
        pyautogui.write(character, interval=0)
        time.sleep(interval)
    return not escape_event.is_set()


# ==========================================
# CLOSE APPLICATION
# ==========================================

def close_app():

    global closing, video_resume_monitor_active, video_resume_monitor_inflight

    if closing:
        return
    closing = True

    # Closing IDK THING also closes the native Acellus desktop app.
    # Credentials remain untouched in this Windows user's Credential Manager.
    if sys.platform == "win32":
        try:
            if _acellus_process_is_running():
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = subprocess.SW_HIDE
                # First ask Windows to close Acellus normally so it can finish
                # its own shutdown. Force-stop only if it remains open.
                subprocess.run(
                    ["taskkill.exe", "/IM", ACELLUS_EXECUTABLE_NAME, "/T"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    startupinfo=startupinfo,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=8,
                    check=False,
                )
                for _ in range(10):
                    time.sleep(0.3)
                    if not _acellus_process_is_running():
                        break
                if _acellus_process_is_running():
                    subprocess.run(
                        ["taskkill.exe", "/IM", ACELLUS_EXECUTABLE_NAME, "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        startupinfo=startupinfo,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        timeout=8,
                        check=False,
                    )
                _idk_debug_log("IDK THING is closing; requested shutdown of the native Acellus app.")
        except Exception as error:
            _idk_log_exception("Could not close the native Acellus app", error)
    try:
        _close_debug_console()
    except Exception:
        pass
    video_resume_monitor_active = False
    video_resume_monitor_inflight = False
    rpc_stop_event.set()
    try:
        if background_animation_job is not None:
            root.after_cancel(background_animation_job)
    except Exception:
        pass

    try:
        if rpc_client is not None:
            rpc_client.clear()
            rpc_client.close()
    except Exception:
        pass

    try:
        if escape_listener is not None:
            escape_listener.stop()
    except Exception:
        pass

    try:
        if essay_click_listener is not None:
            essay_click_listener.stop()
    except Exception:
        pass

    try:
        api_entry.delete(
            0,
            tk.END
        )
    except Exception:
        pass

    root.destroy()


# ==========================================
# GUI HEADER
# ==========================================



# ==========================================
# THEME COLOR SETTINGS
# ==========================================

accent_color_var = tk.IntVar(value=SAVED_HUE)
second_color_var = tk.IntVar(value=SAVED_HUE_2)
theme_mode_var = tk.StringVar(value=SAVED_THEME_MODE)
rgb_cycle_job = None
rgb_cycle_hue = SAVED_HUE
accent_preview = None
accent_value_label = None
first_color_hex_var = tk.StringVar(value=SAVED_COLOR_1)
second_color_hex_var = tk.StringVar(value=SAVED_COLOR_2)
first_color_button = None
second_color_button = None
button_opacity_var = tk.IntVar(value=100)
_opacity_original_colors = {}

# Keep track of the current palette so every widget can be recolored live.
current_palette = dict(_INITIAL_PALETTE)

def save_theme_color(hue):
    try:
        temporary_file = THEME_FILE + ".tmp"
        try:
            with open(THEME_FILE, "r", encoding="utf-8") as theme_file:
                settings_data = json.load(theme_file)
        except Exception:
            settings_data = {}
        settings_data["hue"] = int(hue) % 360
        settings_data["hue_2"] = int(second_color_var.get()) if "second_color_var" in globals() else SAVED_HUE_2
        settings_data["mode"] = theme_mode_var.get() if "theme_mode_var" in globals() else SAVED_THEME_MODE
        settings_data["color_1"] = first_color_hex_var.get() if "first_color_hex_var" in globals() else SAVED_COLOR_1
        settings_data["color_2"] = second_color_hex_var.get() if "second_color_hex_var" in globals() else SAVED_COLOR_2
        settings_data["button_opacity"] = int(button_opacity_var.get()) if "button_opacity_var" in globals() else SAVED_BUTTON_OPACITY
        settings_data["background_brightness"] = int(background_brightness_var.get()) if "background_brightness_var" in globals() else SAVED_BG_BRIGHTNESS
        settings_data["background"] = background_path if "background_path" in globals() else SAVED_BACKGROUND
        settings_data["acellus_auto_login_enabled"] = bool(acellus_auto_login_var.get()) if "acellus_auto_login_var" in globals() else SAVED_AUTO_LOGIN
        with open(temporary_file, "w", encoding="utf-8") as theme_file:
            json.dump(settings_data, theme_file, indent=2)
        os.replace(temporary_file, THEME_FILE)
    except Exception as error:
        # A theme still applies for this session if saving is unavailable.
        print("Could not save theme color:", error)

def apply_accent_color(value=None, save=True):
    global BG, PANEL, FIELD, PURPLE

    hue = int(float(accent_color_var.get() if value is None else value)) % 360
    mode = theme_mode_var.get() if "theme_mode_var" in globals() else "Single color"
    hue_2 = second_color_var.get() if "second_color_var" in globals() else SAVED_HUE_2
    new_palette = palette_for_hue(
        hue, hue_2, mode,
        first_color_hex_var.get(), second_color_hex_var.get()
    )
    old_palette = dict(current_palette)
    old_active = getattr(apply_accent_color, "active_color", current_palette.get("ACTIVE", BASE_ACTIVE_PURPLE))

    BG = new_palette["BG"]
    PANEL = new_palette["PANEL"]
    FIELD = new_palette["FIELD"]
    PURPLE = new_palette["PURPLE"]
    new_active = new_palette["ACTIVE"]
    apply_accent_color.active_color = new_active

    # Restore pre-opacity surface colors before applying a new theme palette.
    try:
        for (widget, option), original in list(_opacity_original_colors.items()):
            if widget.winfo_exists():
                widget.configure(**{option: original})
    except Exception:
        pass
    _opacity_original_colors.clear()

    # Recolor every existing widget whose background/foreground uses one
    # of the app's theme colors. This includes the main window and all tabs.
    replacements = {
        old_palette["BG"].lower(): BG,
        old_palette["PANEL"].lower(): PANEL,
        old_palette["FIELD"].lower(): FIELD,
        old_palette["PURPLE"].lower(): PURPLE,
        old_active.lower(): new_active,
        BASE_PURPLE.lower(): PURPLE,
        BASE_ACTIVE_PURPLE.lower(): new_active,
    }

    def recolor(widget):
        for option in ("bg", "background", "fg", "foreground", "activebackground"):
            try:
                current = str(widget.cget(option)).lower()
                if current in replacements:
                    widget.configure(**{option: replacements[current]})
            except Exception:
                pass
        try:
            for child in widget.winfo_children():
                recolor(child)
        except Exception:
            pass

    recolor(root)
    root.configure(bg=BG)
    edge_border.configure(
        bg=BG,
        highlightbackground=PURPLE,
        highlightcolor=PURPLE
    )
    style.configure("IDK.TNotebook", background=BG)
    style.configure("IDK.TNotebook.Tab", background=PANEL, foreground=WHITE)
    style.map(
        "IDK.TNotebook.Tab",
        background=[("selected", PURPLE)],
        foreground=[("selected", "white")]
    )
    try:
        accent_slider.configure(bg=PANEL, troughcolor=FIELD, activebackground=PURPLE)
        color_panel.configure(bg=PANEL)
        color_preview_row.configure(bg=PANEL)
    except Exception:
        pass
    if accent_preview is not None:
        accent_preview.configure(bg=PURPLE)
    if accent_value_label is not None:
        accent_value_label.configure(text=PURPLE.upper(), bg=PANEL)
    try:
        accent_slider.configure(activebackground=PURPLE, troughcolor=FIELD)
        second_color_slider.configure(activebackground=PURPLE, troughcolor=FIELD)
    except Exception:
        pass
    if first_color_button is not None:
        first_color_button.configure(bg=first_color_hex_var.get(), activebackground=first_color_hex_var.get())
    if second_color_button is not None:
        second_color_button.configure(bg=second_color_hex_var.get(), activebackground=second_color_hex_var.get())

    current_palette.update(new_palette)
    try:
        if "button_opacity_var" in globals() and int(button_opacity_var.get()) < 100:
            apply_button_opacity(button_opacity_var.get(), save=False)
    except Exception:
        pass
    if save:
        save_theme_color(hue)

def apply_button_opacity(value=None, save=True):
    """Blend control surfaces toward the app background.

    Tkinter child widgets do not support true per-widget alpha transparency.
    Large panels are kept frameless by sharing the tab background color; this
    slider blends the remaining control surfaces toward that same color.
    """
    try:
        amount = int(float(button_opacity_var.get() if value is None else value))
        amount = max(0, min(100, amount))
        button_opacity_var.set(amount)
        strength = amount / 100.0

        def blend_to_background(color):
            color = str(color)
            if not (color.startswith("#") and len(color) == 7):
                return color
            try:
                src = tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))
                dst = tuple(int(BG[i:i + 2], 16) for i in (1, 3, 5))
                mixed = tuple(round(d + (a - d) * strength) for a, d in zip(src, dst))
                return "#" + "".join(f"{channel:02x}" for channel in mixed)
            except Exception:
                return color

        # Include labels and text controls as well as frames/buttons. This is
        # what removes the leftover solid rectangles around nested controls.
        surface_types = (
            tk.Frame, tk.LabelFrame, tk.Button, tk.Menubutton,
            tk.Checkbutton, tk.Label, tk.Entry, tk.Text, tk.Scale,
        )
        surface_options = ("bg", "background", "activebackground", "selectcolor", "highlightbackground")

        def visit(widget):
            try:
                if isinstance(widget, surface_types):
                    for option in surface_options:
                        try:
                            current = widget.cget(option)
                            key = (widget, option)
                            if key not in _opacity_original_colors:
                                # Cache every real color surface, including custom
                                # red/blue buttons, so the slider affects all controls.
                                if str(current).startswith("#") and len(str(current)) == 7:
                                    _opacity_original_colors[key] = current
                            original = _opacity_original_colors.get(key)
                            if original is not None:
                                widget.configure(**{option: blend_to_background(original)})
                        except Exception:
                            pass
                for child in widget.winfo_children():
                    visit(child)
            except Exception:
                pass

        visit(root)
        if save:
            save_theme_color(accent_color_var.get())
    except Exception as error:
        print("Could not update control opacity:", error)


def button_opacity_changed(value=None):
    apply_button_opacity(value, save=True)


def reset_accent_color():
    accent_color_var.set(DEFAULT_HUE)
    second_color_var.set(320)
    first_color_hex_var.set("#3978f6")
    second_color_hex_var.set("#a855f7")
    theme_mode_var.set("Single color")
    apply_accent_color(DEFAULT_HUE)
    update_rgb_cycle()

def update_rgb_cycle(*_):
    global rgb_cycle_job, rgb_cycle_hue
    if rgb_cycle_job is not None:
        try:
            root.after_cancel(rgb_cycle_job)
        except Exception:
            pass
        rgb_cycle_job = None
    apply_accent_color(accent_color_var.get(), save=True)
    if theme_mode_var.get() == "RGB cycle":
        def tick():
            global rgb_cycle_hue, rgb_cycle_job
            if closing or theme_mode_var.get() != "RGB cycle":
                rgb_cycle_job = None
                return
            rgb_cycle_hue = (rgb_cycle_hue + 2) % 360
            accent_color_var.set(rgb_cycle_hue)
            apply_accent_color(rgb_cycle_hue, save=False)
            rgb_cycle_job = root.after(90, tick)
        rgb_cycle_hue = accent_color_var.get()
        rgb_cycle_job = root.after(90, tick)


def color_controls_changed(value=None):
    update_rgb_cycle()

def choose_theme_color(which):
    if which == "first":
        current = first_color_hex_var.get()
        result = colorchooser.askcolor(color=current, title="Choose first theme color", parent=root)
        if result and result[1]:
            first_color_hex_var.set(result[1].lower())
    else:
        current = second_color_hex_var.get()
        result = colorchooser.askcolor(color=current, title="Choose second theme color", parent=root)
        if result and result[1]:
            second_color_hex_var.set(result[1].lower())
    update_rgb_cycle()

color_panel = tk.Frame(settings_content, bg=PANEL, padx=12, pady=9)
color_panel.pack(fill="x", padx=12, pady=(2, 7))

tk.Label(
    color_panel, text="THEME COLOR", bg=PANEL, fg=WHITE,
    font=("Segoe UI", 10, "bold")
).pack(anchor="w")

tk.Label(
    color_panel, text="Move the slider to change the app's accent and background colors.",
    bg=PANEL, fg=MUTED, font=("Segoe UI", 9)
).pack(anchor="w", pady=(2, 5))

tk.Label(color_panel, text="COLOR MODE", bg=PANEL, fg=MUTED,
         font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(3, 1))
theme_mode_menu = tk.OptionMenu(
    color_panel, theme_mode_var, "Single color", "Two-color mix", "RGB cycle",
    "Ocean", "Sunset", "Neon", command=update_rgb_cycle
)
theme_mode_menu.configure(bg=FIELD, fg=WHITE, activebackground=PURPLE,
                           activeforeground="white", relief="flat", bd=0,
                           highlightthickness=0)
theme_mode_menu["menu"].configure(bg=FIELD, fg=WHITE, activebackground=PURPLE,
                                  activeforeground="white")
theme_mode_menu.pack(fill="x", pady=(0, 5))

color_preview_row = tk.Frame(color_panel, bg=PANEL)
color_preview_row.pack(fill="x")

accent_preview = tk.Label(color_preview_row, text="   ", bg=PURPLE, width=4, relief="flat")
accent_preview.pack(side="left", padx=(0, 8))

accent_value_label = tk.Label(
    color_preview_row, text=PURPLE.upper(), bg=PANEL, fg=WHITE,
    font=("Consolas", 9, "bold")
)
accent_value_label.pack(side="left")

tk.Button(
    color_preview_row, text="RESET", command=reset_accent_color,
    bg=FIELD, fg=WHITE, activebackground=FIELD, relief="flat",
    padx=10, pady=3
).pack(side="right")

accent_slider = tk.Scale(
    color_panel, from_=0, to=359, orient="horizontal",
    variable=accent_color_var, command=lambda value: color_controls_changed(value),
    bg=PANEL, fg=WHITE, troughcolor=FIELD,
    activebackground=PURPLE, highlightthickness=0,
    showvalue=False, resolution=1, bd=0
)
accent_slider.pack(fill="x", pady=(3, 0))

tk.Label(color_panel, text="SECOND COLOR (FOR TWO-COLOR MIX)",
         bg=PANEL, fg=MUTED, font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(7, 0))
second_color_slider = tk.Scale(
    color_panel, from_=0, to=359, orient="horizontal", variable=second_color_var,
    command=lambda value: color_controls_changed(), bg=PANEL, fg=WHITE,
    troughcolor=FIELD, activebackground=PURPLE, highlightthickness=0,
    showvalue=False, resolution=1, bd=0
)
second_color_slider.pack(fill="x", pady=(0, 2))

custom_color_row = tk.Frame(color_panel, bg=PANEL)
custom_color_row.pack(fill="x", pady=(5, 2))
first_color_button = tk.Button(
    custom_color_row, text="PICK FIRST COLOR", command=lambda: choose_theme_color("first"),
    bg=first_color_hex_var.get(), fg="white", activebackground=first_color_hex_var.get(),
    relief="flat", padx=10, pady=6
)
first_color_button.pack(side="left", fill="x", expand=True, padx=(0, 4))
second_color_button = tk.Button(
    custom_color_row, text="PICK SECOND COLOR", command=lambda: choose_theme_color("second"),
    bg=second_color_hex_var.get(), fg="white", activebackground=second_color_hex_var.get(),
    relief="flat", padx=10, pady=6
)
second_color_button.pack(side="left", fill="x", expand=True, padx=(4, 0))

# Global button transparency setting.
button_opacity_heading = tk.Label(
    color_panel, text="CONTROL BACKGROUND BLEND", bg=PANEL, fg=MUTED,
    font=("Segoe UI", 8, "bold")
)
button_opacity_heading.pack(anchor="w", pady=(9, 0))
button_opacity_value = tk.Label(
    color_panel, text="100% opaque", bg=PANEL, fg=WHITE,
    font=("Segoe UI", 8)
)
button_opacity_value.pack(anchor="w", pady=(1, 0))

def update_button_opacity_label(value):
    amount = max(0, min(100, int(float(value))))
    button_opacity_value.configure(text=f"{amount}% opaque")
    button_opacity_changed(amount)

button_opacity_slider = tk.Scale(
    color_panel, from_=0, to=100, orient="horizontal",
    variable=button_opacity_var, command=update_button_opacity_label,
    bg=PANEL, fg=WHITE, troughcolor=FIELD, activebackground=PURPLE,
    highlightthickness=0, showvalue=False, resolution=1, bd=0
)
button_opacity_slider.pack(fill="x", pady=(0, 3))

background_controls = tk.Frame(color_panel, bg=PANEL)
background_controls.pack(fill="x", pady=(10, 2))

# Brightness control for the selected image/GIF wallpaper.
background_brightness_var = tk.IntVar(value=SAVED_BG_BRIGHTNESS)

background_brightness_render_job = None
background_brightness_save_job = None

def apply_background_brightness(value=None):
    global background_brightness_render_job, background_brightness_save_job
    try:
        if background_brightness_render_job is not None:
            root.after_cancel(background_brightness_render_job)
        if background_brightness_save_job is not None:
            root.after_cancel(background_brightness_save_job)
        # Only redraw after the slider pauses, avoiding dozens of expensive
        # image conversions while the thumb is being dragged.
        if background_frames:
            background_brightness_render_job = root.after(
                90, _render_background_frame, background_frame_index
            )
        # Persist once after the user finishes adjusting the slider.
        background_brightness_save_job = root.after(
            450, save_theme_color, accent_color_var.get()
        )
    except Exception as error:
        print("Could not update background brightness:", error)

background_brightness_row = tk.Frame(background_controls, bg=PANEL)
background_brightness_row.pack(fill="x", pady=(7, 2))

tk.Label(
    background_brightness_row, text="BACKGROUND BRIGHTNESS",
    bg=PANEL, fg=WHITE, font=("Segoe UI", 9, "bold")
).pack(side="left")

background_brightness_value = tk.Label(
    background_brightness_row, text=f"{SAVED_BG_BRIGHTNESS}%",
    bg=PANEL, fg=MUTED, font=("Consolas", 9)
)
background_brightness_value.pack(side="right")

def update_background_brightness(value):
    amount = int(float(value))
    background_brightness_value.configure(text=f"{amount}%")
    apply_background_brightness(value)

background_brightness_slider = tk.Scale(
    background_controls, from_=15, to=100, orient="horizontal",
    variable=background_brightness_var, command=update_background_brightness,
    bg=PANEL, fg=WHITE, troughcolor=FIELD, activebackground=PURPLE,
    highlightthickness=0, showvalue=False, resolution=1, bd=0
)
background_brightness_slider.pack(fill="x", pady=(0, 3))

tk.Label(
    background_controls, text="BACKGROUND IMAGE / GIF", bg=PANEL, fg=WHITE,
    font=("Segoe UI", 9, "bold")
).pack(anchor="w")

background_button_row = tk.Frame(background_controls, bg=PANEL)
background_button_row.pack(fill="x", pady=(5, 2))

tk.Button(
    background_button_row, text="CHOOSE IMAGE / GIF", command=choose_background_image,
    bg=FIELD, fg=WHITE, activebackground=PURPLE, activeforeground=WHITE,
    relief="flat", padx=10, pady=5
).pack(side="left")

tk.Button(
    background_button_row, text="REMOVE BACKGROUND", command=lambda: set_background_image(""),
    bg=FIELD, fg=WHITE, activebackground=PURPLE, activeforeground=WHITE,
    relief="flat", padx=10, pady=5
).pack(side="left", padx=(7, 0))

background_url_var = tk.StringVar(value=background_path if is_background_url(background_path) else "")
background_url_row = tk.Frame(background_controls, bg=PANEL)
background_url_row.pack(fill="x", pady=(6, 2))
background_url_entry = tk.Entry(
    background_url_row, textvariable=background_url_var,
    bg=FIELD, fg=WHITE, insertbackground=WHITE, relief="flat"
)
background_url_entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 6))
tk.Button(
    background_url_row, text="LOAD URL", command=load_background_from_url,
    bg=FIELD, fg=WHITE, activebackground=PURPLE, activeforeground=WHITE,
    relief="flat", padx=10, pady=5
).pack(side="right")

background_status_var = tk.StringVar(value=("Background: " + (os.path.basename(urlsplit(background_path).path) if is_background_url(background_path) else os.path.basename(background_path))) if background_path else "Using the normal theme background.")
tk.Label(
    background_controls, textvariable=background_status_var, bg=PANEL, fg=MUTED,
    font=("Segoe UI", 8), anchor="w"
).pack(fill="x", pady=(2, 0))

# Restore the previously selected wallpaper after the Settings controls exist.
if background_path:
    if is_background_url(background_path):
        background_url_var.set(background_path)
        root.after(250, load_background_from_url)
    else:
        root.after(250, lambda saved_path=background_path: set_background_image(saved_path))

# ==========================================
# API KEY PANEL
# ==========================================

key_panel = tk.Frame(
    settings_content,
    bg=PANEL,
    padx=12,
    pady=8
)

key_panel.pack(
    fill="x",
    padx=12,
    pady=(2, 7)
)

tk.Label(
    key_panel,
    text="Gemini API Key",
    bg=PANEL,
    fg=WHITE,
    font=("Segoe UI", 10, "bold")
).pack(
    anchor="w"
)

key_row = tk.Frame(
    key_panel,
    bg=PANEL
)

key_row.pack(
    fill="x",
    pady=(5, 0)
)

api_entry = tk.Entry(
    key_row,
    show="*",
    bg=FIELD,
    fg=WHITE,
    insertbackground=WHITE,
    relief="flat",
    font=("Segoe UI", 10)
)

api_entry.pack(
    side="left",
    fill="x",
    expand=True,
    ipady=7,
    padx=(0, 6)
)

tk.Button(
    key_row,
    text="SAVE KEY",
    command=save_api_key,
    bg=PURPLE,
    fg="white",
    relief="flat",
    padx=10,
    pady=7
).pack(
    side="left",
    padx=(0, 5)
)

tk.Button(
    key_row,
    text="CONNECT",
    command=connect_gemini,
    bg="#39445e",
    fg="white",
    relief="flat",
    padx=10,
    pady=7
).pack(
    side="left"
)

tk.Button(
    key_panel,
    text="DELETE SAVED KEY",
    command=delete_api_key,
    bg="#713d48",
    fg="white",
    relief="flat",
    padx=8,
    pady=4
).pack(
    anchor="e",
    pady=(4, 0)
)


# ==========================================
# ACELLUS AUTO-LOGIN SETTINGS
# ==========================================

acellus_login_panel = tk.Frame(settings_content, bg=PANEL, padx=12, pady=9)
acellus_login_panel.pack(fill="x", padx=12, pady=(2, 7))

tk.Label(
    acellus_login_panel,
    text="ACELLUS AUTO LOGIN",
    bg=PANEL,
    fg=WHITE,
    font=("Segoe UI", 10, "bold")
).pack(anchor="w")

tk.Label(
    acellus_login_panel,
    text="Save your Student Sign-In details securely. When Auto Login is enabled, IDK THING checks for this page every 2.5 seconds, even if Auto Scan is off.",
    bg=PANEL,
    fg=MUTED,
    font=("Segoe UI", 8),
    wraplength=760,
    justify="left"
).pack(anchor="w", pady=(2, 7))

tk.Label(acellus_login_panel, text="ACELLUS ID", bg=PANEL, fg=MUTED,
         font=("Segoe UI", 8, "bold")).pack(anchor="w")
acellus_id_entry = tk.Entry(
    acellus_login_panel, bg=FIELD, fg=WHITE, insertbackground=WHITE,
    relief="flat", font=("Segoe UI", 10)
)
acellus_id_entry.pack(fill="x", pady=(2, 6), ipady=6)

tk.Label(acellus_login_panel, text="PASSWORD", bg=PANEL, fg=MUTED,
         font=("Segoe UI", 8, "bold")).pack(anchor="w")
acellus_password_entry = tk.Entry(
    acellus_login_panel, show="*", bg=FIELD, fg=WHITE,
    insertbackground=WHITE, relief="flat", font=("Segoe UI", 10)
)
acellus_password_entry.pack(fill="x", pady=(2, 7), ipady=6)

acellus_login_buttons = tk.Frame(acellus_login_panel, bg=PANEL)
acellus_login_buttons.pack(fill="x", pady=(0, 6))
tk.Button(
    acellus_login_buttons, text="SAVE LOGIN", command=save_acellus_login,
    bg=PURPLE, fg="white", activebackground=PURPLE, relief="flat",
    padx=12, pady=6
).pack(side="left", padx=(0, 6))
tk.Button(
    acellus_login_buttons, text="DELETE SAVED LOGIN", command=delete_acellus_login,
    bg="#713d48", fg="white", activebackground="#8a4b59", relief="flat",
    padx=12, pady=6
).pack(side="left")

# Acellus is located automatically through Windows app registration, Store app
# identity, Start-menu shortcuts, and common local install locations.
tk.Label(
    acellus_login_panel,
    text="Acellus is located and opened automatically when IDK THING starts. If it cannot be found, check the Debug CMD live log for details. The Microsoft Store will not open automatically.",
    bg=PANEL, fg=MUTED, font=("Segoe UI", 8), wraplength=760, justify="left"
).pack(anchor="w", pady=(4, 6))

acellus_auto_login_var = tk.BooleanVar(value=SAVED_AUTO_LOGIN)
# This indicator is separate from the master watcher toggle: it reflects whether
# the login page is currently visible and turns OFF on a valid non-login scan.
acellus_login_page_detected_var = tk.BooleanVar(value=False)
acellus_auto_login_checkbox = tk.Checkbutton(
    acellus_login_panel,
    text="AUTO FILL AND SIGN IN WHEN STUDENT LOGIN PAGE IS DETECTED",
    variable=acellus_auto_login_var,
    command=on_acellus_auto_login_toggle,
    bg=PANEL, fg=WHITE, selectcolor=FIELD,
    activebackground=PANEL, activeforeground=WHITE,
    disabledforeground="#737b8f",
    font=("Segoe UI", 9, "bold"), wraplength=760, justify="left"
)
acellus_auto_login_checkbox.pack(anchor="w", pady=(2, 4))

tk.Label(
    acellus_login_panel,
    text="Credentials are stored in Windows Credential Manager. Acellus is detected and launched automatically through Windows app registration and local install locations. Auto Login starts ON by default.",
    bg=PANEL, fg=MUTED, font=("Segoe UI", 8), wraplength=760, justify="left"
).pack(anchor="w")

# ==========================================
# PASSWORD-PROTECTED DEBUG CONSOLE SETTINGS
# ==========================================

debug_panel = tk.Frame(settings_content, bg=PANEL, padx=12, pady=9)
debug_panel.pack(fill="x", padx=12, pady=(2, 8))

tk.Label(
    debug_panel,
    text="IDK THING DEBUG CONSOLE (CMD)",
    bg=PANEL, fg=WHITE, font=("Segoe UI", 10, "bold")
).pack(anchor="w")

tk.Label(
    debug_panel,
    text="On first use, enter a new password and confirm it when prompted. It is saved in Windows Credential Manager, never in this script or the debug log. Deleting the saved password closes the debug CMD window.",
    bg=PANEL, fg=MUTED, font=("Segoe UI", 8), wraplength=760, justify="left"
).pack(anchor="w", pady=(2, 7))

debug_password_entry = tk.Entry(
    debug_panel, show="*", bg=FIELD, fg=WHITE, insertbackground=WHITE,
    relief="flat", font=("Segoe UI", 10)
)
debug_password_entry.pack(fill="x", ipady=6, pady=(0, 7))
debug_password_entry.bind("<Return>", lambda event: open_debug_console())

debug_buttons = tk.Frame(debug_panel, bg=PANEL)
debug_buttons.pack(fill="x")
tk.Button(
    debug_buttons, text="OPEN DEBUG CMD", command=open_debug_console,
    bg=PURPLE, fg="white", activebackground=PURPLE, relief="flat", padx=9, pady=6
).pack(side="left", padx=5)
tk.Button(
    debug_buttons, text="DELETE PASSWORD / CLOSE CMD", command=delete_debug_console_password,
    bg="#713d48", fg="white", activebackground="#8a4b59", relief="flat", padx=9, pady=6
).pack(side="left", padx=5)
tk.Button(
    debug_buttons, text="TRY OPEN ACELLUS NOW", command=try_open_acellus_now,
    bg="#18794e", fg="white", activebackground="#20945f", relief="flat", padx=9, pady=6
).pack(side="right", padx=(5, 0))


tk.Label(
    debug_panel,
    text="Live log file: " + DEBUG_LOG_PATH,
    bg=PANEL, fg=MUTED, font=("Segoe UI", 7), wraplength=760, justify="left"
).pack(anchor="w", pady=(6, 0))


# ==========================================
# ACELLUS CLASS LIBRARY (per Windows user)
# ==========================================

ACELLUS_CLASSES_FILE = os.path.join(DEBUG_DATA_DIR, "acellus_classes.json")
_acellus_classes = {}
_classes_scan_running = False
_classes_scan_lock = threading.Lock()


def _load_saved_acellus_classes():
    """Load this Windows user's own class list; never share account data."""
    global _acellus_classes
    try:
        with open(ACELLUS_CLASSES_FILE, "r", encoding="utf-8") as class_file:
            saved = json.load(class_file)
        if isinstance(saved, dict) and isinstance(saved.get("classes"), list):
            cleaned = {}
            for item in saved["classes"]:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name", "")).strip()
                if not name:
                    continue
                key = name.casefold()
                cleaned[key] = {
                    "name": name,
                    "course": str(item.get("course", "")).strip(),
                    "status": str(item.get("status", "Unknown")).strip() or "Unknown",
                    "progress": str(item.get("progress", "")).strip(),
                }
            _acellus_classes = cleaned
    except FileNotFoundError:
        _acellus_classes = {}
    except Exception as error:
        _idk_log_exception("Could not load saved Acellus classes", error)
        _acellus_classes = {}


def _save_acellus_classes():
    try:
        os.makedirs(DEBUG_DATA_DIR, exist_ok=True)
        payload = {
            "version": 1,
            "classes": sorted(_acellus_classes.values(), key=lambda item: item["name"].casefold()),
        }
        temporary = ACELLUS_CLASSES_FILE + ".tmp"
        with open(temporary, "w", encoding="utf-8") as class_file:
            json.dump(payload, class_file, ensure_ascii=False, indent=2)
        os.replace(temporary, ACELLUS_CLASSES_FILE)
        return True
    except Exception as error:
        _idk_log_exception("Could not save Acellus classes", error)
        return False


def _refresh_class_dropdown():
    if "classes_combo" not in globals() or not classes_combo.winfo_exists():
        return
    items = sorted(_acellus_classes.values(), key=lambda item: item["name"].casefold())
    labels = [f'{item["name"]}  ·  {item["status"]}' for item in items]
    classes_combo["values"] = labels
    if labels:
        current = selected_class_var.get()
        if current not in labels:
            selected_class_var.set(labels[0])
    else:
        selected_class_var.set("")
    classes_count_var.set(f"{len(items)} saved class" + ("es" if len(items) != 1 else ""))


def _parse_class_scan_response(image_bytes):
    prompt = r"""Inspect this Acellus Courses dashboard screenshot. Identify every course card that is visible in the horizontal row near the top of the page.
Return JSON only with this exact structure:
{
  "courses": [
    {"name":"visible main class name", "course":"visible subtitle/course title", "status":"Completed|In Progress|Unknown", "progress":"short description of visible checkmarks/progress"}
  ],
  "more_to_right": true,
  "confidence": 0.0
}
Rules:
- Read the large subject/class heading on each card as name, and the smaller subtitle as course when legible.
- Include partly visible cards only if the main class name is readable enough to identify it.
- Mark Completed ONLY when the card visibly shows all of its progress steps completed or an explicit completed label. If any required progress step is still pending, mark In Progress. If unclear, use Unknown.
- Do not infer completion from overall score, reward, streak, or number of completed lessons alone.
- more_to_right is true only if the horizontal course carousel clearly continues beyond the right edge (for example, a partial next card is visible). Otherwise false.
- Do not include dashboard widgets, charts, tabs, or unrelated text as classes.
- Confidence is 0..1 for the overall extraction quality."""
    response = client.models.generate_content(
        model=MODEL,
        contents=[types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"), prompt],
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    raw = (response.text or "{}").strip().replace("```json", "").replace("```", "").strip()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Gemini returned an invalid class-list response")
    return data


def _class_scan_worker():
    """Scan the horizontal course carousel, moving right between screenshots."""
    found = {}
    seen_views = set()
    scan_error = None
    pages_scanned = 0
    try:
        if client is None:
            raise RuntimeError("Connect Gemini first, then refresh classes.")
        screen_width, screen_height = pyautogui.size()
        # Limit the number of horizontal views so a misbehaving carousel cannot
        # cause an endless scan. The scan never opens a course card.
        for page_index in range(12):
            if closing:
                break
            screenshot = pyautogui.screenshot()
            buffer = io.BytesIO()
            screenshot.save(buffer, format="JPEG", quality=84, optimize=True)
            data = _parse_class_scan_response(buffer.getvalue())
            pages_scanned += 1
            confidence = float(data.get("confidence", 0) or 0)
            page_names = []
            if confidence >= 0.55:
                for course in data.get("courses", []):
                    if not isinstance(course, dict):
                        continue
                    name = str(course.get("name", "")).strip()
                    if not name or len(name) > 90:
                        continue
                    status = str(course.get("status", "Unknown")).strip()
                    if status not in ("Completed", "In Progress", "Unknown"):
                        status = "Unknown"
                    record = {
                        "name": name,
                        "course": str(course.get("course", "")).strip(),
                        "status": status,
                        "progress": str(course.get("progress", "")).strip()[:180],
                    }
                    found[name.casefold()] = record
                    page_names.append(name.casefold())
            view_signature = tuple(sorted(page_names))
            if view_signature in seen_views and page_index > 0:
                _idk_debug_log("Class scan: same horizontal view detected twice; stopping to avoid a scroll loop.")
                break
            seen_views.add(view_signature)
            more_to_right = bool(data.get("more_to_right", False))
            _idk_debug_log(
                f"Class scan view {page_index + 1}: confidence={confidence:.2f}; "
                f"visible_courses={len(page_names)}; more_to_right={more_to_right}."
            )
            if not more_to_right:
                break
            # Shift the horizontal course carousel only. No class card is clicked.
            pyautogui.moveTo(int(screen_width * 0.52), int(screen_height * 0.28), duration=0.12)
            try:
                pyautogui.hscroll(-5)
            except Exception:
                # Shift+wheel is a fallback for systems where horizontal wheel
                # events are not exposed by the mouse driver.
                pyautogui.keyDown("shift")
                pyautogui.scroll(-5)
                pyautogui.keyUp("shift")
            time.sleep(0.75)
        if not found:
            raise RuntimeError("No readable Acellus course cards were found. Open the Courses page and try again.")
    except Exception as error:
        scan_error = str(error)
        _idk_log_exception("Acellus class scan failed", error)
    if not closing:
        root.after(0, _finish_class_scan, found, pages_scanned, scan_error)


def _restore_window_after_class_scan():
    """Bring IDK THING back after the background class scan finishes."""
    try:
        if not closing:
            root.deiconify()
            root.after(120, lambda: root.lift() if not closing else None)
            _idk_debug_log("Class scan finished; restored the IDK THING window.")
    except Exception as error:
        _idk_debug_log(f"Could not restore IDK THING after class scan: {error}")


def _finish_class_scan(found, pages_scanned, scan_error):
    global _classes_scan_running
    _classes_scan_running = False
    classes_refresh_button.configure(state="normal", text="REFRESH CLASSES")
    if scan_error:
        classes_status_var.set("Class scan stopped: " + scan_error)
        status_var.set("Class scan could not finish. See the class panel or Debug CMD log.")
        _restore_window_after_class_scan()
        return
    # Replace the saved list with the latest complete scan so removed courses
    # do not remain stale. Data is local to this Windows user/profile.
    _acellus_classes.clear()
    _acellus_classes.update(found)
    saved = _save_acellus_classes()
    _refresh_class_dropdown()
    classes_status_var.set(
        f"Found {len(found)} classes across {pages_scanned} horizontal view(s). "
        + ("Saved on this PC." if saved else "Could not save the list.")
    )
    status_var.set(f"Acellus class list updated: {len(found)} classes found.")
    _idk_debug_log(f"Class scan complete: {len(found)} classes across {pages_scanned} views; saved={saved}.")
    _restore_window_after_class_scan()


def refresh_acellus_classes():
    global _classes_scan_running
    if _classes_scan_running:
        return
    if client is None:
        messagebox.showinfo("Connect Gemini", "Connect your Gemini API key in Settings before scanning classes.")
        return
    _classes_scan_running = True
    classes_refresh_button.configure(state="disabled", text="SCANNING...")
    classes_status_var.set("Scanning visible classes and moving horizontally to find more...")
    _idk_debug_log("Acellus class scan started by user; minimizing IDK THING so it does not cover Acellus.")

    def _minimize_and_start_scan():
        try:
            root.iconify()
        except Exception as error:
            _idk_debug_log(f"Could not minimize IDK THING for class scan: {error}")
        threading.Thread(target=_class_scan_worker, daemon=True).start()

    # Give Tk a moment to minimize before the first Acellus screenshot is taken.
    root.after(250, _minimize_and_start_scan)


_load_saved_acellus_classes()

classes_panel = tk.Frame(settings_content, bg=PANEL, padx=12, pady=9)
classes_panel.pack(fill="x", padx=12, pady=(0, 8))

tk.Label(
    classes_panel, text="MY ACELLUS CLASSES working on it", bg=PANEL, fg=WHITE,
    font=("Segoe UI", 10, "bold")
).pack(anchor="w")

tk.Label(
    classes_panel,
    text="Refresh scans your own Courses page from left to right, including cards farther off-screen. Your class list is saved locally on this PC; it is not shared with other users.",
    bg=PANEL, fg=MUTED, font=("Segoe UI", 8), wraplength=760, justify="left"
).pack(anchor="w", pady=(3, 7))

classes_row = tk.Frame(classes_panel, bg=PANEL)
classes_row.pack(fill="x")
selected_class_var = tk.StringVar(value="")
classes_combo = ttk.Combobox(
    classes_row, textvariable=selected_class_var, state="readonly",
    font=("Segoe UI", 9)
)
classes_combo.pack(side="left", fill="x", expand=True, padx=(0, 7), ipady=4)
classes_refresh_button = tk.Button(
    classes_row, text="REFRESH CLASSES", command=refresh_acellus_classes,
    bg=PURPLE, fg="white", activebackground="#8499ec", activeforeground="white",
    relief="flat", padx=10, pady=7
)
classes_refresh_button.pack(side="right")

classes_count_var = tk.StringVar(value="0 saved classes")
classes_status_var = tk.StringVar(value="Open Acellus Courses, then select Refresh Classes.")
tk.Label(classes_panel, textvariable=classes_count_var, bg=PANEL, fg=WHITE,
         font=("Segoe UI", 8, "bold")).pack(anchor="w", pady=(6, 0))
tk.Label(classes_panel, textvariable=classes_status_var, bg=PANEL, fg=MUTED,
         font=("Segoe UI", 8), wraplength=760, justify="left").pack(anchor="w", pady=(2, 0))
_refresh_class_dropdown()

# ==========================================
# SCAN BUTTON
# ==========================================

scan_button = tk.Button(
    home_content,
    text="SCAN ACELLUS SCREEN NOW",
    command=scan_question,
    bg=PURPLE,
    fg="white",
    activebackground="#8499ec",
    activeforeground="white",
    font=("Segoe UI", 12, "bold"),
    relief="flat",
    pady=10
)

scan_button.pack(
    fill="x",
    padx=12,
    pady=(0, 7)
)


# ==========================================
# AUTOMATION OPTIONS
# ==========================================

options_panel = tk.Frame(
    home_content,
    bg=PANEL,
    padx=12,
    pady=6
)

options_panel.pack(
    fill="x",
    padx=12,
    pady=(0, 7)
)

auto_scan_var = tk.BooleanVar(
    value=False
)

auto_click_var = tk.BooleanVar(
    value=True
)

auto_submit_var = tk.BooleanVar(
    value=False
)

auto_scan_checkbox = tk.Checkbutton(
    options_panel,
    text="AUTO SCAN EVERY 3 SECONDS",
    variable=auto_scan_var,
    onvalue=1,
    offvalue=0,
    command=on_auto_scan_toggle,
    bg=PANEL,
    fg=WHITE,
    selectcolor=FIELD,
    activebackground=PANEL,
    activeforeground=WHITE,
    font=("Segoe UI", 10, "bold")
)
auto_scan_checkbox.pack(
    anchor="w",
    pady=2
)

video_auto_control_var = tk.BooleanVar(value=True)
tk.Checkbutton(
    options_panel,
    text="AUTO PAUSE / RESUME AUTO SCAN WHEN VIDEO IS DETECTED",
    variable=video_auto_control_var,
    command=on_video_auto_control_toggle,
    bg=PANEL,
    fg=WHITE,
    selectcolor=FIELD,
    activebackground=PANEL,
    activeforeground=WHITE,
    font=("Segoe UI", 10, "bold")
).pack(
    anchor="w",
    pady=2
)

# Home-tab mirror of the Settings toggle. Both controls share the same
# BooleanVar and callback, so switching either one updates the other instantly.
auto_login_home_checkbox = tk.Checkbutton(
    options_panel,
    text="AUTO LOGIN ACELLUS STUDENT SIGN-IN",
    variable=acellus_auto_login_var,
    command=on_acellus_auto_login_toggle,
    bg=PANEL,
    fg=WHITE,
    selectcolor=FIELD,
    activebackground=PANEL,
    activeforeground=WHITE,
    disabledforeground="#737b8f",
    font=("Segoe UI", 10, "bold")
)
auto_login_home_checkbox.pack(
    anchor="w",
    pady=2
)

# The login-page status indicator was removed from the Home tab.

tk.Checkbutton(
    options_panel,
    text="AUTO SUBMIT / CHECK / ACCEPT (98%+ confidence)",
    variable=auto_submit_var,
    command=resume_automation,
    bg=PANEL,
    fg=WHITE,
    selectcolor=FIELD,
    activebackground=PANEL,
    activeforeground=WHITE,
    font=("Segoe UI", 10, "bold")
).pack(
    anchor="w",
    pady=2
)

tk.Checkbutton(
    options_panel,
    text="AUTOMATIC CLICKING AND TYPING (90%+ confidence)",
    variable=auto_click_var,
    command=resume_automation,
    bg=PANEL,
    fg=WHITE,
    selectcolor=FIELD,
    activebackground=PANEL,
    activeforeground=WHITE,
    font=("Segoe UI", 10, "bold")
).pack(
    anchor="w",
    pady=2
)


tk.Button(
    home_content,
    text="EMERGENCY STOP  (ESC)",
    command=emergency_stop,
    bg="#713d48",
    fg="white",
    activebackground="#8a4b59",
    relief="flat",
    font=("Segoe UI", 10, "bold"),
    pady=8
).pack(fill="x", padx=12, pady=(0, 8))


# ==========================================
# STATUS
# ==========================================

status_var = tk.StringVar(
    value="Ready — enter your Gemini API key."
)

tk.Label(
    home_content,
    textvariable=status_var,
    bg=BG,
    fg=GREEN,
    font=("Segoe UI", 9, "bold"),
    wraplength=800
).pack(
    fill="x",
    padx=14,
    pady=(0, 6)
)


# ==========================================
# QUESTION DETAILS
# ==========================================

tk.Label(
    answers_content,
    text="QUESTION & ASSIGNMENT DETAILS",
    bg=BG,
    fg=PURPLE,
    font=("Segoe UI", 10, "bold")
).pack(
    anchor="w",
    padx=14
)

result_box = scrolledtext.ScrolledText(
    answers_content,
    bg=FIELD,
    fg=WHITE,
    insertbackground=WHITE,
    font=("Segoe UI", 10),
    wrap=tk.WORD,
    height=8,
    relief="flat"
)

result_box.pack(
    fill="both",
    expand=True,
    padx=12,
    pady=(4, 7)
)

result_box.insert(
    tk.END,
    "Scan your screen to identify a question or writing assignment."
)

result_box.config(
    state="disabled"
)


# ==========================================
# ESSAY MODE PANEL
# ==========================================

essay_frame = tk.Frame(
    essay_content,
    bg=PANEL,
    padx=10,
    pady=8
)

tk.Label(
    essay_frame,
    text="ESSAY MODE",
    bg=PANEL,
    fg=PURPLE,
    font=("Segoe UI", 11, "bold")
).pack(
    anchor="w"
)

tk.Label(
    essay_frame,
    text="Review and edit the draft. Then choose the Acellus writing area manually.",
    bg=PANEL,
    fg=MUTED,
    font=("Segoe UI", 9)
).pack(
    anchor="w",
    pady=(2, 4)
)

essay_box = scrolledtext.ScrolledText(
    essay_frame,
    bg=FIELD,
    fg=WHITE,
    insertbackground=WHITE,
    font=("Segoe UI", 10),
    wrap=tk.WORD,
    height=10,
    relief="flat"
)

essay_box.pack(
    fill="both",
    expand=True,
    pady=(2, 5)
)

essay_box.bind(
    "<KeyRelease>",
    update_word_count
)

current_target = tk.IntVar(
    value=0
)

word_count_label = tk.Label(
    essay_frame,
    text="0 words",
    bg=PANEL,
    fg=GREEN,
    font=("Segoe UI", 9, "bold")
)

word_count_label.pack(
    anchor="w",
    pady=(0, 5)
)

essay_buttons = tk.Frame(
    essay_frame,
    bg=PANEL
)

essay_buttons.pack(
    fill="x"
)

type_essay_button = tk.Button(
    essay_buttons,
    text="AUTO TYPE ESSAY (DETECTED EDITOR)",
    command=type_essay_manually,
    state="disabled",
    bg="#18794e",
    fg="white",
    activebackground="#229b68",
    activeforeground="white",
    relief="flat",
    font=("Segoe UI", 10, "bold"),
    padx=10,
    pady=8
)

type_essay_button.pack(
    side="left",
    fill="x",
    expand=True
)


essay_frame.pack(
    fill="both", expand=True, padx=14, pady=14
)


# ==========================================
# ACTION PREVIEW
# ==========================================

action_preview = scrolledtext.ScrolledText(
    answers_content,
    bg=FIELD,
    fg=WHITE,
    font=("Segoe UI", 9),
    wrap=tk.WORD,
    height=3,
    relief="flat"
)

action_preview.pack(
    fill="x",
    padx=12,
    pady=(0, 5)
)

action_preview.insert(
    tk.END,
    "No proposed action yet."
)

action_preview.config(
    state="disabled"
)


# ==========================================
# BOTTOM BUTTONS
# ==========================================

button_row = tk.Frame(
    answers_content,
    bg=BG
)

button_row.pack(
    fill="x",
    padx=12,
    pady=(0, 10)
)

apply_button = tk.Button(
    button_row,
    text="APPROVE & APPLY",
    command=approve_and_apply,
    state="disabled",
    bg="#18794e",
    fg="white",
    relief="flat",
    font=("Segoe UI", 10, "bold"),
    padx=10,
    pady=8
)

apply_button.pack(
    side="left",
    fill="x",
    expand=True,
    padx=(0, 4)
)

tk.Button(
    button_row,
    text="COPY ANSWER",
    command=copy_answer,
    bg="#39445e",
    fg="white",
    relief="flat",
    font=("Segoe UI", 10, "bold"),
    padx=10,
    pady=8
).pack(
    side="left",
    fill="x",
    expand=True,
    padx=(4, 0)
)


# ==========================================
# DISCORD RICH PRESENCE
# ==========================================

def discord_rpc_worker():
    """Connect to the local Discord desktop client without blocking the GUI."""
    global rpc_client

    while not rpc_stop_event.is_set():
        candidate = None
        try:
            candidate = Presence(DISCORD_CLIENT_ID)
            candidate.connect()
            rpc_client = candidate
            candidate.update(
                details="Doing Big Brain Thimgs",
                state="I swear IM NOT DUMB",
                start=int(time.time()),
                large_image=DISCORD_LARGE_IMAGE,
                large_text="IDK THING"
            )

            # Keep the connection alive until the app is closed.
            while not rpc_stop_event.wait(1):
                pass
            break

        except Exception as error:
            print("Discord Rich Presence is unavailable:", error)
            # Discord may not be open yet. Retry quietly every 10 seconds.
            if rpc_stop_event.wait(10):
                break

        finally:
            if candidate is not None:
                try:
                    candidate.clear()
                    candidate.close()
                except Exception:
                    pass
            if rpc_client is candidate:
                rpc_client = None

def start_discord_rpc():
    global rpc_thread
    rpc_thread = threading.Thread(
        target=discord_rpc_worker,
        name="IDK-THING-Discord-RPC",
        daemon=True
    )
    rpc_thread.start()


# ==========================================
# START APPLICATION
# ==========================================

root.protocol(
    "WM_DELETE_WINDOW",
    close_app
)

load_api_key()
load_acellus_login()
# Wait until Tk has created every control before applying per-button opacity.
root.after(500, apply_button_opacity)
start_discord_rpc()

escape_listener = keyboard.Listener(on_press=on_global_key_press)
escape_listener.daemon = True
escape_listener.start()

root.after(
    AUTO_SCAN_INTERVAL_MS,
    auto_scan_tick
)
# Make one automatic Acellus launch attempt after Tk has initialized. Later
# watcher ticks only refresh whether the native app is present; they do not relaunch it.
_idk_debug_log("One-time Acellus startup launch scheduled. WindowsApps path: " + str(os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "WindowsApps")))
root.after(1200, _acellus_app_watch_tick)
# Keep the native Acellus app and IDK THING open/closed together after Acellus is detected.
root.after(3500, _paired_app_watch_tick)
# Auto Login watches for the Student Sign-In page even when Auto Scan is OFF.
root.after(1500, _acellus_login_watch_tick)

root.mainloop()
