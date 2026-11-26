# -*- coding: utf-8 -*-
"""
Вкладка «📊 Пропуски по классам».
Матрица: ученики × предметы. В ячейке пропуски разделены на «н»
(без уважительной причины) и «б» (по болезни — причина содержит «болез»).
Клик по ячейке → диалог с детализацией пропусков.
Экспорт в Excel — листы «Матрица», «Матрица н», «Матрица болезнь»
и «Детализация».

Источники данных:
  • /reports/api/missing/by_class_unit/json — список учеников и даты
    с пропусками за период (один запрос на класс).
  • /reports/api/missing/by_student/json — детализация по предметам
    (запрос на каждую пару ученик+дата с пропусками).
"""
import os
from collections import defaultdict
from datetime import datetime, timedelta
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QComboBox, QDateEdit, QGroupBox, QTableWidget, QTableWidgetItem,
    QFileDialog, QMessageBox, QDialog, QDialogButtonBox, QProgressBar,
    QApplication, QHeaderView, QCheckBox,
)
from PySide6.QtCore import Qt, QDate, Signal, QThread
from PySide6.QtGui import QColor, QFont
from ui.console import ConsoleWidget
import building_map
from building_bar import BuildingBar

# Пропуск считается «по болезни» (б), если в названии причины есть одно из
# этих слов (без учёта регистра). Все остальные причины — «н».
SICK_REASON_KEYWORDS = ("болез",)


def is_sick_reason(reason) -> bool:
    r = str(reason or "").lower()
    return any(k in r for k in SICK_REASON_KEYWORDS)


# ============================================================
# Единый стиль
# ============================================================
TAB_STYLE = """
    QWidget { font-size: 9pt; color: #1e293b; }
    QGroupBox {
        font-size: 9.5pt; font-weight: 700;
        color: #0369a1; border: 1px solid #7dd3fc;
        border-radius: 8px; margin-top: 9px;
        padding: 12px 10px 8px 10px; background: #ffffff;
    }
    QGroupBox::title {
        subcontrol-origin: margin; left: 12px; padding: 0 6px;
    }
    QLineEdit {
        min-height: 24px; padding: 2px 8px;
        border: 1px solid #cbd5e1; border-radius: 5px;
        background: #ffffff;
    }
    QPushButton {
        min-height: 24px; padding: 4px 12px;
        border: 1px solid #cbd5e1; border-radius: 5px;
        background: #f8fafc; color: #1e293b; font-weight: 500;
    }
    QPushButton:hover { background: #e2e8f0; }
    QPushButton:pressed { background: #cbd5e1; }
    QPushButton:disabled {
        background: #f1f5f9; color: #94a3b8; border-color: #e2e8f0;
    }
    QComboBox {
        min-height: 24px; padding: 2px 8px;
        border: 1px solid #cbd5e1; border-radius: 5px;
        background: #ffffff;
    }
    QDateEdit {
        min-height: 24px; padding: 2px 8px;
        border: 1px solid #cbd5e1; border-radius: 5px;
        background: #ffffff;
    }
    QTableWidget {
        border: 1px solid #e2e8f0; border-radius: 6px;
        gridline-color: #e2e8f0;
    }
    QTableWidget::item { padding: 3px 6px; }
    QHeaderView::section {
        background: #f1f5f9; color: #1e293b; padding: 5px;
        border: none; border-right: 1px solid #e2e8f0;
        border-bottom: 1px solid #e2e8f0; font-weight: 600;
    }
    QLabel { color: #334155; }
"""

PRIMARY_BTN = """
    QPushButton {
        background-color: #0284c7; color: #ffffff;
        font-weight: 700; border: none; border-radius: 7px;
    }
    QPushButton:hover { background-color: #0369a1; }
    QPushButton:pressed { background-color: #075985; }
    QPushButton:disabled { background-color: #cbd5e1; color: #64748b; }
"""

SUCCESS_BTN = """
    QPushButton {
        background-color: #059669; color: #ffffff;
        font-weight: 600; border: none; border-radius: 6px;
    }
    QPushButton:hover { background-color: #047857; }
    QPushButton:disabled { background-color: #cbd5e1; color: #64748b; }
"""


# ============================================================
# Поток: загрузка пропусков класса
# ============================================================
class MissingClassLoadThread(QThread):
    """
    Двухэтапная загрузка:
      1) /reports/api/missing/by_class_unit/json — какие даты у учеников
         с пропусками.
      2) /reports/api/missing/by_student/json по каждой такой дате —
         детализация по предметам.
    """
    progress = Signal(int, int, str)
    finished = Signal(dict)   # {class_name: {students, records}}
    error = Signal(str)
    log = Signal(str)

    def __init__(self, auth, class_info, students,
                 start_date, end_date):
        super().__init__()
        self.auth = auth
        self.class_info = class_info
        self.students = students          # [{id, name}, ...]
        self.start_date = start_date      # datetime
        self.end_date = end_date          # datetime
        self._is_running = True

    def stop(self):
        self._is_running = False

    # ------------------------------------------------------------
    # Запросы
    # ------------------------------------------------------------
    def _fetch_by_class_unit(self):
        """
        Один запрос по классу за весь период.
        Возвращает {student_id: [date_str, ...]}, где есть пропуски.
        """
        class_unit_id = self.class_info["id"]
        begin_date = self.start_date.strftime("%d.%m.%Y")
        end_date = self.end_date.strftime("%d.%m.%Y")
        try:
            data = self.auth.fetch(
                "https://dnevnik.mos.ru/reports/api/"
                "missing/by_class_unit/json",
                params={
                    "begin_date": begin_date,
                    "end_date": end_date,
                    "class_unit_id": class_unit_id,
                    "pid": self.auth.pid,
                }
            )
        except Exception as e:
            self.log.emit(f"❌ Ошибка by_class_unit: {e}")
            return {}

        if not isinstance(data, dict):
            self.log.emit(f"⚠️ by_class_unit вернул не dict: {type(data)}")
            return {}

        result = {}
        for st in (data.get("students") or []):
            sid = st.get("student_id")
            if sid is None:
                continue
            dates_with_missing = []
            for d in (st.get("dates") or []):
                hours = d.get("missing_hours")
                if hours is None:
                    continue
                try:
                    if int(hours) > 0:
                        dates_with_missing.append(d.get("date"))
                except Exception:
                    continue
            if dates_with_missing:
                result[sid] = dates_with_missing
        return result

    def _fetch_by_student(self, student_id, date_str):
        """Детализация пропусков ученика за конкретный день."""
        try:
            data = self.auth.fetch(
                "https://dnevnik.mos.ru/reports/api/"
                "missing/by_student/json",
                params={
                    "date": date_str,
                    "pid": self.auth.pid,
                    "student_id": student_id,
                }
            )
            if isinstance(data, list):
                return data
        except Exception as e:
            self.log.emit(
                f"⚠️ by_student {student_id}@{date_str}: {e}"
            )
        return []

    # ------------------------------------------------------------
    # Основной цикл
    # ------------------------------------------------------------
    def run(self):
        try:
            if not self.auth:
                self.error.emit("Нет авторизации")
                self.finished.emit({})
                return

            class_name = self.class_info["name"]

            # === Шаг 1: by_class_unit ===
            self.log.emit(
                f"📡 {class_name}: запрос by_class_unit "
                f"({self.start_date.strftime('%d.%m.%Y')}–"
                f"{self.end_date.strftime('%d.%m.%Y')})..."
            )
            dates_by_student = self._fetch_by_class_unit()
            # Отчёт портала может содержать выбывших — оставляем только
            # тех, кто есть в списке обучающихся класса.
            active_ids = {s["id"] for s in self.students}
            skipped = [sid for sid in dates_by_student
                       if sid not in active_ids]
            if skipped:
                dates_by_student = {
                    sid: dates for sid, dates in dates_by_student.items()
                    if sid in active_ids}
                self.log.emit(
                    f"🚪 {class_name}: пропущено выбывших (нет в списке "
                    f"класса): {len(skipped)}, ID: "
                    f"{', '.join(str(i) for i in skipped)}"
                )
            total_pairs = sum(len(v) for v in dates_by_student.values())
            self.log.emit(
                f"📅 {class_name}: учеников с пропусками "
                f"{len(dates_by_student)}, пар (ученик, дата) {total_pairs}"
            )

            if not dates_by_student:
                self.finished.emit({
                    class_name: {
                        "class_info": self.class_info,
                        "students": self.students,
                        "records": [],
                    }
                })
                return

            # === Шаг 2: by_student по каждой паре ===
            name_by_id = {s["id"]: s["name"] for s in self.students}
            records = []
            processed = 0
            for sid, dates_list in dates_by_student.items():
                if not self._is_running:
                    self.log.emit("⏹ Остановка загрузки...")
                    break
                sname = name_by_id[sid]
                for date_str in dates_list:
                    if not self._is_running:
                        break
                    processed += 1
                    self.progress.emit(processed, total_pairs, sname)
                    details = self._fetch_by_student(sid, date_str)
                    for d in details:
                        reason_name = d.get(
                            "nonattendance_reason_name", "Не указано"
                        )
                        records.append({
                            "student_id": sid,
                            "student_name": sname,
                            "date": date_str,
                            "subject": d.get("subject_name", ""),
                            "teacher": d.get("teacher_fio", ""),
                            "topic": d.get("lesson_topic", ""),
                            "reason": reason_name,
                            "kind": "б" if is_sick_reason(reason_name)
                                    else "н",
                        })

            self.finished.emit({
                class_name: {
                    "class_info": self.class_info,
                    "students": self.students,
                    "records": records,
                }
            })

        except Exception as e:
            import traceback
            self.error.emit(
                f"{type(e).__name__}: {e}\n\n{traceback.format_exc()}"
            )
            self.finished.emit({})


# ============================================================
# Диалог детализации пропусков
# ============================================================
class MissingDetailDialog(QDialog):
    def __init__(self, student_name, subject, records, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"📋 {student_name} — {subject}")
        self.resize(900, 500)

        layout = QVBoxLayout(self)

        title = QLabel(
            f"<b>Ученик:</b> {student_name}<br>"
            f"<b>Предмет:</b> {subject}<br>"
            f"<b>Всего записей:</b> {len(records)}"
        )
        title.setStyleSheet(
            "padding: 8px; background: #f0f9ff; border-radius: 6px;"
        )
        layout.addWidget(title)

        table = QTableWidget()
        table.setColumnCount(5)
        table.setHorizontalHeaderLabels(
            ["Дата", "Тема урока", "Учитель", "Причина", "Тип"]
        )
        table.setRowCount(len(records))
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for i, r in enumerate(records):
            table.setItem(i, 0, QTableWidgetItem(r.get("date", "")))
            table.setItem(i, 1, QTableWidgetItem(r.get("topic", "")))
            table.setItem(i, 2, QTableWidgetItem(r.get("teacher", "")))
            table.setItem(i, 3, QTableWidgetItem(r.get("reason", "")))
            kind = r.get("kind") or (
                "б" if is_sick_reason(r.get("reason")) else "н")
            kind_item = QTableWidgetItem(kind)
            kind_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if kind == "б":
                kind_item.setBackground(QColor(186, 230, 253))
            table.setItem(i, 4, kind_item)
        table.resizeColumnsToContents()
        table.setColumnWidth(1, 350)
        layout.addWidget(table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)


# ============================================================
# Вкладка
# ============================================================
class MissingClassTab(QWidget):
    """Вкладка «📊 Пропуски по классам»."""
    log_signal = Signal(str)

    def __init__(self, parent):
        super().__init__()
        self.main_window = parent
        self.auth = None
        self.academic_year_id = 14
        self.classes_list = []
        self.selected_class = None
        self.selected_level = None
        self._is_loading = False
        self.load_thread = None

        # Данные после загрузки:
        self._loaded_results = {}     # {class_name: {class_info, students, records}}
        self._matrix_rows = []        # [(class, student), ...]
        self._matrix_cells = {}       # {(class, student, subject): {"count": N, "records": [...]}}
        self.subjects_order = []
        self.initUI()
        self.log_signal.connect(self.append_to_console)

    # ================================================================
    # UI
    # ================================================================
    def initUI(self):
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(7)
        main_layout.setContentsMargins(10, 8, 10, 8)

        title = QLabel("📊  Пропуски по классам")
        title.setStyleSheet(
            "font-size: 13pt; font-weight: 700; color: #0f172a; "
            "padding: 2px 0 6px 0;"
        )
        main_layout.addWidget(title)

        subtitle = QLabel(
            "Матрица «ученики × предметы». В ячейке пропуски разделены: "
            "число — «н» (без уважительной причины), число с «б» — по "
            "болезни. Двойной клик по ячейке — детализация."
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #64748b; margin-bottom: 4px;")
        main_layout.addWidget(subtitle)

        # === Верхняя панель ===
        selector_group = QGroupBox("🎯  Период и класс")
        selector_layout = QGridLayout(selector_group)
        selector_layout.setVerticalSpacing(10)
        selector_layout.setHorizontalSpacing(12)

        # Строка 1: период
        selector_layout.addWidget(QLabel("Период с:"), 0, 0)
        self.start_date_edit = QDateEdit()
        self.start_date_edit.setCalendarPopup(True)
        self.start_date_edit.setDisplayFormat("dd.MM.yyyy")
        self.start_date_edit.setMinimumHeight(26)
        self.start_date_edit.setMinimumWidth(130)

        today = datetime.now()
        if today.month >= 9:
            default_start = QDate(today.year, 9, 1)
        else:
            default_start = QDate(today.year - 1, 9, 1)
        self.start_date_edit.setDate(default_start)
        selector_layout.addWidget(self.start_date_edit, 0, 1)

        selector_layout.addWidget(QLabel("по:"), 0, 2)
        self.end_date_edit = QDateEdit()
        self.end_date_edit.setCalendarPopup(True)
        self.end_date_edit.setDisplayFormat("dd.MM.yyyy")
        self.end_date_edit.setMinimumHeight(26)
        self.end_date_edit.setMinimumWidth(130)
        self.end_date_edit.setDate(QDate.currentDate())
        selector_layout.addWidget(self.end_date_edit, 0, 3)

        # Кнопки периода
        period_btn_layout = QHBoxLayout()
        period_btn_layout.setSpacing(6)
        period_styles = [
            ("Т1", "Сен-Ноя", "#1d4ed8", "#eff6ff"),
            ("Т2", "Дек-Фев", "#7c3aed", "#f5f3ff"),
            ("Т3", "Мар-Май", "#059669", "#ecfdf5"),
            ("П1", "Сен-Дек", "#0369a1", "#f0f9ff"),
            ("П2", "Янв-Май", "#c2410c", "#fff7ed"),
            ("Год", "Весь год", "#475569", "#f8fafc"),
        ]
        self._period_buttons = []
        for code, tooltip, color, bg in period_styles:
            btn = QPushButton(code)
            btn.setToolTip(tooltip)
            btn.setMaximumWidth(60)
            btn.setMinimumHeight(26)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {bg}; color: {color};
                    border: 1px solid {color}40;
                    font-weight: 700; font-size: 9pt;
                }}
                QPushButton:hover {{ background: {color}; color: #ffffff; }}
            """)
            btn.clicked.connect(lambda _, c=code: self._set_period(c))
            period_btn_layout.addWidget(btn)
            self._period_buttons.append(btn)

        period_wrap = QWidget()
        period_wrap.setLayout(period_btn_layout)
        selector_layout.addWidget(period_wrap, 0, 4, 1, 3)

        # Строка 2: параллель + класс
        selector_layout.addWidget(QLabel("Параллель:"), 1, 0)
        self.level_combo = QComboBox()
        self.level_combo.setMinimumWidth(120)
        self.level_combo.currentIndexChanged.connect(self.on_level_changed)
        selector_layout.addWidget(self.level_combo, 1, 1)

        selector_layout.addWidget(QLabel("Класс:"), 1, 2)
        self.class_combo = QComboBox()
        self.class_combo.setMinimumWidth(150)
        self.class_combo.currentIndexChanged.connect(self.on_class_changed)
        selector_layout.addWidget(self.class_combo, 1, 3)

        self.ndo_cb = QCheckBox("Включать учащихся НДО")
        self.ndo_cb.setToolTip("Показывать классы надомного обучения (НДО) "
                               "в списке классов и в загрузке параллели.")
        self.ndo_cb.toggled.connect(self._on_ndo_toggled)
        selector_layout.addWidget(self.ndo_cb, 1, 4, 1, 3)

        selector_layout.addWidget(QLabel("Показывать:"), 2, 0)
        self.view_combo = QComboBox()
        self.view_combo.addItems([
            "н и б раздельно",
            "Все пропуски (н + б)",
            "Только н (без уваж. причины)",
            "Только б (по болезни)",
        ])
        self.view_combo.setMinimumWidth(200)
        self.view_combo.currentIndexChanged.connect(self._on_view_changed)
        selector_layout.addWidget(self.view_combo, 2, 1, 1, 3)

        # Строка 3: кнопки загрузки и экспорта
        self.load_btn = QPushButton("📥  Загрузить пропуски")
        self.load_btn.setEnabled(False)
        self.load_btn.setMinimumHeight(30)
        self.load_btn.setStyleSheet(
            PRIMARY_BTN + "QPushButton { font-size: 9.5pt; }"
        )
        self.load_btn.clicked.connect(self.load_missing_data)
        selector_layout.addWidget(self.load_btn, 3, 0, 1, 2)

        self.load_all_btn = QPushButton("📥  Загрузить всю параллель")
        self.load_all_btn.setEnabled(False)
        self.load_all_btn.setMinimumHeight(30)
        self.load_all_btn.setStyleSheet("""
            QPushButton {
                background: #e0f2fe; color: #0369a1;
                border: 1px solid #7dd3fc; font-weight: 700;
                border-radius: 7px; font-size: 9.5pt;
            }
            QPushButton:hover { background: #bae6fd; }
            QPushButton:disabled {
                background: #f1f5f9; color: #94a3b8;
                border-color: #e2e8f0;
            }
        """)
        self.load_all_btn.clicked.connect(self.load_parallel)
        selector_layout.addWidget(self.load_all_btn, 3, 2, 1, 2)

        self.export_btn = QPushButton("📊  Экспорт в Excel")
        self.export_btn.setEnabled(False)
        self.export_btn.setMinimumHeight(30)
        self.export_btn.setStyleSheet(
            SUCCESS_BTN + "QPushButton { font-size: 9.5pt; }"
        )
        self.export_btn.clicked.connect(self.export_to_excel)
        selector_layout.addWidget(self.export_btn, 3, 4, 1, 3)

        self.building_bar = BuildingBar(
            auth_getter=lambda: self.auth)
        self.building_bar.changed.connect(
            lambda: self._on_ndo_toggled(True))
        self.building_bar.refreshed.connect(
            lambda: self._on_ndo_toggled(True))
        selector_layout.addWidget(self.building_bar, 4, 0, 1, 7)

        main_layout.addWidget(selector_group)

        # === Прогресс ===
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        main_layout.addWidget(self.progress_bar)

        # === Матрица ===
        matrix_group = QGroupBox("📋  Матрица пропусков")
        matrix_layout = QVBoxLayout(matrix_group)
        self.matrix_table = QTableWidget()
        self.matrix_table.setAlternatingRowColors(True)
        self.matrix_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.matrix_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectItems
        )
        self.matrix_table.setSortingEnabled(False)
        self.matrix_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Interactive
        )
        self.matrix_table.verticalHeader().setDefaultSectionSize(26)
        self.matrix_table.doubleClicked.connect(self.on_cell_double_clicked)
        matrix_layout.addWidget(self.matrix_table)
        main_layout.addWidget(matrix_group, 1)

        # === Консоль ===
        self.console = ConsoleWidget()
        main_layout.addWidget(self.console)

        self.setStyleSheet(TAB_STYLE)
        self.set_controls_enabled(False)

    # ================================================================
    # Управление
    # ================================================================
    def set_controls_enabled(self, enabled):
        self.level_combo.setEnabled(enabled)
        self.class_combo.setEnabled(enabled)
        self.start_date_edit.setEnabled(enabled)
        self.end_date_edit.setEnabled(enabled)
        for btn in self._period_buttons:
            btn.setEnabled(enabled)
        self.load_btn.setEnabled(enabled and self.selected_class is not None)
        self.load_all_btn.setEnabled(enabled and self.selected_level is not None)

    # ================================================================
    # Авторизация
    # ================================================================
    def on_auth_updated(self, auth):
        self.auth = auth
        if auth:
            self.log_signal.emit("✅ Авторизация получена. Загружаю классы...")
            self.load_classes()
        else:
            self.set_controls_enabled(False)

    def on_academic_year_updated(self, aid):
        self.academic_year_id = aid
        if self.auth:
            self.auth.aid = str(aid)
            self.auth.curr_aid = str(aid)
            self.load_classes()

    def load_classes(self):
        self.log_signal.emit("📚 Загрузка списка классов...")
        from collector import MarksDataCollector
        collector = MarksDataCollector(self.auth)
        self.classes_list = collector.get_classes()
        if not self.classes_list:
            self.log_signal.emit("⚠️ Не удалось загрузить список классов")
            return
        self.building_bar.set_names([c["name"] for c in self.classes_list])
        levels = sorted(
            set(c["level"] for c in self._visible_classes()
                if 1 <= c["level"] <= 11)
        )
        self.level_combo.clear()
        self.level_combo.addItem("Выберите параллель", None)
        for level in levels:
            self.level_combo.addItem(f"{level} класс", level)
        self.set_controls_enabled(True)
        self.log_signal.emit(
            f"✅ Загружено классов: {len(self.classes_list)} "
            f"(НДО: {sum(1 for c in self.classes_list if c.get('is_ndo'))})")

    def _visible_classes(self):
        inc = self.ndo_cb.isChecked()
        bar = getattr(self, "building_bar", None)
        return [c for c in self.classes_list
                if (inc or not c.get("is_ndo"))
                and (bar is None or bar.matches(c["name"]))]

    def _on_ndo_toggled(self, _on):
        if not self.classes_list:
            return
        cur_level = self.level_combo.currentData()
        levels = sorted(set(c["level"] for c in self._visible_classes()
                            if 1 <= c["level"] <= 11))
        self.level_combo.blockSignals(True)
        self.level_combo.clear()
        self.level_combo.addItem("Выберите параллель", None)
        for level in levels:
            self.level_combo.addItem(f"{level} класс", level)
        idx = self.level_combo.findData(cur_level)
        self.level_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.level_combo.blockSignals(False)
        self.on_level_changed(self.level_combo.currentIndex())

    def on_level_changed(self, index):
        self.class_combo.clear()
        self.class_combo.addItem("Выберите класс", None)
        self.selected_class = None
        self.selected_level = self.level_combo.currentData()
        self.load_btn.setEnabled(False)

        if not self.selected_level:
            self.load_all_btn.setEnabled(False)
            return

        for c in self._visible_classes():
            if c["level"] == self.selected_level:
                self.class_combo.addItem(
                    c["name"] + (" (НДО)" if c.get("is_ndo") else ""), c)

        self.load_all_btn.setEnabled(True)

    def on_class_changed(self, index):
        class_info = self.class_combo.currentData()
        self.selected_class = class_info
        self.load_btn.setEnabled(class_info is not None)

    # ================================================================
    # Период
    # ================================================================
    def _set_period(self, period_type: str):
        today = datetime.now()
        if today.month >= 9:
            academic_start = today.year
        else:
            academic_start = today.year - 1
        academic_end = academic_start + 1

        periods = {
            "Т1": ((1, 9, academic_start), (30, 11, academic_start)),
            "Т2": ((1, 12, academic_start), (28, 2, academic_end)),
            "Т3": ((1, 3, academic_end), (31, 5, academic_end)),
            "П1": ((1, 9, academic_start), (31, 12, academic_start)),
            "П2": ((1, 1, academic_end), (31, 5, academic_end)),
            "Год": ((1, 9, academic_start), (31, 5, academic_end)),
        }
        if period_type not in periods:
            return

        (sd, sm, sy), (ed, em, ey) = periods[period_type]
        try:
            self.start_date_edit.setDate(QDate(sy, sm, sd))
            self.end_date_edit.setDate(QDate(ey, em, ed))
            self.log_signal.emit(
                f"[i] Установлен период {period_type}: "
                f"{QDate(sy, sm, sd).toString('dd.MM.yyyy')} — "
                f"{QDate(ey, em, ed).toString('dd.MM.yyyy')}"
            )
        except Exception as e:
            self.log_signal.emit(
                f"⚠️ Не удалось установить период {period_type}: {e}"
            )

    def _get_period(self):
        s = self.start_date_edit.date()
        e = self.end_date_edit.date()
        return (datetime(s.year(), s.month(), s.day()),
                datetime(e.year(), e.month(), e.day()))

    # ================================================================
    # Загрузка
    # ================================================================
    def load_missing_data(self):
        if not self.selected_class or not self.auth:
            QMessageBox.warning(self, "Ошибка", "Выберите класс!")
            return
        self._start_load([self.selected_class])

    def load_parallel(self):
        if not self.selected_level or not self.auth:
            QMessageBox.warning(self, "Ошибка", "Выберите параллель!")
            return
        classes = [c for c in self._visible_classes()
                   if c["level"] == self.selected_level]
        if not classes:
            QMessageBox.warning(self, "Ошибка", "Нет классов в параллели.")
            return
        self._start_load(classes)

    def _start_load(self, classes):
        if self._is_loading:
            QMessageBox.information(
                self, "Подождите", "Загрузка уже выполняется."
            )
            return

        start_dt, end_dt = self._get_period()
        if start_dt > end_dt:
            QMessageBox.warning(
                self, "Ошибка", "Дата начала позже даты окончания."
            )
            return

        self._is_loading = True
        self._classes_to_load = list(classes)
        self._current_class_idx = 0
        self._loaded_results = {}

        self.load_btn.setEnabled(False)
        self.load_all_btn.setEnabled(False)
        self.export_btn.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)

        self._start_dt = start_dt
        self._end_dt = end_dt

        self._load_next_class()

    def _load_next_class(self):
        if self._current_class_idx >= len(self._classes_to_load):
            self._on_all_loaded()
            return

        class_info = self._classes_to_load[self._current_class_idx]
        class_name = class_info["name"]
        self.log_signal.emit(
            f"📚 Класс {class_name} "
            f"({self._current_class_idx + 1}/{len(self._classes_to_load)})"
        )

        try:
            from collector import MarksDataCollector
            collector = MarksDataCollector(self.auth)
            students_raw = collector.get_students_for_class(class_info["id"])
            students = []
            for s in students_raw:
                sid = s.get("id")
                if sid is None:
                    continue
                students.append({
                    "id": sid,
                    "name": self._get_student_full_name(s),
                })
            students.sort(key=lambda s: s["name"])
        except Exception as e:
            self.log_signal.emit(f"❌ Ошибка получения учеников: {e}")
            self._current_class_idx += 1
            self._load_next_class()
            return

        if not students:
            self.log_signal.emit(f"⚠️ Нет учеников в классе {class_name}")
            self._current_class_idx += 1
            self._load_next_class()
            return

        self._current_class_info = class_info
        self._current_students = students

        self.load_thread = MissingClassLoadThread(
            self.auth, class_info, students,
            self._start_dt, self._end_dt,
        )
        self.load_thread.progress.connect(self._on_progress)
        self.load_thread.log.connect(self.append_to_console)
        self.load_thread.finished.connect(self._on_class_loaded)
        self.load_thread.error.connect(
            lambda e: self.log_signal.emit(f"❌ {e}")
        )
        self.load_thread.start()

    def _on_progress(self, cur, total, name):
        pct = int(cur / total * 100) if total else 0
        self.progress_bar.setValue(pct)
        self.progress_bar.setFormat(
            f"Класс {self._current_class_info['name']}: "
            f"{cur}/{total} — {name[:40]} ({pct}%)"
        )
        QApplication.processEvents()

    def _on_class_loaded(self, results):
        class_name = self._current_class_info["name"]
        if class_name in results:
            self._loaded_results[class_name] = results[class_name]
            self.log_signal.emit(
                f"✅ Класс {class_name}: "
                f"загружено записей {len(results[class_name]['records'])}"
            )
        self._current_class_idx += 1
        self._load_next_class()

    def _on_all_loaded(self):
        self._is_loading = False
        self.progress_bar.setVisible(False)
        self.load_btn.setEnabled(True)
        self.load_all_btn.setEnabled(True)
        self.export_btn.setEnabled(True)

        if self._loaded_results:
            stat = defaultdict(int)
            for data in self._loaded_results.values():
                for rec in data["records"]:
                    stat[(rec.get("reason") or "Не указано",
                          "б" if is_sick_reason(rec.get("reason")) else "н")] += 1
            if stat:
                self.log_signal.emit(
                    "📋 Причины пропусков: " + "; ".join(
                        f"{r} → {k}: {v}" for (r, k), v in
                        sorted(stat.items(), key=lambda kv: -kv[1])))
            self._build_matrix(self._loaded_results)

    # ================================================================
    # Матрица
    # ================================================================
    def _build_matrix(self, results):
        # Собираем все предметы
        subjects_set = set()
        for data in results.values():
            for rec in data["records"]:
                if rec["subject"]:
                    subjects_set.add(rec["subject"])
        self.subjects_order = sorted(subjects_set)

        rows = []
        cells = {}  # {(class, student, subject): {"count": N, "records": [...]}}

        for class_name, data in results.items():
            by_student_subject = defaultdict(lambda: defaultdict(list))
            for rec in data["records"]:
                by_student_subject[rec["student_name"]][rec["subject"]].append(rec)

            for st in data["students"]:
                sname = st["name"]
                rows.append((class_name, sname))
                for subj in self.subjects_order:
                    recs = by_student_subject.get(sname, {}).get(subj, [])
                    nb = sum(1 for r in recs if is_sick_reason(r.get("reason")))
                    cells[(class_name, sname, subj)] = {
                        "count": len(recs),
                        "n": len(recs) - nb,
                        "b": nb,
                        "records": recs,
                    }

        self._matrix_rows = rows
        self._matrix_cells = cells
        self._display_matrix()

    def _on_view_changed(self, _idx=0):
        if self._matrix_rows:
            self._display_matrix()

    @staticmethod
    def _cell_view(n, b, mode):
        """-> (текст, число для цвета, «болезнь» ли)."""
        if mode == 0:
            if n and b:
                return f"{n} + {b}б", n, False
            if n:
                return str(n), n, False
            if b:
                return f"{b}б", b, True
            return "", 0, False
        if mode == 1:
            t = n + b
            return (str(t) if t else ""), t, False
        if mode == 2:
            return (str(n) if n else ""), n, False
        return (str(b) if b else ""), b, True

    @staticmethod
    def _total_columns(mode):
        if mode == 0:
            return [("Всего н", lambda n, b: n),
                    ("Всего б", lambda n, b: b),
                    ("Всего", lambda n, b: n + b)]
        if mode == 1:
            return [("Всего", lambda n, b: n + b)]
        if mode == 2:
            return [("Всего н", lambda n, b: n)]
        return [("Всего б", lambda n, b: b)]

    def _paint_cell(self, item, cnt, sick):
        if sick:
            self._colorize_sick(item, cnt)
        else:
            self._colorize_cell(item, cnt)

    def _display_matrix(self):
        subjects = self.subjects_order
        rows = self._matrix_rows
        mode = self.view_combo.currentIndex()
        tcols = self._total_columns(mode)
        bold = QFont("", -1, QFont.Weight.Bold)

        headers = ["Класс", "Ученик"] + \
                  [self._short_subject(s) for s in subjects] + \
                  [h for h, _ in tcols]
        self.matrix_table.setColumnCount(len(headers))
        self.matrix_table.setHorizontalHeaderLabels(headers)
        self.matrix_table.setRowCount(len(rows) + 1)

        col_n = defaultdict(int)     # итоги по предметам
        col_b = defaultdict(int)
        grand_n = grand_b = 0

        for i, (cls, sname) in enumerate(rows):
            self.matrix_table.setItem(i, 0, QTableWidgetItem(cls))
            self.matrix_table.setItem(i, 1, QTableWidgetItem(sname))

            tn = tb = 0
            for j, subj in enumerate(subjects):
                cell = self._matrix_cells.get((cls, sname, subj), {})
                n, b = cell.get("n", 0), cell.get("b", 0)
                tn += n
                tb += b
                col_n[j] += n
                col_b[j] += b
                text, cnt, sick = self._cell_view(n, b, mode)
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._paint_cell(item, cnt, sick)
                self.matrix_table.setItem(i, 2 + j, item)
            grand_n += tn
            grand_b += tb

            for k, (_, fn) in enumerate(tcols):
                it = QTableWidgetItem(str(fn(tn, tb)))
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it.setFont(bold)
                self.matrix_table.setItem(i, 2 + len(subjects) + k, it)

        # Строка «Итого»
        total_row = len(rows)
        itog_item = QTableWidgetItem("Итого")
        itog_item.setFont(bold)
        itog_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.matrix_table.setItem(total_row, 0, itog_item)
        self.matrix_table.setItem(total_row, 1, QTableWidgetItem(""))

        for j in range(len(subjects)):
            text, cnt, sick = self._cell_view(col_n[j], col_b[j], mode)
            item = QTableWidgetItem(text)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setFont(bold)
            self._paint_cell(item, cnt, sick)
            self.matrix_table.setItem(total_row, 2 + j, item)

        for k, (_, fn) in enumerate(tcols):
            it = QTableWidgetItem(str(fn(grand_n, grand_b)))
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            it.setFont(bold)
            it.setBackground(QColor(219, 234, 254))
            self.matrix_table.setItem(total_row, 2 + len(subjects) + k, it)

        self.matrix_table.setColumnWidth(0, 70)
        self.matrix_table.setColumnWidth(1, 200)
        for j in range(len(subjects)):
            self.matrix_table.setColumnWidth(2 + j, 100)
        for k in range(len(tcols)):
            self.matrix_table.setColumnWidth(2 + len(subjects) + k, 90)

    def _colorize_sick(self, item, count):
        if count == 0:
            item.setBackground(QColor(255, 255, 255))
        elif count <= 2:
            item.setBackground(QColor(224, 242, 254))
        else:
            item.setBackground(QColor(186, 230, 253))

    def _colorize_cell(self, item, count):
        if count == 0:
            item.setBackground(QColor(255, 255, 255))
            return
        if count <= 2:
            item.setBackground(QColor(254, 249, 195))
        elif count <= 5:
            item.setBackground(QColor(254, 215, 170))
        else:
            item.setBackground(QColor(254, 202, 202))

    def _short_subject(self, name):
        if not name:
            return ""
        mapping = {
            "Алгебра и начала математического анализа": "Алгебра",
            "Иностранный (английский) язык": "Англ. язык",
            "Иностранный (немецкий) язык": "Нем. язык",
            "Иностранный (французский) язык": "Фр. язык",
            "Основы безопасности и защиты Родины": "ОБЗР",
            "Физическая культура": "Физкультура",
            "Индивидуальный проект": "Индивид. проект",
            "Практикум ЕГЭ по информатике": "Практ. ЕГЭ Инф.",
            "Вероятность и статистика": "Вероятн. и стат.",
            "Русский язык": "Русский яз.",
        }
        if name in mapping:
            return mapping[name]
        return name if len(name) <= 15 else name[:13] + "…"

    # ================================================================
    # Клик по ячейке
    # ================================================================
    def on_cell_double_clicked(self, index):
        row = index.row()
        col = index.column()
        if col < 2 or col >= 2 + len(self.subjects_order):
            return
        if row >= len(self._matrix_rows):
            return

        subject = self.subjects_order[col - 2]
        cls, sname = self._matrix_rows[row]
        cell = self._matrix_cells.get(
            (cls, sname, subject), {"records": []}
        )
        records = cell.get("records", [])
        if not records:
            QMessageBox.information(
                self, "Пусто",
                f"У {sname} нет пропусков по предмету «{subject}»."
            )
            return

        dlg = MissingDetailDialog(sname, subject, records, self)
        dlg.exec()

    # ================================================================
    # Экспорт в Excel
    # ================================================================
    def export_to_excel(self):
        if not self._loaded_results:
            QMessageBox.warning(
                self, "Ошибка", "Сначала загрузите данные."
            )
            return

        try:
            from openpyxl import Workbook
            from openpyxl.styles import Alignment, Font, PatternFill
            from openpyxl.utils import get_column_letter
        except ImportError:
            QMessageBox.warning(
                self, "Ошибка", "Модуль openpyxl не установлен."
            )
            return

        # Один класс — один файл. Параллель — папка с файлами.
        if len(self._loaded_results) == 1:
            class_name = list(self._loaded_results.keys())[0]
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            default_name = f"Пропуски_{class_name}_{timestamp}.xlsx"
            file_path, _ = QFileDialog.getSaveFileName(
                self, "Сохранить отчёт", default_name,
                "Excel files (*.xlsx)"
            )
            if not file_path:
                return
            self._save_class_report(
                class_name, self._loaded_results[class_name], file_path
            )
            QMessageBox.information(
                self, "Готово", f"Отчёт сохранён:\n{file_path}"
            )
        else:
            folder = QFileDialog.getExistingDirectory(
                self, "Выберите папку для сохранения отчётов"
            )
            if not folder:
                return
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            saved = []
            for class_name, data in self._loaded_results.items():
                safe_name = class_name.replace(" ", "_")
                file_path = os.path.join(
                    folder, f"Пропуски_{safe_name}_{timestamp}.xlsx"
                )
                self._save_class_report(class_name, data, file_path)
                saved.append(file_path)
            QMessageBox.information(
                self, "Готово",
                f"Сохранено отчётов: {len(saved)}\n\n"
                + "\n".join(os.path.basename(p) for p in saved)
            )

    def _save_class_report(self, class_name, data, file_path):
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        wb = Workbook()

        subjects_set = set()
        for rec in data["records"]:
            if rec["subject"]:
                subjects_set.add(rec["subject"])
        subjects = sorted(subjects_set)

        header_font = Font(bold=True, color="FFFFFF", size=11)
        header_fill = PatternFill(
            start_color="0284C7", end_color="0284C7", fill_type="solid"
        )
        header_align = Alignment(
            horizontal="center", vertical="center", wrap_text=True
        )
        yellow = PatternFill(
            start_color="FEF9C3", end_color="FEF9C3", fill_type="solid"
        )
        orange = PatternFill(
            start_color="FED7AA", end_color="FED7AA", fill_type="solid"
        )
        red = PatternFill(
            start_color="FECACA", end_color="FECACA", fill_type="solid"
        )
        blue_l = PatternFill(
            start_color="E0F2FE", end_color="E0F2FE", fill_type="solid"
        )
        blue_d = PatternFill(
            start_color="BAE6FD", end_color="BAE6FD", fill_type="solid"
        )

        def write_matrix(ws, kind):
            """kind: None — все пропуски, «н» или «б» — только этот тип."""
            def is_b(rec):
                return is_sick_reason(rec.get("reason"))

            recs_all = [r for r in data["records"]
                        if kind is None
                        or (kind == "б") == is_b(r)]
            by_ss = defaultdict(lambda: defaultdict(list))
            for rec in recs_all:
                by_ss[rec["student_name"]][rec["subject"]].append(rec)

            extra = ["в т.ч. н", "в т.ч. б"] if kind is None else []
            headers = ["Класс", "Ученик"] + subjects + ["Всего"] + extra
            ws.append(headers)
            for c in range(1, len(headers) + 1):
                cell = ws.cell(row=1, column=c)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = header_align

            def paint(cell, val):
                if not val:
                    return
                if kind == "б":
                    cell.fill = blue_l if val <= 2 else blue_d
                elif val <= 2:
                    cell.fill = yellow
                elif val <= 5:
                    cell.fill = orange
                else:
                    cell.fill = red

            for st in data["students"]:
                sname = st["name"]
                total = 0
                row = [class_name, sname]
                for subj in subjects:
                    cnt = len(by_ss.get(sname, {}).get(subj, []))
                    total += cnt
                    row.append(cnt if cnt else "")
                row.append(total)
                if kind is None:
                    sb = sum(1 for subj in subjects
                             for r in by_ss.get(sname, {}).get(subj, [])
                             if is_b(r))
                    row += [total - sb, sb]
                ws.append(row)
                row_idx = ws.max_row
                for j in range(len(subjects)):
                    cell = ws.cell(row=row_idx, column=3 + j)
                    paint(cell, int(cell.value) if cell.value else 0)
                ws.cell(row=row_idx, column=3 + len(subjects)).font = \
                    Font(bold=True)

            itog_row = ["Итого", ""]
            grand_total = 0
            grand_b = 0
            for subj in subjects:
                sn = 0
                for st in data["students"]:
                    lst = by_ss.get(st["name"], {}).get(subj, [])
                    sn += len(lst)
                    grand_b += sum(1 for r in lst if is_b(r))
                grand_total += sn
                itog_row.append(sn if sn else "")
            itog_row.append(grand_total)
            if kind is None:
                itog_row += [grand_total - grand_b, grand_b]
            ws.append(itog_row)
            itog_row_idx = ws.max_row
            for c in range(1, len(headers) + 1):
                cell = ws.cell(row=itog_row_idx, column=c)
                cell.font = Font(bold=True)
                cell.fill = PatternFill(
                    start_color="DBEAFE", end_color="DBEAFE",
                    fill_type="solid"
                )

            ws.column_dimensions['A'].width = 10
            ws.column_dimensions['B'].width = 30
            for c in range(3, len(headers) + 1):
                ws.column_dimensions[get_column_letter(c)].width = 14
            ws.freeze_panes = "C2"

        ws = wb.active
        ws.title = "Матрица"
        write_matrix(ws, None)
        write_matrix(wb.create_sheet("Матрица н"), "н")
        write_matrix(wb.create_sheet("Матрица болезнь"), "б")

        # === Лист 2: Детализация ===
        ws2 = wb.create_sheet("Детализация")
        headers2 = [
            "Класс", "Ученик", "Предмет", "Дата",
            "Учитель", "Тема урока", "Причина", "Тип (н/б)"
        ]
        ws2.append(headers2)
        for c in range(1, len(headers2) + 1):
            cell = ws2.cell(row=1, column=c)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
        for rec in data["records"]:
            ws2.append([
                class_name,
                rec.get("student_name", ""),
                rec.get("subject", ""),
                rec.get("date", ""),
                rec.get("teacher", ""),
                rec.get("topic", ""),
                rec.get("reason", ""),
                "б" if is_sick_reason(rec.get("reason")) else "н",
            ])
        widths = {
            "A": 10, "B": 30, "C": 35, "D": 12,
            "E": 25, "F": 45, "G": 20, "H": 10,
        }
        for letter, w in widths.items():
            ws2.column_dimensions[letter].width = w
        ws2.freeze_panes = "A2"
        ws2.auto_filter.ref = ws2.dimensions

        for _ws in wb.worksheets:
            building_map.excel_add_column(_ws)

        wb.save(file_path)

    # ================================================================
    # Вспомогательные
    # ================================================================
    def _get_student_full_name(self, student):
        last = student.get("last_name", "")
        first = student.get("first_name", "")
        middle = student.get("middle_name", "")
        if not last and student.get("user_name"):
            parts = student.get("user_name", "").split()
            if len(parts) >= 1:
                last = parts[0]
            if len(parts) >= 2:
                first = parts[1]
            if len(parts) >= 3:
                middle = parts[2]
        parts = [p for p in (last, first, middle) if p]
        return " ".join(parts) if parts else student.get("short_name", "")

    def append_to_console(self, text):
        self.console.append_text(text)
        QApplication.processEvents()