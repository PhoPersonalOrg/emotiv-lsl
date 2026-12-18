import logging
import os
import sys
import platform

is_windows: bool = False


def _configure_macos_native_libs() -> None:
    """Prefer Homebrew arm64 dylibs when an Intel /usr/local copy would break import.

    On Apple Silicon, a dual Homebrew install often leaves x86_64 liblsl at
    /usr/local/lib while arm64 lives under /opt/homebrew/lib. pylsl probes
    /usr/local first and then fails with an arch mismatch.
    """
    if sys.platform != "darwin":
        return
    if platform.machine() != "arm64":
        return
    if os.environ.get("PYLSL_LIB"):
        return

    candidates = [
        "/opt/homebrew/opt/lsl/lib/liblsl.dylib",
        "/opt/homebrew/lib/liblsl.dylib",
    ]
    for path in candidates:
        if os.path.isfile(path):
            os.environ["PYLSL_LIB"] = path
            break

    # Help frozen/onedir loads of bundled hidapi as well.
    brew_hid = "/opt/homebrew/opt/hidapi/lib"
    if os.path.isdir(brew_hid):
        current = os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", "")
        paths = [brew_hid] + ([current] if current else [])
        os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = ":".join(paths)


_configure_macos_native_libs()

# Add the directory containing the HIDAPI DLL on Windows only
if sys.platform == "win32":
    if getattr(sys, "frozen", False):
        # Onefile/onedir: hidapi.dll is bundled at package root (_MEIPASS or exe dir).
        _meipass = getattr(sys, "_MEIPASS", None)
        if _meipass and os.path.isdir(_meipass):
            os.add_dll_directory(_meipass)
        _exe_dir = os.path.dirname(sys.executable)
        if os.path.isdir(_exe_dir):
            os.add_dll_directory(_exe_dir)
    else:
        arch_dir = "x64" if platform.architecture()[0] == "64bit" else "x86"
        project_root = os.path.dirname(os.path.abspath(__file__))
        dll_dir = os.path.join(project_root, "hidapi-win", arch_dir)
        if os.path.isdir(dll_dir):
            os.add_dll_directory(dll_dir)
    is_windows = True

# Hint the loader about bundled hidapi on macOS when frozen.
# Onefile extracts dylibs under sys._MEIPASS; onedir/.app may use Frameworks.
if sys.platform == "darwin" and getattr(sys, 'frozen', False):
    exe_dir = os.path.dirname(sys.executable)
    frameworks_dir = os.path.normpath(os.path.join(exe_dir, '..', 'Frameworks'))
    _meipass = getattr(sys, "_MEIPASS", None)
    candidates = [p for p in [_meipass, frameworks_dir, exe_dir] if p]
    for candidate in candidates:
        if os.path.isdir(candidate):
            current = os.environ.get('DYLD_FALLBACK_LIBRARY_PATH', '')
            paths = [candidate] + ([current] if current else [])
            os.environ['DYLD_FALLBACK_LIBRARY_PATH'] = ':'.join(paths)
            break

import argparse
from pathlib import Path

from emotiv_lsl.emotiv_epoc_x import EmotivEpocX
from emotiv_lsl.epocx_wire import WireReplaySource

import socket

def enforce_single_instance():
    """Ensure only one instance of the application is running."""
    if sys.platform == "win32":
        import ctypes
        mutex_name = "Global\\EmotivLSLSingleInstanceMutex"
        mutex = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            print("Another instance is already running. Exiting.")
            sys.exit(0)
        # We need to keep a reference to the mutex so it isn't garbage collected
        return mutex
    else:
        # On Unix, bind a socket to a specific local port
        # Or use an abstract namespace socket on Linux
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        socket_name = "\0emotiv_lsl_single_instance" if sys.platform.startswith("linux") else "/tmp/emotiv_lsl.sock"
        try:
            s.bind(socket_name)
        except socket.error:
            # macOS/Linux path sockets can linger after a crash. If nothing is
            # listening, remove the stale file and bind again.
            if sys.platform.startswith("linux"):
                print("Another instance is already running. Exiting.")
                sys.exit(0)
            try:
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    probe.connect(socket_name)
                finally:
                    probe.close()
                print("Another instance is already running. Exiting.")
                sys.exit(0)
            except socket.error:
                try:
                    os.unlink(socket_name)
                except OSError:
                    pass
                try:
                    s.bind(socket_name)
                except socket.error:
                    print("Another instance is already running. Exiting.")
                    sys.exit(0)
        return s

import signal
import threading
import pystray
from PIL import Image

console_visible = True
_console_wndproc = None
_old_console_wndproc = None
_console_ctrl_handler = None  # ctypes callback ref; must stay alive

TRAY_TITLE_NORMAL = "Emotiv LSL Server"
TRAY_TITLE_DISCONNECTED = "Emotiv LSL — headset disconnected"
FLASH_INTERVAL_SEC = 0.5
DISCONNECT_NOTIFY_TITLE = "Emotiv LSL"
DISCONNECT_NOTIFY_BODY = "Headset connection lost"
DISCONNECT_POPOVER_SEC = 5.0

_alert_active = False
_alert_lock = threading.Lock()
_flash_stop = threading.Event()
_flash_thread = None
_tray_icon = None
_icon_normal = None
_icon_alert = None
_notify_timer = None
_notify_generation = 0
_app_exit_code = 0
_quit_requested = threading.Event()


def resource_path(*parts: str) -> str:
    """Resolve a resource path for both source runs and frozen PyInstaller builds."""
    if getattr(sys, "frozen", False):
        base_dir = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_dir, *parts)


def load_tray_icons():
    """Load the normal tray icon and a red-tinted alert variant."""
    icon_file = resource_path("images", "icons", "emotiv_lsl_icon_design.ico")
    try:
        normal = Image.open(icon_file).convert("RGBA")
    except Exception:
        normal = Image.new("RGBA", (64, 64), color=(30, 120, 220, 255))

    # Build a red-tinted copy for the disconnected flash state
    r, g, b, a = normal.split()
    alert = Image.merge(
        "RGBA",
        (
            r.point(lambda p: min(255, int(p * 0.35 + 165))),
            g.point(lambda p: int(p * 0.25)),
            b.point(lambda p: int(p * 0.25)),
            a,
        ),
    )
    return normal, alert


def _play_disconnect_tone():
    """Play a one-shot system exclamation tone on Windows (no-op elsewhere)."""
    if sys.platform != "win32":
        return
    try:
        import winsound

        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
    except Exception:
        logging.getLogger("emotiv.tray").exception("disconnect tone failed")


def _cancel_notify_timer():
    """Cancel any pending auto-dismiss timer for the disconnect popover."""
    global _notify_timer
    timer = _notify_timer
    _notify_timer = None
    if timer is not None:
        timer.cancel()


def _dismiss_disconnect_popover():
    """Hide a still-visible disconnect balloon and cancel its dismiss timer."""
    _cancel_notify_timer()
    icon = _tray_icon
    if icon is None:
        return
    try:
        icon.remove_notification()
    except Exception:
        logging.getLogger("emotiv.tray").exception("disconnect popover dismiss failed")


def _show_disconnect_popover():
    """Show a tray balloon and schedule self-dismissal after DISCONNECT_POPOVER_SEC."""
    global _notify_timer, _notify_generation

    icon = _tray_icon
    if icon is None or not hasattr(icon, "notify"):
        return
    if hasattr(icon, "HAS_NOTIFICATION") and not icon.HAS_NOTIFICATION:
        return

    _cancel_notify_timer()
    try:
        icon.notify(DISCONNECT_NOTIFY_BODY, title=DISCONNECT_NOTIFY_TITLE)
    except Exception:
        logging.getLogger("emotiv.tray").exception("disconnect popover notify failed")
        return

    _notify_generation += 1
    generation = _notify_generation

    def _auto_dismiss():
        global _notify_timer
        if generation != _notify_generation:
            return
        _notify_timer = None
        current = _tray_icon
        if current is None:
            return
        try:
            current.remove_notification()
        except Exception:
            logging.getLogger("emotiv.tray").exception(
                "disconnect popover auto-dismiss failed"
            )

    timer = threading.Timer(DISCONNECT_POPOVER_SEC, _auto_dismiss)
    timer.daemon = True
    _notify_timer = timer
    timer.start()


def set_headset_alert(active: bool):
    """Enable or disable the flashing disconnected tray/taskbar indicator.

    On the rising edge (connected → disconnected), also play an audible tone
    and show a self-dismissing tray balloon. On restore, clear the balloon.
    """
    global _alert_active
    with _alert_lock:
        was_active = _alert_active
        _alert_active = bool(active)
        should_flash = _alert_active
        rising_edge = should_flash and not was_active
        falling_edge = (not should_flash) and was_active

    if rising_edge:
        _play_disconnect_tone()
        _show_disconnect_popover()
    elif falling_edge:
        _dismiss_disconnect_popover()

    _flash_taskbar(should_flash)

    icon = _tray_icon
    if icon is None:
        return

    if should_flash:
        icon.title = TRAY_TITLE_DISCONNECTED
    else:
        icon.title = TRAY_TITLE_NORMAL
        if _icon_normal is not None:
            icon.icon = _icon_normal


def _flash_loop():
    showing_alert = False
    while not _flash_stop.wait(FLASH_INTERVAL_SEC):
        with _alert_lock:
            active = _alert_active
        icon = _tray_icon
        if icon is None or _icon_normal is None or _icon_alert is None:
            continue
        if not active:
            if showing_alert:
                icon.icon = _icon_normal
                icon.title = TRAY_TITLE_NORMAL
                showing_alert = False
            continue
        showing_alert = not showing_alert
        icon.icon = _icon_alert if showing_alert else _icon_normal
        icon.title = TRAY_TITLE_DISCONNECTED


def start_flash_thread():
    global _flash_thread
    _flash_stop.clear()
    if _flash_thread is not None and _flash_thread.is_alive():
        return
    _flash_thread = threading.Thread(target=_flash_loop, name="tray-flash", daemon=True)
    _flash_thread.start()


def stop_flash_thread():
    _flash_stop.set()
    thread = _flash_thread
    if thread is not None and thread.is_alive():
        thread.join(timeout=2.0)


def minimize_to_tray_after_connect() -> None:
    """Hide the console after a successful headset link, on Windows only.

    The live app already shows a tray icon (Toggle Console restores the
    window; Exit quits). This runs from the connection callback, so the
    console stays up while waiting for the headset, during replay/record
    (no tray), and on every non-Windows platform.
    """
    if sys.platform != "win32" or _tray_icon is None or not console_visible:
        return
    if not hide_console():
        return
    print(
        "Headset connected. Minimized to the system tray. "
        "Use the tray icon to show the console or exit."
    )


def on_connection_change(connected: bool):
    # Flash only after a prior successful connection has been lost.
    # Hide to the tray only once the link is actually up.
    set_headset_alert(not connected)
    if connected:
        minimize_to_tray_after_connect()


def _get_console_hwnd():
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    ctypes.windll.kernel32.GetConsoleWindow.restype = wintypes.HWND
    return ctypes.windll.kernel32.GetConsoleWindow()


def _flash_taskbar(active: bool):
    """Flash or stop flashing the console's Windows taskbar button."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    hwnd = _get_console_hwnd()
    if not hwnd:
        return

    FLASHW_STOP = 0
    FLASHW_ALL = 3
    FLASHW_TIMER = 4

    class FLASHWINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("hwnd", wintypes.HWND),
            ("dwFlags", wintypes.DWORD),
            ("uCount", wintypes.UINT),
            ("dwTimeout", wintypes.DWORD),
        ]

    info = FLASHWINFO()
    info.cbSize = ctypes.sizeof(FLASHWINFO)
    info.hwnd = hwnd
    info.dwTimeout = 0
    if active:
        info.dwFlags = FLASHW_ALL | FLASHW_TIMER
        info.uCount = 0  # flash until FLASHW_STOP
    else:
        info.dwFlags = FLASHW_STOP
        info.uCount = 0

    ctypes.windll.user32.FlashWindowEx(ctypes.byref(info))


def hide_console() -> bool:
    """Hide the console window. Returns True when a window was hidden."""
    global console_visible
    if sys.platform != "win32":
        return False
    import ctypes

    hwnd = _get_console_hwnd()
    if not hwnd:
        return False
    ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE
    console_visible = False
    return True


def show_console():
    global console_visible
    if sys.platform != "win32":
        return
    import ctypes

    hwnd = _get_console_hwnd()
    if hwnd:
        ctypes.windll.user32.ShowWindow(hwnd, 5)  # SW_SHOW
        ctypes.windll.user32.SetForegroundWindow(hwnd)
        console_visible = True


def toggle_console():
    if console_visible:
        hide_console()
    else:
        show_console()


def install_console_minimize_hook():
    """Intercept the console minimize button so it hides to the tray."""
    global _console_wndproc, _old_console_wndproc
    if sys.platform != "win32":
        return

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32

    GWLP_WNDPROC = -4
    WM_SYSCOMMAND = 0x0112
    SC_MINIMIZE = 0xF020

    WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    hwnd = _get_console_hwnd()
    if not hwnd:
        return

    @WNDPROC
    def console_wndproc(hwnd, msg, wparam, lparam):
        if msg == WM_SYSCOMMAND and (wparam & 0xFFF0) == SC_MINIMIZE:
            hide_console()
            return 0
        return user32.CallWindowProcW(_old_console_wndproc, hwnd, msg, wparam, lparam)

    _console_wndproc = console_wndproc
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        _old_console_wndproc = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, _console_wndproc)
    else:
        _old_console_wndproc = user32.SetWindowLongW(hwnd, GWLP_WNDPROC, _console_wndproc)

def run_emotiv_loop(replay_path: Path = None, replay_speed: float = 1.0, record_path: Path = None, *, disable_motion: bool = False, headband_position: str = "top", target_eeg_rate: int = None, target_eeg_bits: int = None, target_mems_rate: int = None):
    # Configure logging for debugging data packets
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )

    enable_electrode_quality_stream: bool = True
    # Over 2.4 GHz USB HID, both EEG (0x10) and Motion (0x20) arrive as 32-byte encrypted reports.
    enable_motion_data: bool = not disable_motion

    if is_windows:
        print(f"platform is_windows, enabling quality{' + motion' if enable_motion_data else ''} stream...")
        enable_electrode_quality_stream = True

    replay_source = None
    serial_kwargs = {}
    if replay_path is not None:
        replay_source = WireReplaySource.from_path(replay_path, speed=replay_speed)
        serial_kwargs = {
            "serial_number": replay_source.header.serial,
            "serial_source": replay_source.header.serial_source,
        }

    emotiv_epoc_x = EmotivEpocX(
        enable_motion_data=enable_motion_data,
        enable_electrode_quality_stream=enable_electrode_quality_stream,
        headband_position=headband_position,
        target_eeg_rate=target_eeg_rate,
        target_eeg_bits=target_eeg_bits,
        target_mems_rate=target_mems_rate,
        on_connection_change=on_connection_change,
        replay_source=replay_source,
        replay_speed=replay_speed,
        record_path=record_path,
        stop_event=_quit_requested,
        **serial_kwargs,
    )
    if replay_source is not None:
        replay_source.apply_serial_to(emotiv_epoc_x)
        crypto_key = emotiv_epoc_x.get_crypto_key()
        print(f'crypto_key: {crypto_key}')
    emotiv_epoc_x.main_loop()

def on_toggle_clicked(icon, item):
    toggle_console()


def request_app_quit(exit_code: int = 0) -> None:
    """Unblock tray_icon.run() so the main thread can exit. Safe from Ctrl+C."""
    global _app_exit_code
    if _quit_requested.is_set():
        return
    _app_exit_code = exit_code
    _quit_requested.set()
    # Only stop the tray here — flash cleanup runs in the main-thread finally.
    # Console Ctrl handlers must return quickly on Windows.
    icon = _tray_icon
    if icon is not None:
        try:
            icon.stop()
        except Exception:
            pass


def on_exit_clicked(icon, item):
    request_app_quit(0)


def install_console_quit_handlers() -> None:
    """Make Ctrl+C quit while the main thread is blocked in pystray.run().

    Python's SIGINT check does not run during pystray's native Win32 message
    loop, so Windows needs SetConsoleCtrlHandler. SIGINT still covers macOS/Linux
    and any case where the interpreter can raise KeyboardInterrupt.
    """
    global _console_ctrl_handler

    def _signal_quit(signum, frame):
        request_app_quit(130)

    signal.signal(signal.SIGINT, _signal_quit)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _signal_quit)
    if sys.platform == "win32" and hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _signal_quit)

    if sys.platform != "win32":
        return

    import ctypes

    HandlerRoutine = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
    CTRL_C_EVENT = 0
    CTRL_BREAK_EVENT = 1
    CTRL_CLOSE_EVENT = 2

    @HandlerRoutine
    def _ctrl_handler(ctrl_type):
        if ctrl_type in (CTRL_C_EVENT, CTRL_BREAK_EVENT, CTRL_CLOSE_EVENT):
            request_app_quit(130)
            return True
        return False

    _console_ctrl_handler = _ctrl_handler
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_console_ctrl_handler, True)

def _parse_args(argv=None):
    p = argparse.ArgumentParser(description="Emotiv Epoc X 2.4 GHz USB HID LSL server")
    p.add_argument(
        "--replay",
        type=Path,
        default=None,
        help="Replay .epocxwire (or .xdf) instead of opening USB HID",
    )
    p.add_argument(
        "--replay-speed",
        type=float,
        default=1.0,
        help="Replay pace factor (1.0=realtime, 0=as fast as possible)",
    )
    p.add_argument(
        "--record",
        type=Path,
        default=None,
        help="Record exact HID session (or replay stream) to .epocxwire v2",
    )
    p.add_argument(
        "--no-motion",
        action="store_true",
        help="Disable the Epoc X Motion LSL outlet",
    )
    p.add_argument(
        "--headband-position",
        choices=("top", "back"),
        default="top",
        help="Headband IMU mounting orientation ('top' default or 'back' rear-of-skull)",
    )
    p.add_argument(
        "--eeg-rate",
        type=int,
        choices=(128, 256),
        default=None,
        help="Optional USB HID Output Report 0x00 EEG sample rate (128 or 256 Hz)",
    )
    p.add_argument(
        "--eeg-bits",
        type=int,
        choices=(14, 16),
        default=None,
        help="Optional USB HID Output Report 0x00 EEG resolution (14 or 16 bits)",
    )
    p.add_argument(
        "--mems-rate",
        type=int,
        choices=(0, 32, 64, 128),
        default=None,
        help="Optional USB HID Output Report 0x00 MEMS sample rate (0, 32, 64, or 128 Hz)",
    )
    return p.parse_args(argv)


if __name__ == "__main__":
    from functools import partial

    args = _parse_args()
    loop_kwargs = dict(
        disable_motion=args.no_motion,
        headband_position=args.headband_position,
        target_eeg_rate=args.eeg_rate,
        target_eeg_bits=args.eeg_bits,
        target_mems_rate=args.mems_rate,
    )

    # Replay and/or record: foreground decode/LSL loop (no tray / single-instance lock).
    if args.replay is not None or args.record is not None:
        # Live --record alone still needs tray-free foreground so Ctrl+C closes the file.
        try:
            run_emotiv_loop(
                replay_path=args.replay,
                replay_speed=args.replay_speed,
                record_path=args.record,
                **loop_kwargs,
            )
        except KeyboardInterrupt:
            # main_loop already closes the recorder in finally; this avoids a traceback
            # if interrupt lands outside the loop.
            print("\nInterrupted.")
            sys.exit(130)
        sys.exit(0)

    _instance_lock = enforce_single_instance()
    install_console_minimize_hook()
    install_console_quit_handlers()

    _icon_normal, _icon_alert = load_tray_icons()

    menu = pystray.Menu(
        pystray.MenuItem("Toggle Console", on_toggle_clicked, default=True),
        pystray.MenuItem("Exit", on_exit_clicked)
    )
    tray_icon = pystray.Icon("emotiv_lsl", _icon_normal, TRAY_TITLE_NORMAL, menu)
    _tray_icon = tray_icon
    start_flash_thread()

    # Start Emotiv in a background thread so the main thread can run the system tray
    emotiv_thread = threading.Thread(target=partial(run_emotiv_loop, **loop_kwargs), daemon=True)
    emotiv_thread.start()

    # Start the tray icon loop (blocks the main thread)
    try:
        tray_icon.run()
    except KeyboardInterrupt:
        request_app_quit(130)
    finally:
        set_headset_alert(False)
        stop_flash_thread()
    sys.exit(_app_exit_code)
