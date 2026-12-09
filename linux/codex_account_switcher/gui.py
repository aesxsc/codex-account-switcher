from __future__ import annotations

import os
import sys
import threading
import webbrowser
from pathlib import Path
from PyQt6.QtCore import QObject, QPoint, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QDesktopServices, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import APP_ID, APP_NAME, SwitcherError, __version__, autostart
from .codex_rpc import find_codex
from .model import L10n, format_day, format_timestamp, now_utc, parse_datetime
from .paths import icon_path
from .service import AccountRow, AccountService
from .windows_import import describe_report, find_windows_store

SINGLE_INSTANCE_NAME = f"{APP_ID}-{os.getuid()}"
REFRESH_INTERVAL_MS = 5 * 60 * 1000


def _t(service: AccountService, key: str) -> str:
    return L10n.string(key, service.settings.resolved_language())


def _tf(service: AccountService, key: str, *values: object) -> str:
    return L10n.format(key, service.settings.resolved_language(), *values)


def build_icon() -> QIcon:
    path = icon_path()
    if path is not None:
        icon = QIcon(str(path))
        if not icon.isNull():
            return icon
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor("#2563eb"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(2, 2, 60, 60, 16, 16)
    painter.setPen(QColor("#ffffff"))
    font = QFont()
    font.setPixelSize(38)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, "C")
    painter.end()
    return QIcon(pixmap)


def _tray_icon(base: QIcon, percent: int | None) -> QIcon:
    if percent is None:
        return base
    sizes = [64, 48, 32, 22]
    pixmap = base.pixmap(64, 64)
    if pixmap.isNull():
        return base
    pixmap.setDevicePixelRatio(1.0)
    canvas = QPixmap(pixmap.size())
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.drawPixmap(0, 0, pixmap)
    text = f"{max(0, min(100, percent))}%"
    font = QFont()
    font.setPixelSize(18 if len(text) <= 3 else 14)
    font.setBold(True)
    painter.setFont(font)
    metrics = painter.fontMetrics()
    width = metrics.horizontalAdvance(text) + 8
    height = metrics.height() + 2
    x = canvas.width() - width - 1
    y = canvas.height() - height - 1
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(37, 99, 235, 235))
    painter.drawRoundedRect(x, y, width, height, 5, 5)
    painter.setPen(QColor("#ffffff"))
    painter.drawText(x, y, width, height, Qt.AlignmentFlag.AlignCenter, text)
    painter.end()
    result = QIcon()
    for size in sizes:
        result.addPixmap(canvas.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
    return result


def codex_running() -> bool:
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            state = (entry / "stat").read_text(encoding="utf-8", errors="replace").split(") ", 1)[-1][:1]
            argv = [
                part.decode("utf-8", "replace")
                for part in (entry / "cmdline").read_bytes().split(b"\0")
                if part
            ]
        except OSError:
            continue
        if comm not in ("codex", "codex-cli") or state == "Z":
            continue
        joined = " ".join(argv)
        if "app-server" in joined or "code-mode-host" in joined or "exec-server" in joined:
            continue
        return True
    return False


class Bridge(QObject):
    refresh_finished = pyqtSignal(dict, str)
    refresh_progress = pyqtSignal(str, int, int)
    login_finished = pyqtSignal(object)
    login_failed = pyqtSignal(str)
    low_usage = pyqtSignal(str, str)
    auto_reset_error = pyqtSignal(str)


class ElidedLabel(QLabel):
    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._full_text = text
        self._applying = False
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        self.setText(text)
        self.setToolTip(text)

    def set_full_text(self, text: str) -> None:
        self._full_text = text
        self.setToolTip(text)
        self._apply()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._apply()

    def _apply(self) -> None:
        if self._applying:
            return
        width = max(20, self.width())
        elided = self.fontMetrics().elidedText(
            self._full_text, Qt.TextElideMode.ElideRight, width
        )
        if elided == self.text():
            return
        self._applying = True
        try:
            self.setText(elided)
        finally:
            self._applying = False


class UsageBar(QWidget):
    def __init__(self, label: str, percent: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        value = max(0, min(100, int(percent)))
        level = "success" if value >= 50 else ("warning" if value >= 20 else "critical")
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        name = QLabel(label)
        name.setObjectName("barLabel")
        name.setFixedWidth(18)
        layout.addWidget(name)
        bar = QProgressBar()
        bar.setObjectName("usageBar")
        bar.setRange(0, 100)
        bar.setValue(value)
        bar.setTextVisible(False)
        bar.setFixedHeight(7)
        bar.setProperty("level", level)
        bar.setToolTip(f"{label}: {value}%")
        bar.setAccessibleName(f"{label} {value}%")
        bar.setMinimumWidth(0)
        bar.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        layout.addWidget(bar, 1)
        amount = QLabel(f"{value}%")
        amount.setObjectName("barValue")
        amount.setFixedWidth(38)
        amount.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(amount)


class SettingsDialog(QDialog):
    def __init__(self, window: "MainWindow") -> None:
        super().__init__(window)
        self.window = window
        self.service = window.service
        self.setWindowTitle(_t(self.service, "settings"))
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(14)

        general = QGroupBox(_t(self.service, "settings_general"))
        general_form = QFormLayout(general)
        self.launch = QCheckBox(_t(self.service, "launch_at_login"))
        self.launch.setChecked(autostart.is_enabled())
        self.launch.toggled.connect(self._launch_toggled)
        general_form.addRow(self.launch)
        self.percentage = QCheckBox(_t(self.service, "show_tray_percentage"))
        self.percentage.setChecked(self.service.settings.shows_menu_bar_percentage)
        self.percentage.toggled.connect(self._percentage_toggled)
        general_form.addRow(self.percentage)
        self.five_hour = QCheckBox(_t(self.service, "show_five_hour_usage"))
        self.five_hour.setChecked(self.service.settings.shows_five_hour_usage)
        self.five_hour.toggled.connect(self._five_hour_toggled)
        general_form.addRow(self.five_hour)
        self.usage_window = QComboBox()
        self.usage_window.addItem(_t(self.service, "five_hour"), "fiveHour")
        self.usage_window.addItem(_t(self.service, "weekly"), "weekly")
        self.usage_window.setCurrentIndex(
            0 if self.service.settings.status_bar_usage_window == "fiveHour" else 1
        )
        self.usage_window.currentIndexChanged.connect(self._usage_window_changed)
        general_form.addRow(_t(self.service, "status_bar_usage_window"), self.usage_window)
        self.language = QComboBox()
        for code, label in (
            ("system", "system_default"),
            ("english", "english"),
            ("simplifiedChinese", "simplified_chinese"),
            ("italian", "italian"),
        ):
            self.language.addItem(_t(self.service, label), code)
            if self.service.settings.language == code:
                self.language.setCurrentIndex(self.language.count() - 1)
        self.language.currentIndexChanged.connect(self._language_changed)
        general_form.addRow(_t(self.service, "language"), self.language)
        layout.addWidget(general)

        automation = QGroupBox(_t(self.service, "settings_automation"))
        automation_form = QFormLayout(automation)
        self.low_usage = QComboBox()
        self.low_usage.addItem(_t(self.service, "low_usage_off"), None)
        for percent in range(1, 100):
            self.low_usage.addItem(f"{percent}%", percent)
        threshold = self.service.settings.low_usage_threshold
        index = self.low_usage.findData(threshold)
        self.low_usage.setCurrentIndex(index if index >= 0 else 0)
        self.low_usage.currentIndexChanged.connect(self._low_usage_changed)
        automation_form.addRow(_t(self.service, "low_usage_reminder"), self.low_usage)
        self.auto_reset = QCheckBox(_t(self.service, "auto_reset"))
        self.auto_reset.setChecked(self.service.settings.auto_reset_enabled)
        self.auto_reset.toggled.connect(self._auto_reset_toggled)
        automation_form.addRow(self.auto_reset)
        hint = QLabel(_t(self.service, "auto_reset_hint"))
        hint.setWordWrap(True)
        hint.setObjectName("muted")
        automation_form.addRow(hint)
        open_log = QPushButton(_t(self.service, "open_reset_log"))
        open_log.clicked.connect(self._open_log)
        automation_form.addRow(open_log)
        layout.addWidget(automation)

        about = QGroupBox(_t(self.service, "about"))
        about_form = QFormLayout(about)
        about_form.addRow(_t(self.service, "version"), QLabel(__version__))
        data_path = QLineEdit(str(self.service.store.base))
        data_path.setReadOnly(True)
        about_form.addRow(_t(self.service, "data_folder"), data_path)
        try:
            codex = str(find_codex())
        except Exception:
            codex = _t(self.service, "not_found")
        codex_label = QLabel(codex)
        codex_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        codex_label.setWordWrap(True)
        about_form.addRow(_t(self.service, "codex_cli"), codex_label)
        open_data = QPushButton(_t(self.service, "data_folder"))
        open_data.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.service.store.base)))
        )
        about_form.addRow(open_data)
        layout.addWidget(about)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(_t(self.service, "close"))
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)

    def _launch_toggled(self, enabled: bool) -> None:
        try:
            autostart.set_enabled(enabled)
        except Exception as error:
            QMessageBox.warning(self, _t(self.service, "operation_failed"), str(error))
            self.launch.blockSignals(True)
            self.launch.setChecked(not enabled)
            self.launch.blockSignals(False)
            return
        self.window._settings_changed()

    def _percentage_toggled(self, enabled: bool) -> None:
        self.service.update_settings(shows_menu_bar_percentage=enabled)
        self.window._settings_changed()

    def _five_hour_toggled(self, enabled: bool) -> None:
        self.service.update_settings(shows_five_hour_usage=enabled)
        self.window._settings_changed()

    def _usage_window_changed(self, index: int) -> None:
        value = self.usage_window.itemData(index)
        if isinstance(value, str):
            self.service.update_settings(status_bar_usage_window=value)
            self.window._settings_changed()

    def _low_usage_changed(self, index: int) -> None:
        value = self.low_usage.itemData(index)
        self.service.set_low_usage_threshold(value)
        self.window._settings_changed()

    def _language_changed(self, index: int) -> None:
        value = self.language.itemData(index)
        if isinstance(value, str):
            self.service.set_language(value)
            self.window._settings_changed()
            self.window._language_changed()

    def _auto_reset_toggled(self, enabled: bool) -> None:
        try:
            self.service.set_auto_reset_enabled(enabled)
        except Exception as error:
            QMessageBox.warning(self, _t(self.service, "operation_failed"), str(error))
            return
        self.window._settings_changed()
        if enabled:
            if self.window._refreshing:
                self.window._pending_reset = True
            else:
                self.window._start_refresh(manual=False)
        else:
            self.window._schedule_reset_check()

    def _open_log(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.service.store.base)))


class MainWindow(QWidget):
    def __init__(
        self, service: AccountService, *, hidden: bool = False, tray_enabled: bool = True
    ) -> None:
        super().__init__()
        self.service = service
        self.hidden_startup = hidden
        self.tray_enabled = tray_enabled
        self.bridge = Bridge(self)
        self._force_quit = False
        self._busy = False
        self._refreshing = False
        self._refresh_cancel = threading.Event()
        self._closing = threading.Event()
        self._threads: set[threading.Thread] = set()
        self._manual_refresh = False
        self._pending_reset = False
        self._login_cancel: threading.Event | None = None
        self._login_progress: QProgressDialog | None = None
        self._tray_hint_shown = False
        self._settings_dialog: SettingsDialog | None = None
        self._reset_timer = QTimer(self)
        self._reset_timer.setSingleShot(True)
        self._reset_timer.timeout.connect(self._reset_timer_fired)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(REFRESH_INTERVAL_MS)
        self._refresh_timer.timeout.connect(lambda: self._start_refresh(manual=False))
        self._refresh_timer.start()

        self.setWindowIcon(build_icon())
        self.setWindowTitle(APP_NAME)
        self.setMinimumWidth(440)
        self.resize(480, 660)
        self._build_ui()
        self._setup_tray()
        self._wire_service()

        self.bridge.refresh_finished.connect(self._on_refresh_finished)
        self.bridge.refresh_progress.connect(self._on_refresh_progress)
        self.bridge.login_finished.connect(self._on_login_finished)
        self.bridge.login_failed.connect(self._on_login_failed)
        self.bridge.low_usage.connect(self._on_low_usage)
        self.bridge.auto_reset_error.connect(self._on_auto_reset_error)

        self._render()
        self._schedule_reset_check()
        QTimer.singleShot(1500, self._initial_refresh)
        if not hidden or self.tray is None:
            self._show_window()

    # UI setup ---------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 16)
        outer.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(12)
        icon_label = QLabel()
        icon_label.setPixmap(build_icon().pixmap(44, 44))
        icon_label.setFixedSize(44, 44)
        header.addWidget(icon_label)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        title = QLabel(APP_NAME)
        title.setObjectName("appTitle")
        titles.addWidget(title)
        self.subtitle = QLabel("")
        self.subtitle.setObjectName("muted")
        titles.addWidget(self.subtitle)
        header.addLayout(titles, 1)
        self.settings_button = QToolButton()
        self.settings_button.setText("⚙")
        self.settings_button.setToolTip(_t(self.service, "settings"))
        self.settings_button.setFixedSize(34, 34)
        self.settings_button.clicked.connect(self._open_settings)
        header.addWidget(self.settings_button)
        outer.addLayout(header)

        accounts_header = QHBoxLayout()
        self.accounts_label = QLabel(_t(self.service, "accounts").upper())
        self.accounts_label.setObjectName("sectionLabel")
        accounts_header.addWidget(self.accounts_label)
        accounts_header.addStretch(1)
        self.refresh_button = QToolButton()
        self.refresh_button.setText(_t(self.service, "refresh"))
        self.refresh_button.clicked.connect(lambda: self._start_refresh(manual=True))
        accounts_header.addWidget(self.refresh_button)
        outer.addLayout(accounts_header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.accounts_host = QWidget()
        self.accounts_layout = QVBoxLayout(self.accounts_host)
        self.accounts_layout.setContentsMargins(0, 0, 0, 0)
        self.accounts_layout.setSpacing(8)
        self.accounts_layout.addStretch(1)
        self.scroll.setWidget(self.accounts_host)
        outer.addWidget(self.scroll, 1)

        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        outer.addWidget(self.status)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.add_button = QPushButton(_t(self.service, "add_account"))
        self.add_button.setObjectName("primary")
        self.add_button.clicked.connect(self._add_account)
        footer.addWidget(self.add_button)
        self.import_button = QPushButton(_t(self.service, "import_windows"))
        self.import_button.clicked.connect(self._import_windows)
        footer.addWidget(self.import_button)
        footer.addStretch(1)
        outer.addLayout(footer)

        self.hint = QLabel(_t(self.service, "switch_accounts_hint"))
        self.hint.setObjectName("muted")
        self.hint.setWordWrap(True)
        outer.addWidget(self.hint)

        self.setStyleSheet(
            """
            QLabel#appTitle { font-size: 17px; font-weight: 600; }
            QLabel#sectionLabel { font-size: 11px; font-weight: 700; color: palette(placeholder-text); letter-spacing: 1px; }
            QLabel#muted { color: palette(placeholder-text); }
            QLabel#rowTitle { color: #ffffff; }
            QLabel#rowMuted { color: #c9d2de; }
            QLabel#rowWarning { color: #ffb454; }
            QLabel#barLabel { color: #c9d2de; font-size: 10px; }
            QLabel#barValue { color: #ffffff; font-size: 10px; font-weight: 600; }
            QLabel#warning { color: #ffb454; }
            QLabel#avatar { background: #3d4450; color: #ffffff; border-radius: 19px; font-weight: 700; font-size: 14px; }
            QLabel#badge { background: #2f6feb; color: #ffffff; border-radius: 9px; padding: 3px 9px; font-weight: 600; }
            QFrame#accountRow, QFrame#activeAccountRow { background: #2b3038; border: 1px solid #3a404a; border-radius: 10px; }
            QFrame#activeAccountRow { border: 1px solid #3daee9; }
            QFrame#accountRow:hover { background: #333a44; }
            QPushButton#primary { font-weight: 600; }
            QPushButton { padding: 6px 12px; }
            QPushButton#switchButton { background: #2f6feb; color: #ffffff; border: none; border-radius: 6px; padding: 6px 12px; font-weight: 600; }
            QPushButton#switchButton:hover { background: #3b82f6; }
            QToolButton#rowMenu { color: #ffffff; background: #3a404a; border: none; border-radius: 6px; padding: 2px 6px; }
            QToolButton#rowMenu:hover { background: #4a515c; }
            QProgressBar#usageBar { background: #1c2026; border: none; border-radius: 3px; }
            QProgressBar#usageBar::chunk { background: #34d399; border-radius: 3px; }
            QProgressBar#usageBar[level="warning"]::chunk { background: #fbbf24; }
            QProgressBar#usageBar[level="critical"]::chunk { background: #f87171; }
            """
        )

    def _wire_service(self) -> None:
        self.service.on_low_usage = self._emit_low_usage
        self.service.on_auto_reset_error = self._emit_auto_reset_error

    def _launch(self, name: str, target) -> None:
        def wrapper() -> None:
            try:
                target()
            except BaseException:
                if not self._closing.is_set():
                    raise
            finally:
                self._threads.discard(threading.current_thread())

        thread = threading.Thread(target=wrapper, name=name, daemon=True)
        self._threads.add(thread)
        thread.start()

    def _safe_emit(self, signal, *values) -> None:
        if self._closing.is_set():
            return
        try:
            signal.emit(*values)
        except RuntimeError:
            pass

    def _emit_low_usage(self, title: str, message: str) -> None:
        self._safe_emit(self.bridge.low_usage, title, message)

    def _emit_auto_reset_error(self, message: str) -> None:
        self._safe_emit(self.bridge.auto_reset_error, message)

    # Tray -------------------------------------------------------------

    def _setup_tray(self) -> None:
        self.tray: QSystemTrayIcon | None = None
        if not self.tray_enabled or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(build_icon(), self)
        self.tray_menu = QMenu(self)
        self.tray.setContextMenu(self.tray_menu)
        self.tray.setToolTip(APP_NAME)
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_window()

    def _rebuild_tray_menu(self) -> None:
        if self.tray is None:
            return
        self.tray_menu.clear()
        open_action = QAction(_t(self.service, "manage"), self)
        open_action.triggered.connect(self._show_window)
        self.tray_menu.addAction(open_action)
        self.tray_menu.addSeparator()
        rows = self.service.rows()
        active = self.service.registry.active_account_id
        for row in rows:
            action = QAction(row.profile.title, self)
            action.setCheckable(True)
            action.setChecked(active is not None and active.casefold() == row.profile.id.casefold())
            action.setEnabled(not self._busy)
            action.triggered.connect(lambda checked=False, profile_id=row.profile.id: self._switch_to(profile_id))
            self.tray_menu.addAction(action)
        if rows:
            self.tray_menu.addSeparator()
        add_action = QAction(_t(self.service, "add_account"), self)
        add_action.triggered.connect(self._add_account)
        add_action.setEnabled(not self._busy)
        self.tray_menu.addAction(add_action)
        import_action = QAction(_t(self.service, "import_windows"), self)
        import_action.triggered.connect(self._import_windows)
        import_action.setEnabled(not self._busy)
        self.tray_menu.addAction(import_action)
        refresh_action = QAction(_t(self.service, "refresh_now"), self)
        refresh_action.triggered.connect(lambda: self._start_refresh(manual=True))
        refresh_action.setEnabled(not self._busy)
        self.tray_menu.addAction(refresh_action)
        settings_action = QAction(_t(self.service, "settings"), self)
        settings_action.triggered.connect(self._open_settings)
        self.tray_menu.addAction(settings_action)
        self.tray_menu.addSeparator()
        hide_action = QAction(_t(self.service, "hide_window"), self)
        hide_action.triggered.connect(self.hide)
        self.tray_menu.addAction(hide_action)
        quit_action = QAction(_t(self.service, "quit"), self)
        quit_action.triggered.connect(self._quit)
        self.tray_menu.addAction(quit_action)

    def _update_tray(self) -> None:
        if self.tray is None:
            return
        percent = self.service.active_remaining_percent()
        show_percent = self.service.settings.shows_menu_bar_percentage
        self.tray.setIcon(_tray_icon(build_icon(), percent if show_percent else None))
        row = self.service.active_row()
        reading = self.service.settings.quota_reading(row.usage if row else None)
        window = _t(self.service, "weekly")
        if reading and reading[0] == "fiveHour":
            window = _t(self.service, "five_hour")
        lines = [APP_NAME]
        if row is not None:
            lines.append(f"{_t(self.service, 'active_account')}: {row.profile.title}")
            if reading:
                lines.append(f"{reading[1]}% {window}")
        else:
            lines.append(_t(self.service, "no_accounts"))
        self.tray.setToolTip("\n".join(lines))
        self._rebuild_tray_menu()

    # Rendering --------------------------------------------------------

    def _render(self) -> None:
        while self.accounts_layout.count() > 1:
            item = self.accounts_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        rows = self.service.rows()
        for index, row in enumerate(rows):
            self.accounts_layout.insertWidget(index, self._row_widget(row))
        if not rows:
            empty = QLabel(_t(self.service, "no_accounts") + "\n" + _t(self.service, "add_first_account"))
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setObjectName("muted")
            empty.setWordWrap(True)
            empty.setMinimumHeight(120)
            self.accounts_layout.insertWidget(0, empty)
        active = self.service.active_row()
        if active:
            self.subtitle.setText(
                f"{_tf(self.service, 'accounts_count', len(rows))} · {_t(self.service, 'active_account')}: {active.profile.title}"
            )
        else:
            self.subtitle.setText(_tf(self.service, "accounts_count", len(rows)))
        self.accounts_label.setText(_t(self.service, "accounts").upper())
        self.refresh_button.setText(_t(self.service, "refresh"))
        self.refresh_button.setEnabled(not self._busy)
        self.add_button.setText(_t(self.service, "add_account"))
        self.add_button.setEnabled(not self._busy)
        self.import_button.setText(_t(self.service, "import_windows"))
        self.import_button.setEnabled(not self._busy)
        self.hint.setText(_t(self.service, "switch_accounts_hint"))
        self.settings_button.setToolTip(_t(self.service, "settings"))
        self.setWindowTitle(APP_NAME)
        if self.service.last_error and not self.status.text():
            self.status.setText(self.service.last_error)
        if self.status.text() == "":
            self.status.setText("")
        self._update_tray()

    def _row_widget(self, row: AccountRow) -> QWidget:
        frame = QFrame(self.accounts_host)
        frame.setObjectName("activeAccountRow" if row.is_active else "accountRow")
        frame.setMinimumWidth(0)
        frame.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        frame.customContextMenuRequested.connect(
            lambda position, account=row: self._row_menu(account, frame.mapToGlobal(position))
        )
        layout = QHBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)

        avatar = QLabel(row.profile.initials)
        avatar.setObjectName("avatar")
        avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        avatar.setFixedSize(38, 38)
        layout.addWidget(avatar)

        texts = QVBoxLayout()
        texts.setSpacing(3)
        title_label = ElidedLabel(row.profile.title)
        title_label.setObjectName("rowTitle")
        font = title_label.font()
        font.setBold(True)
        title_label.setFont(font)
        texts.addWidget(title_label)
        if row.profile.labeled_email:
            email_label = ElidedLabel(row.profile.labeled_email)
            email_label.setObjectName("rowMuted")
            texts.addWidget(email_label)

        for label, percent, tooltip in self._usage_points(row):
            bar = UsageBar(label, percent)
            bar.setToolTip(tooltip)
            texts.addWidget(bar)

        meta = self._usage_meta(row)
        meta_label = ElidedLabel(meta)
        meta_label.setObjectName("rowWarning" if row.usage_error else "rowMuted")
        meta_label.setToolTip(self._usage_tooltip(row))
        texts.addWidget(meta_label)

        presentation = self.service.presentation(row)
        sub_label = ElidedLabel(presentation["primary"])
        sub_label.setObjectName("rowWarning" if presentation["needs_update"] else "rowMuted")
        sub_label.setToolTip(presentation["details"])
        texts.addWidget(sub_label)
        layout.addLayout(texts, 1)

        right = QVBoxLayout()
        right.setSpacing(4)
        right.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        if row.is_active:
            badge = QLabel(_t(self.service, "active"))
            badge.setObjectName("badge")
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            right.addWidget(badge)
        else:
            switch = QPushButton(_t(self.service, "switch_short"))
            switch.setObjectName("switchButton")
            switch.setEnabled(not self._busy)
            switch.clicked.connect(lambda checked=False, profile_id=row.profile.id: self._switch_to(profile_id))
            right.addWidget(switch)
        menu_button = QToolButton()
        menu_button.setObjectName("rowMenu")
        menu_button.setText("⋯")
        menu_button.setToolTip(_t(self.service, "show_details"))
        menu_button.clicked.connect(
            lambda checked=False, account=row, button=menu_button: self._row_menu(
                account, button.mapToGlobal(QPoint(0, button.height()))
            )
        )
        right.addWidget(menu_button, alignment=Qt.AlignmentFlag.AlignRight)
        layout.addLayout(right)
        return frame

    def _usage_points(self, row: AccountRow) -> list[tuple[str, int, str]]:
        if not row.usage:
            return []
        points: list[tuple[str, int, str]] = []
        weekly = row.usage.get("remainingPercent")
        if isinstance(weekly, int):
            tooltip = f"{weekly}% {_t(self.service, 'weekly')}"
            if row.usage.get("resetsAt"):
                tooltip += "\n" + _tf(self.service, "resets_on", format_day(row.usage.get("resetsAt")))
            points.append((_t(self.service, "weekly"), weekly, tooltip))
        if self.service.settings.shows_five_hour_usage:
            five = row.usage.get("fiveHourRemainingPercent")
            if isinstance(five, int):
                tooltip = f"{five}% {_t(self.service, 'five_hour')}"
                if row.usage.get("fiveHourResetsAt"):
                    tooltip += "\n" + _tf(
                        self.service,
                        "five_hour_resets_on",
                        format_day(row.usage.get("fiveHourResetsAt")),
                    )
                points.append((_t(self.service, "five_hour"), five, tooltip))
        return points

    def _usage_meta(self, row: AccountRow) -> str:
        if not row.usage:
            if row.usage_error:
                return f"{_t(self.service, 'no_usage')} · {row.usage_error}"
            return _t(self.service, "no_usage")
        parts = []
        credits = row.usage.get("resetCreditsRemaining")
        if isinstance(credits, int) and credits > 0:
            parts.append(f"{credits} {_t(self.service, 'reset_credits')}")
        resets_at = row.usage.get("resetsAt")
        if resets_at:
            parts.append(_tf(self.service, "resets_on", format_day(resets_at)))
        if row.usage_error:
            parts.append(row.usage_error)
        return " · ".join(parts) if parts else _t(self.service, "no_usage")

    def _usage_tooltip(self, row: AccountRow) -> str:
        lines = []
        if row.usage:
            weekly = row.usage.get("remainingPercent")
            if isinstance(weekly, int):
                lines.append(f"{weekly}% {_t(self.service, 'weekly')}")
            if row.usage.get("resetsAt"):
                lines.append(_tf(self.service, "resets_on", format_day(row.usage.get("resetsAt"))))
            five = row.usage.get("fiveHourRemainingPercent")
            if isinstance(five, int):
                lines.append(f"{five}% {_t(self.service, 'five_hour')}")
            if row.usage.get("fiveHourResetsAt"):
                lines.append(
                    _tf(self.service, "five_hour_resets_on", format_day(row.usage.get("fiveHourResetsAt")))
                )
            credits = row.usage.get("resetCreditsRemaining")
            if isinstance(credits, int):
                lines.append(f"{_t(self.service, 'reset_credits')}: {credits}")
            if row.usage_fetched_at:
                lines.append(_tf(self.service, "usage_cached", format_timestamp(row.usage_fetched_at)))
        if row.usage_error:
            lines.append(row.usage_error)
        if row.subscription_error:
            lines.append(row.subscription_error)
        return "\n".join(lines) or _t(self.service, "no_usage")

    def _row_menu(self, row: AccountRow, position: QPoint) -> None:
        menu = QMenu(self)
        presentation = self.service.presentation(row)
        details = QAction(_t(self.service, "subscription_details"), self)
        details.triggered.connect(
            lambda: QMessageBox.information(
                self, _t(self.service, "subscription_details"), presentation["details"]
            )
        )
        menu.addAction(details)
        menu.addSeparator()
        note = QAction(_t(self.service, "edit_account_note"), self)
        note.triggered.connect(lambda: self._edit_note(row))
        menu.addAction(note)
        up = QAction(_t(self.service, "move_up"), self)
        up.setEnabled(not self._busy)
        up.triggered.connect(lambda: self._move(row.profile.id, "up"))
        menu.addAction(up)
        down = QAction(_t(self.service, "move_down"), self)
        down.setEnabled(not self._busy)
        down.triggered.connect(lambda: self._move(row.profile.id, "down"))
        menu.addAction(down)
        menu.addSeparator()
        remove = QAction(_t(self.service, "remove"), self)
        remove.setEnabled(not row.is_active and not self._busy)
        remove.triggered.connect(lambda: self._remove(row))
        menu.addAction(remove)
        menu.exec(position)

    # Actions ----------------------------------------------------------

    def _show_window(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self._render()

    def _set_status(self, text: str) -> None:
        self.status.setText(text)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.refresh_button.setEnabled(not busy)
        self.add_button.setEnabled(not busy)
        self.import_button.setEnabled(not busy)
        self._rebuild_tray_menu()
        self._render()

    def _switch_to(self, profile_id: str) -> None:
        if self._busy:
            return
        profile = self.service.registry.find(profile_id)
        if profile is None:
            return
        if self.service.registry.active_account_id and (
            self.service.registry.active_account_id.casefold() == profile.id.casefold()
        ):
            return
        if codex_running():
            answer = QMessageBox.question(
                self,
                _tf(self.service, "switch_confirm_title", profile.confirmation_title),
                _t(self.service, "switch_confirm_message_linux"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        try:
            self.service.switch(profile.id)
        except SwitcherError as error:
            QMessageBox.critical(self, _t(self.service, "switch_failed"), str(error))
            self._set_status(str(error))
            return
        self._set_status(_tf(self.service, "switched_message", profile.title))
        if self.tray is not None:
            self.tray.showMessage(
                _tf(self.service, "switch_confirm_title", profile.title).rstrip("?"),
                _tf(self.service, "switched_message", profile.title),
                QSystemTrayIcon.MessageIcon.Information,
                4000,
            )
        self._render()
        QTimer.singleShot(300, lambda: self._start_refresh(manual=False))

    def _edit_note(self, row: AccountRow) -> None:
        from PyQt6.QtWidgets import QInputDialog

        text, ok = QInputDialog.getText(
            self,
            _t(self.service, "edit_account_note"),
            _t(self.service, "account_note_hint"),
            QLineEdit.EchoMode.Normal,
            row.profile.note or "",
        )
        if not ok:
            return
        try:
            self.service.set_note(row.profile.id, text)
        except SwitcherError as error:
            QMessageBox.warning(self, _t(self.service, "operation_failed"), str(error))
            return
        self._render()

    def _move(self, profile_id: str, direction: str) -> None:
        if direction == "up":
            self.service.move_up(profile_id)
        else:
            self.service.move_down(profile_id)
        self._render()

    def _remove(self, row: AccountRow) -> None:
        if row.is_active:
            return
        answer = QMessageBox.question(
            self,
            _t(self.service, "remove"),
            _tf(self.service, "remove_account_confirm", row.profile.title),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.service.remove(row.profile.id)
        except SwitcherError as error:
            QMessageBox.warning(self, _t(self.service, "operation_failed"), str(error))
            return
        self._render()

    def _add_account(self) -> None:
        if self._busy:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(_t(self.service, "add_account"))
        dialog.setMinimumWidth(420)
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(18, 18, 18, 18)
        hint = QLabel(_t(self.service, "add_account_hint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        sign_in = QPushButton(_t(self.service, "sign_in_browser"))
        sign_in.setObjectName("primary")
        sign_in.clicked.connect(lambda: dialog.done(1))
        layout.addWidget(sign_in)
        register = QPushButton(_t(self.service, "register_current_account"))
        register.clicked.connect(lambda: dialog.done(2))
        layout.addWidget(register)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(_t(self.service, "cancel"))
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        result = dialog.exec()
        if result == 1:
            self._start_login()
        elif result == 2:
            try:
                profile = self.service.register_current()
            except SwitcherError as error:
                QMessageBox.warning(self, _t(self.service, "operation_failed"), str(error))
                return
            self._set_status(_tf(self.service, "account_saved", profile.title))
            self._render()
            self._start_refresh(manual=False)

    def _start_login(self) -> None:
        if self._busy:
            return
        cancel_event = threading.Event()
        self._login_cancel = cancel_event
        progress = QProgressDialog(
            _t(self.service, "sign_in_pending"),
            _t(self.service, "cancel_sign_in"),
            0,
            0,
            self,
        )
        progress.setWindowTitle(_t(self.service, "add_account"))
        progress.setWindowModality(Qt.WindowModality.NonModal)
        progress.setMinimumDuration(0)
        progress.canceled.connect(cancel_event.set)
        progress.show()
        self._login_progress = progress
        self._set_busy(True)
        self._set_status(_t(self.service, "sign_in_pending"))

        def worker() -> None:
            try:
                profile = self.service.login_new_account(
                    lambda url: bool(webbrowser.open(url, new=2)),
                    cancel_event=cancel_event,
                )
                self._safe_emit(self.bridge.login_finished, profile)
            except Exception as error:
                self._safe_emit(self.bridge.login_failed, str(error))

        self._launch("cas-login", worker)

    def _on_login_finished(self, profile: object) -> None:
        if self._closing.is_set():
            return
        if self._login_progress is not None:
            self._login_progress.close()
            self._login_progress.deleteLater()
            self._login_progress = None
        self._login_cancel = None
        self._set_busy(False)
        self.service.reload()
        name = getattr(profile, "title", "account")
        self._set_status(_tf(self.service, "account_saved", name))
        self._render()
        self._start_refresh(manual=False)

    def _on_login_failed(self, message: str) -> None:
        if self._closing.is_set():
            return
        if self._login_progress is not None:
            self._login_progress.close()
            self._login_progress.deleteLater()
            self._login_progress = None
        cancelled = self._login_cancel is not None and self._login_cancel.is_set()
        self._login_cancel = None
        self._set_busy(False)
        if cancelled or "cancelled" in message.casefold():
            self._set_status(_t(self.service, "sign_in_cancelled"))
        else:
            self._set_status(message)
            QMessageBox.critical(self, _t(self.service, "login_failed"), message)

    def _import_windows(self) -> None:
        if self._busy:
            return
        detected = find_windows_store()
        if detected is not None:
            answer = QMessageBox.question(
                self,
                _t(self.service, "import_windows_title"),
                _tf(self.service, "import_windows_confirm", str(detected)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            source = str(detected)
        else:
            QMessageBox.information(
                self,
                _t(self.service, "import_windows_title"),
                _t(self.service, "import_windows_missing"),
            )
            start = "/media/windows" if Path("/media/windows").is_dir() else str(Path.home())
            directory = QFileDialog.getExistingDirectory(
                self, _t(self.service, "import_windows_title"), start
            )
            if not directory:
                return
            source = directory
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            report = self.service.import_windows(source)
        except SwitcherError as error:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, _t(self.service, "import_failed"), str(error))
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        self._set_status(_tf(self.service, "import_windows_report", describe_report(report)))
        self._render()
        if report.warnings:
            QMessageBox.information(
                self,
                _t(self.service, "import_windows_title"),
                _tf(
                    self.service,
                    "import_windows_warnings",
                    "\n".join(report.warnings[:10]),
                ),
            )

    # Refresh ----------------------------------------------------------

    def _initial_refresh(self) -> None:
        if self.service.registry.accounts:
            self._start_refresh(manual=False)

    def _start_refresh(self, *, manual: bool) -> None:
        if self._refreshing:
            if manual:
                self._set_status(_t(self.service, "refresh_running"))
            return
        if not self.service.registry.accounts:
            return
        self._refreshing = True
        self._manual_refresh = manual
        self._refresh_cancel = threading.Event()
        self._set_busy(True)
        if manual:
            self._set_status(_t(self.service, "usage_refresh_started"))

        def progress(title: str, completed: int, total: int) -> None:
            self._safe_emit(self.bridge.refresh_progress, title, completed, total)

        def worker() -> None:
            try:
                errors = self.service.refresh_usage(
                    progress=progress, cancel_event=self._refresh_cancel
                )
                self._safe_emit(
                    self.bridge.refresh_finished, errors, self.service.last_error or ""
                )
            except Exception as error:
                self._safe_emit(self.bridge.refresh_finished, {}, str(error))

        self._launch("cas-refresh", worker)

    def _on_refresh_progress(self, title: str, completed: int, total: int) -> None:
        if self._refreshing:
            self._set_status(
                f"{_t(self.service, 'refresh_running')} {completed}/{total} · {title}"
            )

    def _on_refresh_finished(self, errors: dict, last_error: str) -> None:
        if self._closing.is_set():
            return
        self._refreshing = False
        self._set_busy(False)
        self.service.reload()
        self._render()
        self._schedule_reset_check()
        if self._pending_reset:
            self._pending_reset = False
            self._start_refresh(manual=False)
            return
        manual = self._manual_refresh
        if errors:
            self._set_status(_tf(self.service, "refresh_failed", len(errors)))
            if manual:
                lookup = {profile.id.casefold(): profile for profile in self.service.registry.accounts}
                lines = [
                    f"{lookup[key].title if key in lookup else key}: {message}"
                    for key, message in list(errors.items())[:12]
                ]
                QMessageBox.warning(
                    self,
                    _t(self.service, "refresh"),
                    _tf(self.service, "refresh_failed", len(errors)) + "\n\n" + "\n".join(lines),
                )
        elif manual:
            self._set_status(_t(self.service, "refreshed"))
        if last_error:
            self._set_status(last_error)

    def _reset_timer_fired(self) -> None:
        if self._refreshing or self._busy:
            self._pending_reset = True
            return
        self._start_refresh(manual=False)

    def _schedule_reset_check(self) -> None:
        self._reset_timer.stop()
        next_check = self.service.next_reset_check()
        if next_check is None:
            return
        delay = max(5.0, (next_check - now_utc()).total_seconds())
        delay = min(delay, 24 * 3600)
        self._reset_timer.start(int(delay * 1000))

    # Settings and service signals ------------------------------------

    def _open_settings(self) -> None:
        if self._settings_dialog is not None:
            self._settings_dialog.raise_()
            self._settings_dialog.activateWindow()
            return
        dialog = SettingsDialog(self)
        self._settings_dialog = dialog
        dialog.finished.connect(self._settings_closed)
        dialog.show()

    def _settings_closed(self, result: int) -> None:
        if self._settings_dialog is not None:
            self._settings_dialog.deleteLater()
            self._settings_dialog = None
        self._render()
        self._schedule_reset_check()

    def _settings_changed(self) -> None:
        self._render()
        self._schedule_reset_check()

    def _language_changed(self) -> None:
        self._render()

    def _on_low_usage(self, title: str, message: str) -> None:
        self._set_status(message)
        if self.tray is not None:
            self.tray.showMessage(title, message, QSystemTrayIcon.MessageIcon.Warning, 6000)

    def _on_auto_reset_error(self, message: str) -> None:
        self._set_status(message)
        if self.tray is not None:
            self.tray.showMessage(
                _t(self.service, "auto_reset"),
                message,
                QSystemTrayIcon.MessageIcon.Warning,
                6000,
            )

    # Shutdown ---------------------------------------------------------

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if self._force_quit or self.tray is None:
            event.accept()
            return
        event.ignore()
        self.hide()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            self.tray.showMessage(
                APP_NAME,
                _t(self.service, "hide_window"),
                QSystemTrayIcon.MessageIcon.Information,
                3000,
            )

    def _quit(self) -> None:
        self._force_quit = True
        self._closing.set()
        self._refresh_cancel.set()
        if self._login_cancel is not None:
            self._login_cancel.set()
        self.close()
        QApplication.instance().quit()

    def _shutdown(self) -> None:
        self._force_quit = True
        self._closing.set()
        self._refresh_cancel.set()
        if self._login_cancel is not None:
            self._login_cancel.set()
        self.service.on_low_usage = None
        self.service.on_auto_reset_error = None
        for thread in list(self._threads):
            thread.join(timeout=2.0)
        if self.tray is not None:
            self.tray.hide()


def _single_instance_socket() -> QLocalSocket | None:
    socket = QLocalSocket()
    socket.connectToServer(SINGLE_INSTANCE_NAME)
    if socket.waitForConnected(200):
        return socket
    return None


def run_gui(service: AccountService, *, hidden: bool = False) -> int:
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("error: no graphical session was detected.", file=sys.stderr)
        return 1
    existing = _single_instance_socket()
    if existing is not None:
        if not hidden:
            existing.write(b"show")
            existing.flush()
            existing.waitForBytesWritten(200)
        existing.disconnectFromServer()
        return 0

    app = QApplication([sys.argv[0]])
    app.setApplicationName(APP_ID)
    app.setApplicationDisplayName(APP_NAME)
    app.setDesktopFileName(APP_ID)
    app.setOrganizationName(APP_NAME)
    app.setWindowIcon(build_icon())

    window = MainWindow(service, hidden=hidden)
    app.setQuitOnLastWindowClosed(window.tray is None)

    server = None
    server = QLocalServer(window)
    QLocalServer.removeServer(SINGLE_INSTANCE_NAME)
    if server.listen(SINGLE_INSTANCE_NAME):
        def new_connection() -> None:
            connection = server.nextPendingConnection()
            if connection is None:
                return
            connection.disconnected.connect(connection.deleteLater)
            window._show_window()

        server.newConnection.connect(new_connection)

    app.aboutToQuit.connect(window._shutdown)
    return app.exec()
