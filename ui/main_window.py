# -*- coding: utf-8 -*-
"""
Главное окно приложения (ЭЖД МЭШ).
ПДОУ вынесен в отдельное приложение «ПДОУ 1.0» и здесь не поддерживается.

Компактная версия:
• меню 224 px, сворачивается в узкую панель с иконками (52 px), а не исчезает;
• в узком окне меню само переходит в режим иконок;
• размер окна считается от доступной области экрана (без панели задач).
"""
import sys
from PySide6.QtWidgets import *
from PySide6.QtCore import *
from PySide6.QtGui import *
from version import APP_TITLE
from ui.compact import apply_density
from ui.download_tab import DownloadTab
from ui.check_tab import CheckTab
from ui.notify_tab import NotifyTab
from ui.console import EmittingStream
from ui.check_results_tab_5_9 import CheckResultsTab5_9
from ui.check_results_tab_10_11 import CheckResultsTab10_11
from ui.check_results_tab_5_9_online import CheckResultsTab5_9Online
from ui.check_journals_online_tab import CheckJournalsOnlineTab
from ui.missing_tab import MissingTab
from ui.missing_class_tab import MissingClassTab
from ui.illness_report_tab import IllnessReportTab
from ui.journal_check_tab import JournalCheckTab
from ui.settings_tab import SettingsTab
from ui.ktp_check_tab import KTPCheckTab
from ui.ktp_check_tab_main import KTPMainCheckTab
from ui.certificates_tab import CertificatesTab
from ui.trip_order_tab import TripOrderTab


MENU_FULL_W = 200          # ширина меню с подписями
MENU_ICON_W = 52           # ширина меню в режиме иконок
AUTO_COMPACT_BELOW = 1100  # окно уже этого значения → меню само уходит в иконки


class MainWindow(QMainWindow):
    """Главное окно приложения (ЭЖД МЭШ)."""
    auth_updated = Signal(object)

    def __init__(self):
        super().__init__()
        self.auth = None
        self.auth_obj = None
        self.mode = None
        self.tab_widgets = []
        self._menu_titles = []
        self._menu_compact = False      # True — узкое меню только с иконками
        self._menu_user_set = False     # пользователь сам нажал ◀/▶
        self._ui_ready = False
        self._wrappers = {}             # {tab_widget: QScrollArea}
        self.initUI()
        self.stream = EmittingStream()
        self.stream.text_written.connect(self.append_to_console)
        sys.stdout = self.stream

    # ------------------------------------------------------------------
    # Построение интерфейса
    # ------------------------------------------------------------------
    def initUI(self):
        self.setWindowTitle(APP_TITLE)

        # Размер считаем от доступной области (без панели задач)
        avail = QApplication.primaryScreen().availableGeometry()
        w = min(int(avail.width() * 0.85), 1500)
        h = min(int(avail.height() * 0.88), 950)
        self.setMinimumSize(min(700, avail.width()), min(480, avail.height()))
        self.resize(w, h)
        self.move(avail.x() + (avail.width() - w) // 2,
                  avail.y() + (avail.height() - h) // 2)

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # === ЛЕВОЕ МЕНЮ ===
        self.menu_container = QWidget()
        self.menu_container.setObjectName("menuContainer")
        self.menu_container.setStyleSheet("""
            QWidget#menuContainer {
                background-color: #f8fafc;
                border-right: 1px solid #e2e8f0;
            }
        """)
        menu_container_layout = QVBoxLayout(self.menu_container)
        menu_container_layout.setContentsMargins(0, 0, 0, 0)
        menu_container_layout.setSpacing(0)

        self.title_label = QLabel(f"📚  {APP_TITLE}")
        menu_container_layout.addWidget(self.title_label)

        self.menu_list = QListWidget()
        self.menu_list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.menu_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.menu_list.currentRowChanged.connect(self.on_menu_changed)
        menu_container_layout.addWidget(self.menu_list, 1)

        self.menu_container.setFixedWidth(MENU_FULL_W)

        # === КНОПКА СВОРАЧИВАНИЯ ===
        self.toggle_menu_btn = QPushButton("◀")
        self.toggle_menu_btn.setFixedWidth(16)
        self.toggle_menu_btn.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding
        )
        self.toggle_menu_btn.setToolTip("Свернуть меню")
        self.toggle_menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle_menu_btn.setStyleSheet("""
            QPushButton {
                background-color: #f1f5f9;
                border: none;
                border-right: 1px solid #e2e8f0;
                border-radius: 0;
                font-size: 8pt;
                font-weight: 700;
                color: #64748b;
                padding: 0px;
                min-height: 0;
            }
            QPushButton:hover {
                background-color: #e2e8f0;
                color: #1d4ed8;
            }
            QPushButton:pressed {
                background-color: #cbd5e1;
            }
        """)
        self.toggle_menu_btn.clicked.connect(self.toggle_menu)

        # === ПРАВАЯ ОБЛАСТЬ ===
        self.stack = QStackedWidget()
        self.stack.setStyleSheet("""
            QStackedWidget {
                background-color: #ffffff;
                border: none;
            }
        """)

        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(8, 8, 8, 8)
        right_layout.setSpacing(0)
        right_layout.addWidget(self.stack)

        main_layout.addWidget(self.menu_container)
        main_layout.addWidget(self.toggle_menu_btn)
        main_layout.addWidget(right_container, 1)

        # === ВКЛАДКИ ===
        self.settings_tab = SettingsTab(self)
        if hasattr(self.settings_tab, 'auth_successful'):
            self.settings_tab.auth_successful.connect(self.on_global_auth)

        self.download_tab = DownloadTab(self)
        self.check_tab = CheckTab(self)
        self.check_journals_online_tab = CheckJournalsOnlineTab(self)
        self.notify_tab = NotifyTab(self)
        self.check_results_tab_5_9 = CheckResultsTab5_9(self)
        self.check_results_tab_10_11 = CheckResultsTab10_11(self)
        self.check_results_tab_5_9_online = CheckResultsTab5_9Online(self)
        self.missing_tab = MissingTab(self)
        self.missing_class_tab = MissingClassTab(self)
        self.illness_report_tab = IllnessReportTab(self)
        self.journal_check_tab = JournalCheckTab(self)
        self.ktp_main_check_tab = KTPMainCheckTab(self)
        self.ktp_check_tab = KTPCheckTab(self)
        self.certificates_tab = CertificatesTab(self)
        self.trip_order_tab = TripOrderTab(self)

        # Подписи сделаны короче: «Online» → «онлайн», убраны лишние слова
        self._all_tabs = [
            ("📥  Скачивание журналов", self.download_tab, "ejd"),
            ("🔍  Проверка журналов", self.check_tab, "ejd"),
            ("🔍  Журналы онлайн",
             self.check_journals_online_tab, "ejd"),
            ("🎯  Итоги 5-9", self.check_results_tab_5_9, "ejd"),
            ("🎯  Итоги онлайн",
             self.check_results_tab_5_9_online, "ejd"),
            ("🎯  Итоги 10-11",
             self.check_results_tab_10_11, "ejd"),
            ("✅  Проверка ЭЖД", self.journal_check_tab, "ejd"),
            ("🔍  КТП (ОЧ+ФЧ)", self.ktp_main_check_tab, "ejd"),
            ("🔍  КТП (ВД)", self.ktp_check_tab, "ejd"),
            ("📊  Пропуски: ученики", self.missing_tab, "ejd"),
            ("📊  Пропуски: классы", self.missing_class_tab, "ejd"),
            ("🤒  Отчёт по болезням", self.illness_report_tab, "ejd"),
            ("📄  Справки", self.certificates_tab, "ejd"),
            ("🚌  Приказы на выезд", self.trip_order_tab, "ejd"),
            ("📨  Уведомления", self.notify_tab, "ejd"),
            ("⚙️  Настройки", self.settings_tab, "ejd"),
        ]

        tabs_with_auth = [
            self.download_tab,
            self.check_tab,
            self.check_journals_online_tab,
            self.notify_tab,
            self.check_results_tab_5_9,
            self.check_results_tab_5_9_online,
            self.check_results_tab_10_11,
            self.missing_tab,
            self.missing_class_tab,
            self.illness_report_tab,
            self.journal_check_tab,
            self.ktp_main_check_tab,
            self.ktp_check_tab,
            self.certificates_tab,
            self.trip_order_tab,
        ]
        for tab in tabs_with_auth:
            if hasattr(tab, 'on_auth_updated'):
                self.auth_updated.connect(tab.on_auth_updated)

        # === Подключение сигнала смены учебного года ===
        if hasattr(self.settings_tab, 'academic_year_changed'):
            self.settings_tab.academic_year_changed.connect(
                self._on_academic_year_changed
            )

        # === Подключение сигнала изменения настроек (для Online-вкладки) ===
        if hasattr(self.settings_tab, 'settings_changed'):
            self.settings_tab.settings_changed.connect(
                self._on_settings_changed
            )

        self._ui_ready = True
        self._menu_compact = self.width() < AUTO_COMPACT_BELOW
        self._build_tabs_for_mode("ejd")

        # Автопроверка обновлений (после показа окна, без блокировки UI)
        try:
            import updater
            updater.cleanup()
            QTimer.singleShot(
                3000, self.settings_tab.update_group.run_startup_check)
        except Exception as error:
            print(f"Автопроверка обновлений не запущена: {error}")

    # ------------------------------------------------------------------
    # Меню
    # ------------------------------------------------------------------
    @staticmethod
    def _menu_style(compact: bool) -> str:
        item_padding = "8px 0px" if compact else "6px 10px"
        return f"""
            QListWidget {{
                background-color: #f8fafc;
                border: none;
                padding: 4px;
                outline: 0;
                font-size: {'11pt' if compact else '9.5pt'};
                color: #1e293b;
            }}
            QListWidget::item {{
                padding: {item_padding};
                border-radius: 6px;
                margin: 1px 2px;
                color: #334155;
            }}
            QListWidget::item:hover {{
                background-color: #eff6ff;
                color: #1d4ed8;
            }}
            QListWidget::item:selected {{
                background-color: #1d4ed8;
                color: #ffffff;
                font-weight: 600;
            }}
        """

    def _apply_menu_mode(self):
        """Применяет полный или компактный (иконки) вид меню."""
        compact = self._menu_compact
        self.menu_container.setFixedWidth(MENU_ICON_W if compact else MENU_FULL_W)
        self.menu_list.setStyleSheet(self._menu_style(compact))

        for i, title in enumerate(self._menu_titles):
            item = self.menu_list.item(i)
            if item is None:
                continue
            item.setToolTip(title.strip())
            if compact:
                item.setText(title.split()[0])
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            else:
                item.setText(title)
                item.setTextAlignment(
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
                )

        self.toggle_menu_btn.setText("▶" if compact else "◀")
        self.toggle_menu_btn.setToolTip(
            "Развернуть меню" if compact else "Свернуть меню"
        )
        self._apply_mode_title()

    def _wrap_tab(self, widget):
        """Кладёт вкладку в QScrollArea: в маленьком или свёрнутом окне
        появляется прокрутка, а элементы не налезают друг на друга."""
        wrapper = self._wrappers.get(widget)
        if wrapper is None:
            wrapper = QScrollArea()
            wrapper.setObjectName("tabScroll")
            wrapper.setWidgetResizable(True)
            wrapper.setFrameShape(QFrame.Shape.NoFrame)
            wrapper.setStyleSheet(
                "QScrollArea#tabScroll { background: #ffffff; border: none; }"
            )
            wrapper.setWidget(widget)
            apply_density(widget)
            self._wrappers[widget] = wrapper
        return wrapper

    def HIDDEN_TABS(self):
        return (self.check_tab,
                self.check_results_tab_5_9,
                self.check_results_tab_10_11)

    def _build_tabs_for_mode(self, mode: str):
        self.menu_list.blockSignals(True)
        self.menu_list.clear()
        while self.stack.count() > 0:
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.hide()
        self.menu_list.blockSignals(False)
        self.tab_widgets = []
        self._menu_titles = []

        # Вкладки, работающие только со скачанными журналами, скрыты
        # из меню; код вкладок сохранён. Чтобы вернуть вкладку, уберите
        # её из HIDDEN_TABS.
        selected = [t for t in self._all_tabs
                    if t[1] not in self.HIDDEN_TABS()]

        for title, widget, _tag in selected:
            self.menu_list.addItem(title)
            self._menu_titles.append(title)
            self.stack.addWidget(self._wrap_tab(widget))
            has_console = hasattr(widget, 'console')
            self.tab_widgets.append((widget, has_console))

        self._apply_menu_mode()

        if self.menu_list.count() > 0:
            self.menu_list.setCurrentRow(0)

    def _apply_mode_title(self):
        if self.mode == "ejd":
            self.setWindowTitle(f"{APP_TITLE} — ЭЖД МЭШ")
            full, icon, color = f"📚  {APP_TITLE} · ЭЖД", "📚", "#1d4ed8"
        else:
            self.setWindowTitle(APP_TITLE)
            full, icon, color = f"📚  {APP_TITLE}", "📚", "#1d4ed8"

        if not hasattr(self, "title_label"):
            return

        compact = self._menu_compact
        self.title_label.setText(icon if compact else full)
        self.title_label.setToolTip(full)
        self.title_label.setAlignment(
            Qt.AlignmentFlag.AlignCenter if compact
            else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        padding = "10px 0px" if compact else "10px 8px 8px 12px"
        self.title_label.setStyleSheet(f"""
            font-size: {'13pt' if compact else '12pt'};
            font-weight: 700;
            color: {color};
            padding: {padding};
            background: #ffffff;
            border-bottom: 1px solid #e2e8f0;
        """)

    def toggle_menu(self):
        """Переключает меню: подписи ↔ иконки (полностью не скрывается)."""
        self._menu_user_set = True
        self._menu_compact = not self._menu_compact
        self._apply_menu_mode()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # В узком окне меню само уходит в иконки, пока пользователь
        # не переключил его вручную.
        if self._ui_ready and not self._menu_user_set:
            want = self.width() < AUTO_COMPACT_BELOW
            if want != self._menu_compact:
                self._menu_compact = want
                self._apply_menu_mode()

    def on_menu_changed(self, row):
        if 0 <= row < self.stack.count():
            self.stack.setCurrentIndex(row)

    # ------------------------------------------------------------------
    # Авторизация / настройки
    # ------------------------------------------------------------------
    def on_global_auth(self, auth_data):
        if not auth_data:
            return
        if isinstance(auth_data, dict) and auth_data.get("saved"):
            # Сессия ПДОУ: этот режим перенесён в приложение «ПДОУ 1.0».
            self.append_to_console(
                "ℹ️ ПДОУ вынесен в отдельное приложение «ПДОУ 1.0». "
                "Для работы здесь войдите в ЭЖД."
            )
            return

        self.mode = "ejd"
        self.auth = auth_data
        self.auth_obj = auth_data
        if hasattr(self.settings_tab, 'set_auth'):
            self.settings_tab.set_auth(auth_data)
        self._build_tabs_for_mode("ejd")
        self._apply_mode_title()
        self.auth_updated.emit(auth_data)
        self.append_to_console(
            "✅ ЭЖД-режим. Авторизация установлена. Все вкладки готовы."
        )

    def _on_academic_year_changed(self, aid):
        """Прокидывает смену учебного года во все вкладки."""
        for widget, _ in self.tab_widgets:
            if hasattr(widget, "on_academic_year_updated"):
                try:
                    widget.on_academic_year_updated(aid)
                except Exception as e:
                    print(f"[MainWindow] on_academic_year_updated: {e}")

    def _on_settings_changed(self, settings: dict):
        """Прокидывает обновление настроек (УП, пороги) во вкладки."""
        for widget, _ in self.tab_widgets:
            if hasattr(widget, "reload_settings"):
                try:
                    widget.reload_settings()
                except Exception as e:
                    print(f"[MainWindow] reload_settings: {e}")

    def append_to_console(self, text):
        idx = self.stack.currentIndex()
        if not (0 <= idx < len(self.tab_widgets)):
            return
        current_widget = self.tab_widgets[idx][0]
        if not hasattr(current_widget, "console"):
            return
        console = current_widget.console
        if hasattr(console, "append_text"):
            console.append_text(text)
            return
        if hasattr(console, "appendPlainText"):
            console.appendPlainText(str(text))
            sb = console.verticalScrollBar()
            sb.setValue(sb.maximum())
            return
        if hasattr(console, "append"):
            console.append(str(text))
            return

    def closeEvent(self, event):
        sys.stdout = sys.__stdout__
        event.accept()
