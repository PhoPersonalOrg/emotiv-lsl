"""Offline tests for USB-missing wait/retry (no headset required)."""
from __future__ import annotations

import io
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from emotiv_lsl.emotiv_epoc_x import EmotivEpocX, aes_key_epocx_mode, serial_bytes_hid
from emotiv_lsl.epocx_wire import (
    DEFAULT_SERIAL,
    WireFile,
    WireHeader,
    WirePacket,
    WireReplaySource,
    encode_eeg_wire,
    write_wire_file,
)
from emotiv_lsl.hid_device import (
    HEADSET_WAITING_MSG,
    USB_RECEIVER_FOUND_MSG,
    USB_RECEIVER_WAITING_MSG,
    EmotivUsbReceiverNotFound,
    EmotivUsbWaitCancelled,
    find_emotiv_hid_device,
    wait_for_emotiv_hid_device,
)


LIVE_SERIAL = "UD20240731007676"
FEATURE_HEADSET_ON = bytes.fromhex("00202006ff0720e50202e92b018000102010")
FEATURE_HEADSET_OFF = bytes.fromhex("00202006ff0000e50202e92b018000102010")

EEG_DEVICE = {
    "path": b"emotiv-eeg-path",
    "vendor_id": 0x1234,
    "product_id": 0xED02,
    "usage_page": 0xFFFF,
    "usage": 2,
    "interface_number": 1,
    "serial_number": LIVE_SERIAL,
    "manufacturer_string": "Emotiv",
    "product_string": "EEG Signals",
}


class FakeHid:
    def __init__(self, reads, feature_report):
        self._reads = list(reads)
        self.feature_report = feature_report
        self.closed = False

    def get_feature_report(self, report_id, length):
        del report_id
        raw = self.feature_report
        return raw[:length] if length and len(raw) > length else raw

    def read(self, max_length, timeout_ms=None):
        del max_length, timeout_ms
        if not self._reads:
            raise KeyboardInterrupt()
        item = self._reads.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self):
        self.closed = True


def _v2_eeg_payload(serial: str = LIVE_SERIAL) -> bytes:
    key = aes_key_epocx_mode(serial_bytes_hid(serial))
    return encode_eeg_wire(0, [100.0 + i for i in range(14)], key, cq=8)


class TestUsbDiscoveryWait(unittest.TestCase):
    def test_find_raises_dedicated_missing_receiver_error(self):
        with mock.patch("emotiv_lsl.hid_device.list_emotiv_hid_devices", return_value=[]):
            with self.assertRaises(EmotivUsbReceiverNotFound) as ctx:
                find_emotiv_hid_device()
        self.assertIn("Emotiv USB receiver not found", str(ctx.exception))

    def test_wait_prints_once_then_returns_when_receiver_appears(self):
        calls = {"n": 0}

        def _list():
            calls["n"] += 1
            return [] if calls["n"] < 3 else [EEG_DEVICE]

        buf = io.StringIO()
        with mock.patch("emotiv_lsl.hid_device.list_emotiv_hid_devices", side_effect=_list), mock.patch(
            "emotiv_lsl.hid_device._wait_or_cancel", return_value=None
        ), mock.patch("sys.stdout", buf):
            device = wait_for_emotiv_hid_device(poll_interval_sec=0)
        out = buf.getvalue()
        self.assertEqual(device["serial_number"], LIVE_SERIAL)
        self.assertEqual(out.count(USB_RECEIVER_WAITING_MSG), 1)
        self.assertIn(USB_RECEIVER_FOUND_MSG, out)
        self.assertNotIn("Traceback", out)
        self.assertNotIn("Exception", out)

    def test_wait_honors_stop_event(self):
        stop = threading.Event()
        stop.set()
        with mock.patch("emotiv_lsl.hid_device.list_emotiv_hid_devices", return_value=[]):
            with self.assertRaises(EmotivUsbWaitCancelled):
                wait_for_emotiv_hid_device(stop_event=stop, poll_interval_sec=0)


class TestLiveConstructionWithoutUsb(unittest.TestCase):
    def test_construct_without_serial_does_not_touch_hid(self):
        with mock.patch(
            "emotiv_lsl.hid_device.find_emotiv_hid_device",
            side_effect=AssertionError("HID lookup should be deferred"),
        ):
            headset = EmotivEpocX()
        self.assertIsNone(headset.cipher)
        self.assertIsNone(headset.serial_number)

    def test_headset_wait_applies_feature_report_when_powered_on(self):
        headset = EmotivEpocX()
        headset.serial_number = LIVE_SERIAL
        hid = FakeHid([], FEATURE_HEADSET_OFF)
        reads = {"n": 0}

        def _feature(report_id, length):
            del report_id
            reads["n"] += 1
            raw = FEATURE_HEADSET_OFF if reads["n"] < 3 else FEATURE_HEADSET_ON
            hid.feature_report = raw
            return raw[:length] if length and len(raw) > length else raw

        hid.get_feature_report = _feature
        buf = io.StringIO()
        with mock.patch("emotiv_lsl.hid_device._wait_or_cancel", return_value=None), mock.patch(
            "sys.stdout", buf
        ):
            cfg = headset.wait_for_usb_headset(hid, poll_interval_sec=0)
        self.assertIsNotNone(cfg)
        self.assertEqual(cfg.headset_fw, 0x0720)
        self.assertEqual(headset.headset_serial, "E50202E9")
        self.assertIn(HEADSET_WAITING_MSG, buf.getvalue())
        self.assertIsNotNone(headset.cipher)


class TestMainLoopUsbHotplug(unittest.TestCase):
    def _run_live_loop(self, enumerate_side_effect, hid_factory):
        headset = EmotivEpocX(enable_electrode_quality_stream=False, enable_motion_data=False)
        opened = []

        def _open(device):
            handle = hid_factory()
            opened.append(handle)
            return handle

        buf = io.StringIO()
        with mock.patch("hid.enumerate", side_effect=enumerate_side_effect), mock.patch(
            "emotiv_lsl.hid_device.open_emotiv_hid_device", side_effect=_open
        ), mock.patch("emotiv_lsl.hid_device._wait_or_cancel", return_value=None), mock.patch(
            "sys.stdout", buf
        ):
            headset.main_loop()
        return headset, opened, buf.getvalue()

    def test_missing_usb_waits_then_streams_after_plug_in(self):
        calls = {"n": 0}

        def _enumerate():
            calls["n"] += 1
            return [] if calls["n"] < 3 else [EEG_DEVICE]

        payload = _v2_eeg_payload()

        def _hid():
            return FakeHid([payload], FEATURE_HEADSET_ON)

        headset, opened, out = self._run_live_loop(_enumerate, _hid)
        self.assertTrue(opened)
        self.assertEqual(headset.serial_number, LIVE_SERIAL)
        self.assertIsNotNone(headset.cipher)
        self.assertIn(USB_RECEIVER_WAITING_MSG, out)
        self.assertIn(USB_RECEIVER_FOUND_MSG, out)
        self.assertIn("crypto_key:", out)
        self.assertNotIn("Traceback", out)
        self.assertNotIn("Exception in thread", out)

    def test_headset_off_waits_then_applies_feature_report(self):
        payload = _v2_eeg_payload()
        feature_reads = {"n": 0}

        class HeadsetOffThenOn(FakeHid):
            def get_feature_report(self, report_id, length):
                del report_id
                feature_reads["n"] += 1
                # on_hid_device_opened reads 32 then 18; keep headset off until wait loop.
                raw = FEATURE_HEADSET_OFF if feature_reads["n"] <= 4 else FEATURE_HEADSET_ON
                return raw[:length] if length and len(raw) > length else raw

        def _hid():
            return HeadsetOffThenOn([payload], FEATURE_HEADSET_OFF)

        headset, _opened, out = self._run_live_loop(lambda: [EEG_DEVICE], _hid)
        self.assertEqual(headset.headset_fw, 0x0720)
        self.assertIn(HEADSET_WAITING_MSG, out)
        self.assertIn("crypto_key:", out)

    def test_hid_read_error_reopens_instead_of_killing_loop(self):
        payload = _v2_eeg_payload()
        handles = {"n": 0}

        def _hid():
            handles["n"] += 1
            if handles["n"] == 1:
                return FakeHid([OSError("device disconnected")], FEATURE_HEADSET_ON)
            return FakeHid([payload], FEATURE_HEADSET_ON)

        headset, opened, out = self._run_live_loop(lambda: [EEG_DEVICE], _hid)
        self.assertGreaterEqual(len(opened), 2)
        self.assertTrue(opened[0].closed)
        self.assertEqual(headset.serial_number, LIVE_SERIAL)
        self.assertIn("HID read error", out)
        self.assertNotIn("Traceback", out)

    def test_replay_starts_without_usb(self):
        key = aes_key_epocx_mode(serial_bytes_hid(DEFAULT_SERIAL))
        payload = encode_eeg_wire(0, [50.0 + i for i in range(14)], key, cq=5)
        wire = WireFile(
            header=WireHeader(serial=DEFAULT_SERIAL, serial_source="hid"),
            packets=[WirePacket(rel_ns=0, payload=payload)],
        )
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "replay.epocxwire"
            write_wire_file(path, wire)
            src = WireReplaySource.from_path(path, speed=0.0)
            headset = EmotivEpocX(
                enable_motion_data=False,
                enable_electrode_quality_stream=False,
                replay_source=src,
                replay_speed=0.0,
            )
            src.apply_serial_to(headset)
            with mock.patch(
                "hid.enumerate",
                side_effect=AssertionError("replay must not enumerate USB HID"),
            ):
                headset.main_loop()
        self.assertEqual(headset.serial_number, DEFAULT_SERIAL)
        self.assertIsNotNone(headset.cipher)


if __name__ == "__main__":
    unittest.main()
