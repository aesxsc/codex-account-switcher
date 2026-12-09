from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication
except ImportError:  # pragma: no cover
    QApplication = None

from helpers import TempDir, make_profile, make_store, seed_store


@unittest.skipIf(QApplication is None, "PyQt6 is not installed")
class GuiSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_window_renders_usage_progress_bars(self):
        from codex_account_switcher.gui import MainWindow, UsageBar
        from codex_account_switcher.service import AccountService

        with TempDir() as root:
            store = make_store(root)
            profile = make_profile("acct-1", "a@example.com")
            seed_store(store, [profile])
            store.merge_usage_cache(
                [
                    {
                        "profileID": profile.id,
                        "usage": {
                            "remainingPercent": 71,
                            "resetsAt": "2030-01-02T03:04:05Z",
                            "fiveHourRemainingPercent": 42,
                            "fiveHourResetsAt": "2030-01-01T03:04:05Z",
                        },
                        "fetchedAt": "2030-01-01T00:00:00Z",
                    }
                ]
            )
            service = AccountService(store)
            service.load()
            service.update_settings(shows_five_hour_usage=True)
            window = MainWindow(service, tray_enabled=False)
            window.show()
            self.app.processEvents()
            bars = [bar for bar in window.findChildren(UsageBar) if bar.isVisible()]
            self.assertEqual(len(bars), 2)
            window._force_quit = True
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_window_renders_accounts_and_screenshot(self):
        from codex_account_switcher.gui import MainWindow
        from codex_account_switcher.service import AccountService

        with TempDir() as root:
            store = make_store(root)
            first = make_profile("acct-1", "a@example.com", display_name="Work")
            second = make_profile("acct-2", "b@example.com", display_name="Personal")
            seed_store(store, [first, second])
            service = AccountService(store)
            service.load()
            window = MainWindow(service, tray_enabled=False)
            window.show()
            self.app.processEvents()
            pixmap = window.grab()
            self.assertFalse(pixmap.isNull())
            self.assertGreaterEqual(pixmap.width(), 400)
            self.assertGreater(pixmap.height(), 300)
            self.assertIn("a@example.com", window.subtitle.text())
            window._force_quit = True
            window.close()
            window.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
