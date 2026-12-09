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
