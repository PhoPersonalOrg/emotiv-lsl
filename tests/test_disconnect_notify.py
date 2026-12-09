"""Unit tests for disconnect tone + self-dismissing tray popover (no GUI required)."""
from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Stub GUI / device deps before importing main so headless CI can load the module.
# pystray selects a native backend at import time (Gtk/AppIndicator on Linux).
_pystray_stub = types.ModuleType("pystray")
_pystray_stub.Icon = mock.MagicMock()
_pystray_stub.Menu = mock.MagicMock()
_pystray_stub.MenuItem = mock.MagicMock()
sys.modules["pystray"] = _pystray_stub

if "PIL" not in sys.modules:
    _pil = types.ModuleType("PIL")
    _pil_image = types.ModuleType("PIL.Image")
    _pil.Image = _pil_image
    sys.modules["PIL"] = _pil
    sys.modules["PIL.Image"] = _pil_image

# main imports Emotiv classes at module scope; this test only covers tray helpers.
_emotiv_pkg = types.ModuleType("emotiv_lsl")
_emotiv_epoc = types.ModuleType("emotiv_lsl.emotiv_epoc_x")
_emotiv_epoc.EmotivEpocX = mock.MagicMock()
_emotiv_wire = types.ModuleType("emotiv_lsl.epocx_wire")
_emotiv_wire.WireReplaySource = mock.MagicMock()
sys.modules["emotiv_lsl"] = _emotiv_pkg
sys.modules["emotiv_lsl.emotiv_epoc_x"] = _emotiv_epoc
sys.modules["emotiv_lsl.epocx_wire"] = _emotiv_wire

import main  # noqa: E402


class DisconnectNotifyTests(unittest.TestCase):
    def setUp(self):
        main._cancel_notify_timer()
        main._alert_active = False
        main._notify_generation = 0
        main._tray_icon = None
        main._icon_normal = None
        main._icon_alert = None

    def tearDown(self):
        main._cancel_notify_timer()
        main._alert_active = False
        main._tray_icon = None

    def _fake_icon(self):
        icon = mock.MagicMock()
        icon.HAS_NOTIFICATION = True
        icon.title = main.TRAY_TITLE_NORMAL
        return icon

    def test_rising_edge_plays_tone_and_shows_popover_once(self):
        icon = self._fake_icon()
        main._tray_icon = icon

        with mock.patch.object(main, "_play_disconnect_tone") as tone, mock.patch.object(
            main, "_flash_taskbar"
        ):
            main.set_headset_alert(True)
            main.set_headset_alert(True)  # no re-fire

            self.assertEqual(tone.call_count, 1)
            icon.notify.assert_called_once_with(
                main.DISCONNECT_NOTIFY_BODY, title=main.DISCONNECT_NOTIFY_TITLE
            )
            self.assertEqual(icon.title, main.TRAY_TITLE_DISCONNECTED)
            self.assertIsNotNone(main._notify_timer)

    def test_falling_edge_dismisses_popover(self):
        icon = self._fake_icon()
        main._tray_icon = icon

        with mock.patch.object(main, "_play_disconnect_tone"), mock.patch.object(
            main, "_flash_taskbar"
        ):
            main.set_headset_alert(True)
            self.assertTrue(main._alert_active)
            self.assertIsNotNone(main._notify_timer)

            main.set_headset_alert(False)

            self.assertFalse(main._alert_active)
            self.assertIsNone(main._notify_timer)
            icon.remove_notification.assert_called()
            self.assertEqual(icon.title, main.TRAY_TITLE_NORMAL)

    def test_auto_dismiss_removes_notification_after_timeout(self):
        icon = self._fake_icon()
        main._tray_icon = icon

        with mock.patch.object(main, "DISCONNECT_POPOVER_SEC", 0.05), mock.patch.object(
            main, "_play_disconnect_tone"
        ), mock.patch.object(main, "_flash_taskbar"):
            main.set_headset_alert(True)
            timer = main._notify_timer
            self.assertIsNotNone(timer)
            timer.join(timeout=2.0)
            self.assertFalse(timer.is_alive())
            icon.remove_notification.assert_called()
            self.assertIsNone(main._notify_timer)

    def test_play_disconnect_tone_uses_winsound_on_windows(self):
        fake_winsound = types.ModuleType("winsound")
        fake_winsound.MB_ICONEXCLAMATION = 48
        fake_winsound.MessageBeep = mock.MagicMock()

        with mock.patch.object(main.sys, "platform", "win32"), mock.patch.dict(
            sys.modules, {"winsound": fake_winsound}
        ):
            main._play_disconnect_tone()

        fake_winsound.MessageBeep.assert_called_once_with(
            fake_winsound.MB_ICONEXCLAMATION
        )

    def test_play_disconnect_tone_noop_off_windows(self):
        with mock.patch.object(main.sys, "platform", "linux"):
            # Must not raise even without winsound.
            main._play_disconnect_tone()

    def test_on_connection_change_wires_alert(self):
        with mock.patch.object(main, "set_headset_alert") as alert:
            main.on_connection_change(False)
            alert.assert_called_once_with(True)
            alert.reset_mock()
            main.on_connection_change(True)
            alert.assert_called_once_with(False)


if __name__ == "__main__":
    unittest.main()
