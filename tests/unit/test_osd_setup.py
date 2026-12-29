# SPDX-License-Identifier: GPL-2.0-only
"""Automatic setup must preserve user choices and touch only the GSX extension."""
from pathlib import Path
import runpy
import unittest

CODE = runpy.run_path(str(Path(__file__).resolve().parents[2] / "data/gsx-osd-setup"))
UUID = CODE["UUID"]


class Settings:
    def __init__(self):
        self.values = {"enabled-extensions": ["other@local"], "disabled-extensions": [],
                       "disable-user-extensions": False}
        self.locked = set()

    def get_strv(self, name):
        return self.values[name][:]

    def get_boolean(self, name):
        return self.values[name]

    def is_writable(self, name):
        return name not in self.locked


class Shell:
    def __init__(self, settings):
        self.settings = settings
        self.calls = []
        self.current_version = "50.1"
        self.current_info = {"path": CODE["EXTENSION_PATH"], "state": 6, "type": 1}
        self.accept = True
        self.during_info = lambda: None

    def version(self):
        return self.current_version

    def info(self):
        self.during_info()
        return self.current_info

    def enable(self):
        self.calls.append(UUID)
        if self.accept:
            self.settings.values["enabled-extensions"].append(UUID)
        return self.accept


class AutomaticOsd(unittest.TestCase):
    def setUp(self):
        self.settings = Settings()
        self.shell = Shell(self.settings)
        self.remembered = []

    def run_setup(self):
        return CODE["configure"](self.settings, self.shell, lambda: self.remembered.append(True))

    def test_fresh_login_enables_only_gsx_and_remembers(self):
        self.assertEqual(self.run_setup(), "done")
        self.assertEqual(self.shell.calls, [UUID])
        self.assertEqual(self.settings.values["enabled-extensions"], ["other@local", UUID])
        self.assertEqual(self.remembered, [True])

    def test_existing_enabled_or_explicitly_disabled_choice_is_preserved(self):
        for key in ("enabled-extensions", "disabled-extensions"):
            with self.subTest(key=key):
                self.setUp()
                self.settings.values[key].append(UUID)
                self.assertEqual(self.run_setup(), "done")
                self.assertEqual(self.shell.calls, [])
                self.assertEqual(self.remembered, [True])

    def test_global_off_and_locked_settings_are_not_changed(self):
        self.settings.values["disable-user-extensions"] = True
        self.assertEqual(self.run_setup(), "skip")
        self.settings.values["disable-user-extensions"] = False
        self.settings.locked.add("enabled-extensions")
        self.assertEqual(self.run_setup(), "skip")
        self.assertEqual((self.shell.calls, self.remembered), ([], []))

    def test_not_yet_discovered_retries_without_remembering_success(self):
        self.shell.current_info = {}
        self.assertEqual(self.run_setup(), "wait")
        self.assertEqual((self.shell.calls, self.remembered), ([], []))

    def test_unsupported_shell_bad_extension_and_user_override_are_not_enabled(self):
        self.shell.current_version = "51.0"
        self.assertEqual(self.run_setup(), "skip")
        self.shell.current_version = "50.1"
        for info in ({"path": CODE["EXTENSION_PATH"], "state": 3, "type": 1},
                     {"path": CODE["EXTENSION_PATH"], "state": 4, "type": 1},
                     {"path": "/user/copy", "state": 6, "type": 2},
                     {"path": CODE["EXTENSION_PATH"], "state": 6, "type": 2}):
            self.shell.current_info = info
            self.assertEqual(self.run_setup(), "skip")
        self.assertEqual((self.shell.calls, self.remembered), ([], []))

    def test_disable_choice_during_readiness_check_wins(self):
        self.shell.during_info = lambda: self.settings.values["disabled-extensions"].append(UUID)
        self.assertEqual(self.run_setup(), "done")
        self.assertEqual(self.shell.calls, [])

    def test_refused_enable_is_not_recorded_as_success(self):
        self.shell.accept = False
        self.assertEqual(self.run_setup(), "skip")
        self.assertEqual(self.remembered, [])

    def test_true_reply_without_saved_preference_is_not_success(self):
        self.shell.enable = lambda: True
        self.assertEqual(self.run_setup(), "skip")
        self.assertEqual(self.remembered, [])
