"""Тесты разбора вывода adb."""

from __future__ import annotations

import unittest

from android_test_helper.adb_client import AdbClient, AdbError
from android_test_helper.helper_client import HELPER_SERVICE
from android_test_helper.adb_parsing import (
    parse_devices,
    parse_getevent_capabilities,
    parse_package_dump,
    parse_packages,
    parse_surface_orientation,
    parse_wm_size,
)
from android_test_helper.models import AndroidInfo, AppInfo, DisplayInfo

DEVICES_OUTPUT = """List of devices attached
emulator-5554          device product:sdk_gphone64_x86_64 model:sdk_gphone64_x86_64 device:emu64xa transport_id:1
emulator-5556          offline transport_id:2
R58N12345              unauthorized usb:1-1 transport_id:3
"""

CAPABILITIES = """add device 1: /dev/input/event0
  bus:      0019
  name:     "qwerty2"
  events:
    KEY (0001): KEY_A KEY_B
add device 2: /dev/input/event2
  name:     "goldfish_touch"
  events:
    KEY (0001): BTN_TOUCH
    ABS (0003): ABS_X : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
                ABS_Y : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
                ABS_MT_SLOT : value 0, min 0, max 9, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_X : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_Y : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
                ABS_MT_TRACKING_ID : value 0, min 0, max 65535, fuzz 0, flat 0, resolution 0
  input props:
    INPUT_PROP_DIRECT
add device 3: /dev/input/event3
  name:     "gpio-keys"
  events:
    KEY (0001): KEY_VOLUMEUP KEY_VOLUMEDOWN
"""

PACKAGE_DUMP = """Packages:
  Package [com.example.app] (a1b2c3):
    userId=10123
    pkg=Package{4d5e6f com.example.app}
    codePath=/data/app/~~abc/com.example.app-xyz
    versionCode=45 minSdk=24 targetSdk=35
    versionName=1.2.3
    flags=[ HAS_CODE ALLOW_CLEAR_USER_DATA ]
"""


class ParseDevicesTests(unittest.TestCase):
    def test_devices(self) -> None:
        devices = parse_devices(DEVICES_OUTPUT)
        self.assertEqual([device.serial for device in devices], ["emulator-5554", "emulator-5556", "R58N12345"])
        self.assertTrue(devices[0].is_online)
        self.assertEqual(devices[0].model, "sdk_gphone64_x86_64")
        self.assertEqual(devices[1].state, "offline")
        self.assertFalse(devices[1].is_online)
        self.assertEqual(devices[2].state, "unauthorized")

    def test_empty_output(self) -> None:
        self.assertEqual(parse_devices("List of devices attached\n\n"), [])


class ScreenParsingTests(unittest.TestCase):
    def test_physical_wm_size(self) -> None:
        self.assertEqual(parse_wm_size("Physical size: 1080x2400\n"), (1080, 2400))

    def test_override_wm_size_wins(self) -> None:
        output = "Physical size: 1080x2400\nOverride size: 720x1600\n"
        self.assertEqual(parse_wm_size(output), (720, 1600))

    def test_missing_wm_size(self) -> None:
        self.assertIsNone(parse_wm_size(""))

    def test_surface_orientation(self) -> None:
        self.assertEqual(parse_surface_orientation("  SurfaceOrientation: 1\n"), 1)
        self.assertEqual(parse_surface_orientation("  SurfaceOrientation: 3\n"), 3)

    def test_window_rotation_fallback(self) -> None:
        self.assertEqual(parse_surface_orientation("mCurrentRotation=ROTATION_2\n"), 2)

    def test_orientation_defaults_to_zero(self) -> None:
        self.assertEqual(parse_surface_orientation("no rotation info"), 0)

    def test_display_info_swaps_dimensions_when_rotated(self) -> None:
        display = DisplayInfo(1080, 2400, rotation=1)
        self.assertEqual((display.width, display.height), (2400, 1080))
        portrait = DisplayInfo(1080, 2400, rotation=0)
        self.assertEqual((portrait.width, portrait.height), (1080, 2400))


class TouchCapabilitiesTests(unittest.TestCase):
    def test_selects_multitouch_touchscreen(self) -> None:
        touch = parse_getevent_capabilities(CAPABILITIES)
        assert touch is not None
        self.assertEqual(touch.device_path, "/dev/input/event2")
        self.assertEqual(touch.name, "goldfish_touch")
        self.assertEqual((touch.x_min, touch.x_max), (0, 32767))
        self.assertEqual((touch.y_min, touch.y_max), (0, 32767))
        self.assertEqual(touch.x_axis_name, "ABS_MT_POSITION_X")
        self.assertEqual(touch.y_axis_name, "ABS_MT_POSITION_Y")

    def test_falls_back_to_single_touch_axes(self) -> None:
        output = """add device 1: /dev/input/event1
  name:     "touchscreen"
  events:
    ABS (0003): ABS_X : value 0, min 0, max 1079, fuzz 0, flat 0, resolution 0
                ABS_Y : value 0, min 0, max 2399, fuzz 0, flat 0, resolution 0
"""
        touch = parse_getevent_capabilities(output)
        assert touch is not None
        self.assertEqual(touch.x_axis_name, "ABS_X")
        self.assertEqual((touch.x_max, touch.y_max), (1079, 2399))

    def test_returns_none_without_touchscreen(self) -> None:
        self.assertIsNone(parse_getevent_capabilities(CAPABILITIES.split("add device 2")[0]))
        self.assertIsNone(parse_getevent_capabilities("Permission denied"))

    def test_ignores_zero_ranges(self) -> None:
        output = """add device 1: /dev/input/event1
  name:     "broken"
  events:
    ABS (0003): ABS_MT_POSITION_X : value 0, min 0, max 0, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_Y : value 0, min 0, max 0, fuzz 0, flat 0, resolution 0
"""
        self.assertIsNone(parse_getevent_capabilities(output))


class PackageParsingTests(unittest.TestCase):
    def test_parse_version_and_build(self) -> None:
        info = parse_package_dump(PACKAGE_DUMP, "com.example.app")
        self.assertEqual(
            info,
            AppInfo(package="com.example.app", version_name="1.2.3", version_code="45"),
        )

    def test_missing_package_raises(self) -> None:
        with self.assertRaises(ValueError):
            parse_package_dump(PACKAGE_DUMP, "com.other.app")

    def test_package_dump_without_version_raises(self) -> None:
        with self.assertRaises(ValueError):
            parse_package_dump("Packages:\n  Package [com.example.app] (abc):\n", "com.example.app")

    def test_parse_packages(self) -> None:
        output = "package:com.example.app\npackage:com.example.beta\njunk\npackage:\n"
        self.assertEqual(parse_packages(output), ["com.example.app", "com.example.beta"])


class FakeAdbClient(AdbClient):
    def __init__(self, responses: dict[tuple[str, ...], str]) -> None:
        super().__init__("adb")
        self.responses = responses
        self.calls: list[tuple[tuple[str, ...], str | None]] = []

    def _run_text(self, args, serial=None, timeout=None):  # type: ignore[override]
        self.calls.append((tuple(args), serial))
        return self.responses.get(tuple(args), "")


class AdbClientTests(unittest.TestCase):
    def test_get_android_info(self) -> None:
        client = FakeAdbClient(
            {
                ("shell", "getprop", "ro.build.version.release"): "15\n",
                ("shell", "getprop", "ro.build.version.sdk"): "35\n",
                ("shell", "getprop", "ro.product.model"): "sdk_gphone64_x86_64\n",
            }
        )
        self.assertEqual(
            client.get_android_info("emulator-5554"),
            AndroidInfo(version="15", api_level="35", model="sdk_gphone64_x86_64"),
        )

    def test_get_app_info(self) -> None:
        client = FakeAdbClient({("shell", "dumpsys", "package", "com.example.app"): PACKAGE_DUMP})
        info = client.get_app_info("emulator-5554", "com.example.app")
        self.assertEqual(info.version_name, "1.2.3")
        self.assertEqual(info.version_code, "45")

    def test_get_app_info_invalid_package_rejected_before_adb_call(self) -> None:
        client = FakeAdbClient({})
        with self.assertRaises(AdbError):
            client.get_app_info("emulator-5554", "com.example.app; rm -rf /")
        self.assertEqual(client.calls, [])

    def test_get_app_info_not_found_raises_adb_error(self) -> None:
        client = FakeAdbClient({("shell", "dumpsys", "package", "com.missing.app"): "Unable to find package"})
        with self.assertRaises(AdbError) as ctx:
            client.get_app_info("emulator-5554", "com.missing.app")
        self.assertIn("не найдено", str(ctx.exception))

    def test_get_display_info(self) -> None:
        client = FakeAdbClient(
            {
                ("shell", "wm", "size"): "Physical size: 1080x2400\n",
                ("shell", "dumpsys", "input"): "  SurfaceOrientation: 1\n",
            }
        )
        display = client.get_display_info("emulator-5554")
        self.assertEqual(display, DisplayInfo(1080, 2400, rotation=1))

    def test_list_packages(self) -> None:
        client = FakeAdbClient({("shell", "pm", "list", "packages", "-3"): "package:com.b.app\npackage:com.a.app\n"})
        self.assertEqual(client.list_packages("emulator-5554"), ["com.a.app", "com.b.app"])

    def test_dump_ui_hierarchy_runs_uiautomator_and_reads_xml(self) -> None:
        xml = "<?xml version='1.0'?><hierarchy><node bounds=\"[0,0][10,10]\" /></hierarchy>"
        client = FakeAdbClient(
            {
                (
                    "shell",
                    "uiautomator",
                    "dump",
                    "/sdcard/ath_ui_dump.xml",
                ): "UI hierchary dumped to: /sdcard/ath_ui_dump.xml\n",
                ("shell", "cat", "/sdcard/ath_ui_dump.xml"): xml,
            }
        )
        self.assertEqual(client.dump_ui_hierarchy("emulator-5554"), xml)
        self.assertEqual(
            [call[0] for call in client.calls],
            [
                ("shell", "uiautomator", "dump", "/sdcard/ath_ui_dump.xml"),
                ("shell", "cat", "/sdcard/ath_ui_dump.xml"),
            ],
        )

    def test_install_apk_runs_adb_install(self) -> None:
        apk = r"C:\tmp\AthAccessibilityHelper-1.0.apk"
        client = FakeAdbClient({("install", "-r", apk): "Performing Streamed Install\nSuccess\n"})
        self.assertIn("Success", client.install_apk("emulator-5554", apk))
        self.assertEqual(client.calls, [(("install", "-r", apk), "emulator-5554")])

    def test_enable_helper_service_adds_service_and_enables_accessibility(self) -> None:
        client = FakeAdbClient(
            {
                (
                    "shell",
                    "settings",
                    "get",
                    "secure",
                    "enabled_accessibility_services",
                ): "null\n",
            }
        )
        client.enable_helper_service("emulator-5554")
        self.assertEqual(
            [call[0] for call in client.calls],
            [
                (
                    "shell",
                    "settings",
                    "get",
                    "secure",
                    "enabled_accessibility_services",
                ),
                (
                    "shell",
                    "settings",
                    "put",
                    "secure",
                    "enabled_accessibility_services",
                    HELPER_SERVICE,
                ),
                ("shell", "settings", "put", "secure", "accessibility_enabled", "1"),
            ],
        )
        self.assertTrue(all(call[1] == "emulator-5554" for call in client.calls))

    def test_enable_helper_service_keeps_other_services(self) -> None:
        other = "com.example.other/com.example.other.Accessibility"
        client = FakeAdbClient(
            {
                (
                    "shell",
                    "settings",
                    "get",
                    "secure",
                    "enabled_accessibility_services",
                ): f"{other}:{HELPER_SERVICE}\n",
            }
        )
        client.enable_helper_service("emulator-5554")
        put_calls = [
            call for call in client.calls if call[0][:4] == (
                "shell",
                "settings",
                "put",
                "secure",
            )
        ]
        self.assertEqual(
            put_calls[0][0][-1],
            f"{other}:{HELPER_SERVICE}",
        )

    def test_start_logcat_command(self) -> None:
        captured: list[list[str]] = []

        class FakePopen:
            def __init__(self, command, **kwargs):
                captured.append(list(command))
                self.stdout = None

        client = AdbClient("adb", popen_factory=FakePopen)
        client.start_logcat("emulator-5554")
        self.assertEqual(
            captured,
            [
                [
                    "adb",
                    "-s",
                    "emulator-5554",
                    "shell",
                    "logcat",
                    "-v",
                    "threadtime",
                    "-T",
                    "1",
                ]
            ],
        )

    def test_start_uiautomator_events_command(self) -> None:
        captured: list[list[str]] = []

        class FakePopen:
            def __init__(self, command, **kwargs):
                captured.append(list(command))
                self.stdout = None

        client = AdbClient("adb", popen_factory=FakePopen)
        client.start_uiautomator_events("emulator-5554")
        self.assertEqual(
            captured,
            [
                [
                    "adb",
                    "-s",
                    "emulator-5554",
                    "shell",
                    "uiautomator",
                    "events",
                ]
            ],
        )


if __name__ == "__main__":
    unittest.main()
