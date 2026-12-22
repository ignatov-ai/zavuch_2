# -*- coding: utf-8 -*-
"""
Вкладка «Пропуски занятий».
Авторизация приходит из MainWindow через сигнал auth_updated.
Период задаётся двумя полями QDateEdit прямо в панели.
"""
import os
import csv
from collections import defaultdict
from datetime import datetime, timedelta
from PySide6.QtWidgets import *
from PySide6.QtCore import *
from PySide6.QtGui import *
from ui.console import ConsoleWidget
import building_map
from building_bar import BuildingBar


# ============================================================
# Единый стиль (оранжевый акцент — пропуски)
# ============================================================
TAB_STYLE = """
    QWidget {
        font-size: 9pt;
        color: #1e293b;
    }
    QGroupBox {
        font-size: 9.5pt;
        font-weight: 700;
        color: #c2410c;
        border: 1px solid #fdba74;
        border-radius: 8px;
        margin-top: 9px;
        padding: 12px 10px 8px 10px;
        background: #ffffff;
    }
    QGroupBox::title {
        subcontrol-origin: margin;
        left: 12px;
        padding: 0 6px;
    }
    QLineEdit {
        min-height: 24px;
        padding: 2px 8px;
        border: 1px solid #cbd5e1;
        border-radius: 5px;
        background: #ffffff;
    }
    QLineEdit:focus { border: 1px solid #ea580c; }
    QLineEdit:disabled {
        background: #f1f5f9;
        color: #94a3b8;
    }
    QPushButton {
        min-height: 24px;
        padding: 4px 12px;
        border: 1px solid #cbd5e1;
        border-radius: 5px;
        background: #f8fafc;
        color: #1e293b;
        font-weight: 500;
    }
    QPushButton:hover { background: #e2e8f0; }
    QPushButton:pressed { background: #cbd5e1; }
    QPushButton:disabled {
        background: #f1f5f9;
        color: #94a3b8;
        border-color: #e2e8f0;
    }
    QComboBox {
        min-height: 24px;
        padding: 2px 8px;
        border: 1px solid #cbd5e1;
        border-radius: 5px;
        background: #ffffff;
    }
    QDateEdit {
        min-height: 24px;
        padding: 2px 8px;
        border: 1px solid #cbd5e1;
        border-radius: 5px;
        background: #ffffff;
    }
    QDateEdit:focus { border: 1px solid #ea580c; }
    QTableWidget {
        border: 1px solid #e2e8f0;
        border-radius: 6px;
        gridline-color: #e2e8f0;
        alternate-background-color: #fff7ed;
    }
    QTableWidget::item { padding: 3px 6px; }
    QHeaderView::section {
        background: #f1f5f9;
        color: #1e293b;
        padding: 5px;
        border: none;
        border-right: 1px solid #e2e8f0;
        border-bottom: 1px solid #e2e8f0;
        font-weight: 600;
    }
    QLabel { color: #334155; }
"""

PRIMARY_BTN = """
    QPushButton {
        background-color: #ea580c;
        color: #ffffff;
        font-weight: 700;
        border: none;
        border-radius: 7px;
    }
    QPushButton:hover { background-color: #c2410c; }
    QPushButton:pressed { background-color: #9a3412; }
    QPushButton:disabled {
        background-color: #cbd5e1;
        color: #64748b;
    }
"""

SUCCESS_BTN = """
    QPushButton {
        background-color: #059669;
        color: #ffffff;
        font-weight: 600;
        border: none;
        border-radius: 6px;
    }
    QPushButton:hover { background-color: #047857; }
    QPushButton:disabled {
        background-color: #cbd5e1;
        color: #64748b;
    }
"""


class StudentMissingThread(QThread):
    """Пропуски одного ученика за период (школьный портал, ЕМИАС) —
    по тем же правилам, что и «Отчёт по болезням»."""
    progress = Signal(int, int, str)
    finished_ok = Signal(list, list)       # записи, предупреждения
    failed = Signal(str)
    log = Signal(str)

    def __init__(self, auth, class_info, student, start, end):
        super().__init__()
        self.auth = auth
        self.class_info = class_info
        self.student = student               # {id, name}
        self.start_dt = start
        self.end_dt = end

    def run(self):
        try:
            import missing_data
            from collector_illness import IllnessError
            try:
                records, errors, _ = missing_data.load_class_records(
                    self.auth, self.class_info, [self.student],
                    self.start_dt, self.end_dt, log=self.log.emit,
                    progress=lambda c, t, text: self.progress.emit(c, t, text),
                    only_student_ids=[self.student["id"]])
            except IllnessError as e:
                self.failed.emit(str(e))
                return
            self.finished_ok.emit(records, errors)
        except Exception as e:
            import traceback
            self.failed.emit(f"{type(e).__name__}: {e}\n"
                             f"{traceback.format_exc()}")


class MissingTab(QWidget):
    """Вкладка для просмотра и выгрузки пропусков занятий."""
    log_signal = Signal(str)

    def __init__(self, parent):
        super().__init__()
        self.main_window = parent
        self.auth = None
        self.academic_year_id = 14
        self.classes_list = []
        self.selected_student = None
        self.selected_student_name = ""
        self.selected_class = None
        self.missing_data = []
        self.initUI()
        self.log_signal.connect(self.append_to_console)

    def initUI(self):
        main_layout = QVBoxLayout(self)
        main_layout.setSpacing(7)
        main_layout.setContentsMargins(10, 8, 10, 8)

        # === Заголовок ===
        title = QLabel("📊  Пропуски занятий")
        title.setStyleSheet(
            "font-size: 13pt; font-weight: 700; color: #0f172a; padding: 2px 0 6px 0;"
        )
        main_layout.addWidget(title)

        subtitle = QLabel(
            "Выберите ученика и период, чтобы получить детализацию пропусков."
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #64748b; margin-bottom: 4px;")
        main_layout.addWidget(subtitle)

        # === ВЕРХНЯЯ ПАНЕЛЬ: ВЫБОР КЛАССА И УЧЕНИКА ===
        selector_group = QGroupBox("🎯  Выбор ученика и периода")
        selector_layout = QGridLayout(selector_group)
        selector_layout.setVerticalSpacing(10)
        selector_layout.setHorizontalSpacing(12)

        # --- Строка 1: Параллель / Класс / Ученик ---
        selector_layout.addWidget(QLabel("Параллель:"), 0, 0)
        self.level_combo = QComboBox()
        self.level_combo.setMinimumWidth(120)
        self.level_combo.currentIndexChanged.connect(self.on_level_changed)
        selector_layout.addWidget(self.level_combo, 0, 1)

        selector_layout.addWidget(QLabel("Класс:"), 0, 2)
        self.class_combo = QComboBox()
        self.class_combo.setMinimumWidth(150)
        self.class_combo.currentIndexChanged.connect(self.on_class_changed)
        selector_layout.addWidget(self.class_combo, 0, 3)

        selector_layout.addWidget(QLabel("Ученик:"), 0, 4)
        self.student_combo = QComboBox()
        self.student_combo.setMinimumWidth(200)
        self.student_combo.setEditable(True)
        self.student_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.student_combo.currentTextChanged.connect(self.on_student_changed)
        selector_layout.addWidget(self.student_combo, 0, 5)
        selector_layout.setColumnStretch(5, 1)

        self.building_bar = BuildingBar(
            auth_getter=lambda: self.auth)
        self.building_bar.changed.connect(self._refill_classes)
        self.building_bar.refreshed.connect(self._refill_classes)
        selector_layout.addWidget(self.building_bar, 2, 0, 1, 6)

        # --- Строка 2: Период (с / по) ---
        selector_layout.addWidget(QLabel("Период с:"), 1, 0)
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
        selector_layout.addWidget(self.start_date_edit, 1, 1)

        selector_layout.addWidget(QLabel("по:"), 1, 2)
        self.end_date_edit = QDateEdit()
        self.end_date_edit.setCalendarPopup(True)
        self.end_date_edit.setDisplayFormat("dd.MM.yyyy")
        self.end_date_edit.setMinimumHeight(26)
        self.end_date_edit.setMinimumWidth(130)
        self.end_date_edit.setDate(QDate.currentDate())
        selector_layout.addWidget(self.end_date_edit, 1, 3)

        # --- Кнопки периода ---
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
                    background: {bg};
                    color: {color};
                    border: 1px solid {color}40;
                    font-weight: 700;
                    font-size: 9pt;
                }}
                QPushButton:hover {{
                    background: {color};
                    color: #ffffff;
                }}
            """)
            btn.clicked.connect(lambda _, c=code: self._set_period(c))
            period_btn_layout.addWidget(btn)
            self._period_buttons.append(btn)

        period_btn_widget = QWidget()
        period_btn_widget.setLayout(period_btn_layout)
        selector_layout.addWidget(period_btn_widget, 1, 4, 1, 2)

        # --- Строка 3: Кнопка загрузки ---
        self.load_btn = QPushButton("📥  Загрузить пропуски")
        self.load_btn.setEnabled(False)
        self.load_btn.setMinimumHeight(30)
        self.load_btn.setStyleSheet(
            PRIMARY_BTN + "QPushButton { font-size: 9.5pt; }"
        )
        self.load_btn.clicked.connect(self.load_missing_data)
        selector_layout.addWidget(self.load_btn, 2, 0, 1, 2)

        period_hint = QLabel(
            "ℹ️  Выберите даты вручную или нажмите Т1/Т2/Т3/П1/П2/Год "
            "для быстрой установки периода."
        )
        period_hint.setStyleSheet("color: #64748b; font-size: 9pt;")
        period_hint.setWordWrap(True)
        selector_layout.addWidget(period_hint, 2, 2, 1, 4)

        main_layout.addWidget(selector_group)

        # === ОСНОВНАЯ ИНФОРМАЦИЯ ОБ УЧЕНИКЕ ===
        info_group = QGroupBox("👤  Информация об ученике")
        info_group.setStyleSheet("""
            QGroupBox {
                font-size: 9.5pt; font-weight: 700;
                color: #0f172a;
                border: 1px solid #cbd5e1;
                border-radius: 8px;
                margin-top: 9px;
                padding: 12px 10px 8px 10px;
                background: #f8fafc;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 12px; padding: 0 6px;
            }
        """)
        info_layout = QHBoxLayout(info_group)
        self.student_info_label = QLabel("Ученик не выбран")
        self.student_info_label.setStyleSheet(
            "font-size: 10.5pt; font-weight: 700; color: #0f172a;"
        )
        info_layout.addWidget(self.student_info_label)

        self.total_missing_label = QLabel("Всего пропусков: 0")
        self.total_missing_label.setStyleSheet("""
            color: #dc2626;
            background: #fef2f2;
            border: 1px solid #fecaca;
            border-radius: 6px;
            padding: 6px 12px;
            font-weight: 700;
            font-size: 9.5pt;
        """)
        info_layout.addWidget(self.total_missing_label)
        info_layout.addStretch()
        main_layout.addWidget(info_group)

        # === ТАБЛИЦА ПРЕДМЕТОВ ===
        subjects_label = QLabel("📚  Пропуски по предметам:")
        subjects_label.setStyleSheet(
            "font-size: 9.5pt; font-weight: 700; color: #c2410c; padding: 4px 0;"
        )
        main_layout.addWidget(subjects_label)

        self.subjects_table = QTableWidget()
        self.subjects_table.setAlternatingRowColors(True)
        self.subjects_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.subjects_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.subjects_table.horizontalHeader().setStretchLastSection(True)
        self.subjects_table.setMinimumHeight(180)
        main_layout.addWidget(self.subjects_table)

        # === ТАБЛИЦА ДЕТАЛИЗАЦИИ ===
        details_group = QGroupBox("📋  Детализация пропусков")
        details_layout = QVBoxLayout(details_group)

        button_bar = QHBoxLayout()
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("🔍  Фильтр по предмету...")
        self.filter_edit.textChanged.connect(self.filter_details_table)
        button_bar.addWidget(self.filter_edit)
        button_bar.addStretch()

        self.export_csv_btn = QPushButton("📎  Экспорт в CSV")
        self.export_csv_btn.setEnabled(False)
        self.export_csv_btn.setStyleSheet("""
            QPushButton {
                background: #f1f5f9; color: #334155;
                border: 1px solid #cbd5e1; font-weight: 600;
            }
            QPushButton:hover { background: #e2e8f0; }
        """)
        self.export_csv_btn.clicked.connect(self.export_to_csv)
        button_bar.addWidget(self.export_csv_btn)

        self.export_excel_btn = QPushButton("📊  Экспорт в Excel")
        self.export_excel_btn.setEnabled(False)
        self.export_excel_btn.setStyleSheet(SUCCESS_BTN)
        self.export_excel_btn.clicked.connect(self.export_to_excel)
        button_bar.addWidget(self.export_excel_btn)

        details_layout.addLayout(button_bar)

        self.details_table = QTableWidget()
        self.details_table.setAlternatingRowColors(True)
        self.details_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.details_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.details_table.horizontalHeader().setStretchLastSection(True)
        details_layout.addWidget(self.details_table)

        main_layout.addWidget(details_group)

        # === КОНСОЛЬ ===
        self.console = ConsoleWidget()
        main_layout.addWidget(self.console)

        self.setStyleSheet(TAB_STYLE)
        self.set_controls_enabled(False)

    # ------------------------------------------------------------------
    def set_controls_enabled(self, enabled):
        self.level_combo.setEnabled(enabled)
        self.class_combo.setEnabled(enabled)
        self.student_combo.setEnabled(enabled)
        self.start_date_edit.setEnabled(enabled)
        self.end_date_edit.setEnabled(enabled)
        for btn in self._period_buttons:
            btn.setEnabled(enabled)
        self.load_btn.setEnabled(enabled and self.selected_student is not None)

    # ==================================================================
    # Авторизация
    # ==================================================================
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
        levels = sorted(
            set(c["level"] for c in self.classes_list if 1 <= c["level"] <= 11)
        )
        self.level_combo.clear()
        self.level_combo.addItem("Выберите параллель", None)
        for level in levels:
            self.level_combo.addItem(f"{level} класс", level)
        self.set_controls_enabled(True)
        self.building_bar.set_names([c["name"] for c in self.classes_list])
        self.log_signal.emit(f"✅ Загружено классов: {len(self.classes_list)}")

    def on_level_changed(self, index):
        self.class_combo.clear()
        self.class_combo.addItem("Выберите класс", None)
        self.student_combo.clear()
        self.student_combo.addItem("Выберите ученика", None)
        self.selected_student = None
        self.selected_class = None
        self.load_btn.setEnabled(False)

        level_data = self.level_combo.currentData()
        if not level_data:
            return
        filtered_classes = [
            c for c in self.classes_list if c["level"] == level_data
            and self.building_bar.matches(c["name"])
        ]
        for class_info in filtered_classes:
            self.class_combo.addItem(class_info["name"], class_info)

    def _refill_classes(self):
        self.on_level_changed(self.level_combo.currentIndex())

    def on_class_changed(self, index):
        self.student_combo.clear()
        self.student_combo.addItem("Загрузка учеников...", None)
        self.selected_student = None
        self.selected_class = None
        self.load_btn.setEnabled(False)

        class_info = self.class_combo.currentData()
        if not class_info:
            self.student_combo.clear()
            self.student_combo.addItem("Выберите ученика", None)
            return

        self.selected_class = class_info
        self.log_signal.emit(
            f"👥 Загрузка учеников класса {class_info['name']}..."
        )
        from collector import MarksDataCollector
        collector = MarksDataCollector(self.auth)
        students = collector.get_students_for_class(class_info["id"])
        if students:
            students.sort(key=self._get_student_full_name)
            self.student_combo.clear()
            for student in students:
                full_name = self._get_student_full_name(student)
                self.student_combo.addItem(full_name, student)
            self.log_signal.emit(f"✅ Загружено учеников: {len(students)}")
            return
        self.student_combo.clear()
        self.student_combo.addItem("Не удалось загрузить учеников", None)
        self.log_signal.emit("⚠️ Не удалось загрузить список учеников")

    def _get_student_full_name(self, student):
        last_name = student.get("last_name", "")
        first_name = student.get("first_name", "")
        middle_name = student.get("middle_name", "")
        if not last_name and student.get("user_name"):
            parts = student.get("user_name", "").split()
            if len(parts) >= 1:
                last_name = parts[0]
            if len(parts) >= 2:
                first_name = parts[1]
            if len(parts) >= 3:
                middle_name = parts[2]
        name_parts = [p for p in [last_name, first_name, middle_name] if p]
        return " ".join(name_parts) if name_parts else student.get("short_name", "")

    def on_student_changed(self, text):
        index = self.student_combo.currentIndex()
        if index < 0:
            self.selected_student = None
            self.load_btn.setEnabled(False)
            return
        student_data = self.student_combo.currentData()
        if student_data:
            self.selected_student = student_data
            self.selected_student_name = self.student_combo.currentText()
            self.student_info_label.setText(f"👤  {self.selected_student_name}")
            self.load_btn.setEnabled(True)
        else:
            self.selected_student = None
            self.load_btn.setEnabled(False)

    # ==================================================================
    # Быстрая установка периода
    # ==================================================================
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
            start_qdate = QDate(sy, sm, sd)
            end_qdate = QDate(ey, em, ed)
            self.start_date_edit.setDate(start_qdate)
            self.end_date_edit.setDate(end_qdate)
            self.log_signal.emit(
                f"[i] Установлен период {period_type}: "
                f"{start_qdate.toString('dd.MM.yyyy')} — "
                f"{end_qdate.toString('dd.MM.yyyy')}"
            )
        except Exception as e:
            self.log_signal.emit(
                f"⚠️ Не удалось установить период {period_type}: {e}"
            )

    # ==================================================================
    # Загрузка пропусков
    # ==================================================================
    def load_missing_data(self):
        if not self.selected_student or not self.auth:
            QMessageBox.warning(self, "Ошибка", "Выберите ученика!")
            return

        start_date = self.start_date_edit.date().toString("dd.MM.yyyy")
        end_date = self.end_date_edit.date().toString("dd.MM.yyyy")

        try:
            d1 = datetime.strptime(start_date, "%d.%m.%Y")
            d2 = datetime.strptime(end_date, "%d.%m.%Y")
            if d1 > d2:
                QMessageBox.warning(
                    self, "Ошибка",
                    "Дата начала не может быть позже даты окончания."
                )
                return
        except Exception as e:
            QMessageBox.warning(self, "Ошибка", f"Неверный формат даты: {e}")
            return

        self.load_btn.setEnabled(False)
        self.export_csv_btn.setEnabled(False)
        self.export_excel_btn.setEnabled(False)

        self.log_signal.emit(
            f"📅 Загрузка пропусков за период: {start_date} - {end_date}"
        )
        self.log_signal.emit(f"👤 Ученик: {self.selected_student_name}")
        self.missing_data = []

        if not self.selected_class:
            QMessageBox.warning(self, "Ошибка", "Выберите класс!")
            self.load_btn.setEnabled(True)
            return
        student = {"id": int(self.selected_student.get("id")),
                   "name": self.selected_student_name}
        self._thread = StudentMissingThread(
            self.auth, self.selected_class, student, d1, d2)
        self._thread.log.connect(self.append_to_console)
        self._thread.progress.connect(
            lambda c, t, text: self.log_signal.emit(f"⏳ {text} ({c}%)")
            if c % 10 == 0 else None)
        self._thread.finished_ok.connect(self._on_loaded)
        self._thread.failed.connect(self._on_failed)
        self._thread.start()

    def _on_failed(self, text):
        self.log_signal.emit(f"❌ {text}")
        self.load_btn.setEnabled(True)
        QMessageBox.warning(self, "Ошибка", text.splitlines()[0])

    def _on_loaded(self, records, errors):
        for text in errors:
            self.log_signal.emit(f"⚠️ {text}")
        self.missing_data = [{
            "date": r["date"], "subject": r["subject"],
            "teacher": r["teacher"], "topic": r["topic"],
            "reason": r["reason"], "kind": r["kind"],
            "serious": r.get("serious", False),
        } for r in records]
        self.log_signal.emit(f"✅ Загружено пропусков: {len(self.missing_data)}")
        self.display_results()
        self.load_btn.setEnabled(True)

    # ------------------------------------------------------------------
    def display_results(self):
        if not self.missing_data:
            self.subjects_table.setRowCount(0)
            self.details_table.setRowCount(0)
            self.total_missing_label.setText("Всего пропусков: 0")
            QMessageBox.information(
                self, "Информация",
                "Пропусков за выбранный период не найдено"
            )
            return

        total = len(self.missing_data)
        sick = sum(1 for r in self.missing_data if r.get("kind") == "б")
        self.total_missing_label.setText(
            f"Всего пропусков: {total} (б: {sick}, н: {total - sick})")

        subjects_count = defaultdict(int)
        for item in self.missing_data:
            subjects_count[item["subject"]] += 1

        self.subjects_table.setColumnCount(2)
        self.subjects_table.setHorizontalHeaderLabels(
            ["Предмет", "Количество пропусков"]
        )
        self.subjects_table.setRowCount(len(subjects_count))

        for i, (subject, count) in enumerate(
            sorted(subjects_count.items(), key=lambda x: x[1], reverse=True)
        ):
            self.subjects_table.setItem(
                i, 0, QTableWidgetItem(subject)
            )
            count_item = QTableWidgetItem(str(count))
            count_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if count >= 5:
                count_item.setBackground(QColor(254, 202, 202))
                count_item.setForeground(QColor(153, 27, 27))
            elif count >= 2:
                count_item.setBackground(QColor(254, 240, 138))
                count_item.setForeground(QColor(133, 77, 14))
            self.subjects_table.setItem(i, 1, count_item)

        self.subjects_table.resizeColumnsToContents()
        self.subjects_table.setColumnWidth(0, 300)

        self.display_details_table(self.missing_data)
        self.export_csv_btn.setEnabled(True)
        self.export_excel_btn.setEnabled(True)

    def display_details_table(self, data):
        headers = [
            "Дата", "Предмет", "Учитель", "Тема урока", "Причина пропуска"
        ]
        self.details_table.setColumnCount(len(headers))
        self.details_table.setHorizontalHeaderLabels(headers)
        self.details_table.setRowCount(len(data))

        for i, item in enumerate(data):
            self.details_table.setItem(
                i, 0, QTableWidgetItem(item["date"])
            )
            self.details_table.setItem(
                i, 1, QTableWidgetItem(item["subject"])
            )
            self.details_table.setItem(
                i, 2, QTableWidgetItem(item["teacher"])
            )
            self.details_table.setItem(
                i, 3, QTableWidgetItem(item["topic"])
            )
            self.details_table.setItem(
                i, 4, QTableWidgetItem(item["reason"])
            )

        self.details_table.resizeColumnsToContents()
        self.details_table.setColumnWidth(0, 100)
        self.details_table.setColumnWidth(1, 200)
        self.details_table.setColumnWidth(2, 180)
        self.details_table.setColumnWidth(3, 300)

    def filter_details_table(self):
        filter_text = self.filter_edit.text().lower()
        if not filter_text:
            self.display_details_table(self.missing_data)
            self.total_missing_label.setText(
                f"Всего пропусков: {len(self.missing_data)}"
            )
            return
        filtered = [
            item for item in self.missing_data
            if filter_text in item["subject"].lower()
        ]
        self.display_details_table(filtered)
        self.total_missing_label.setText(
            f"Показано: {len(filtered)} из {len(self.missing_data)} пропусков"
        )

    # ------------------------------------------------------------------
    def export_to_csv(self):
        if not self.missing_data:
            QMessageBox.warning(self, "Ошибка", "Нет данных для экспорта!")
            return
        class_name = (
            self.selected_class["name"] if self.selected_class else "unknown"
        )
        student_name = self.selected_student_name.replace(" ", "_")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"Пропуски_{class_name}_{student_name}_{timestamp}.csv"
        file_path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить CSV", filename, "CSV files (*.csv)"
        )
        if not file_path:
            return
        try:
            with open(file_path, 'w', newline='', encoding='utf-8-sig') as f:
                writer = csv.writer(f, delimiter=';')
                writer.writerow([
                    "Класс", "ФИО ученика", "Дата", "Предмет",
                    "Учитель", "Тема урока", "Причина пропуска", "Корпус"
                ])
                _cls = self.selected_class["name"] if self.selected_class else ""
                _bld = building_map.code_for(_cls)
                for item in self.missing_data:
                    writer.writerow([
                        self.selected_class["name"] if self.selected_class else "",
                        self.selected_student_name,
                        item["date"],
                        item["subject"],
                        item["teacher"],
                        item["topic"],
                        item["reason"],
                        _bld,
                    ])
            self.log_signal.emit(f"✅ CSV экспортирован: {file_path}")
            QMessageBox.information(
                self, "Готово", f"Файл сохранён:\n{file_path}"
            )
        except Exception as e:
            self.log_signal.emit(f"❌ Ошибка экспорта: {str(e)}")
            QMessageBox.critical(
                self, "Ошибка", f"Не удалось сохранить файл:\n{str(e)}"
            )

    def export_to_excel(self):
        if not self.missing_data:
            QMessageBox.warning(self, "Ошибка", "Нет данных для экспорта!")
            return
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Alignment, Font, PatternFill
        except ImportError:
            QMessageBox.warning(
                self, "Ошибка", "Модуль openpyxl не установлен"
            )
            return

        class_name = (
            self.selected_class["name"] if self.selected_class else "unknown"
        )
        student_name = self.selected_student_name.replace(" ", "_")
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"Пропуски_{class_name}_{student_name}_{timestamp}.xlsx"
        file_path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить Excel", filename, "Excel files (*.xlsx)"
        )
        if not file_path:
            return
        try:
            wb = Workbook()
            ws = wb.active
            ws.title = "Пропуски занятий"
            headers = [
                "Класс", "ФИО ученика", "Дата", "Предмет",
                "Учитель", "Тема урока", "Причина пропуска"
            ]
            ws.append(headers)

            header_font = Font(bold=True, color="FFFFFF", size=11)
            header_fill = PatternFill(
                start_color="EA580C", end_color="EA580C", fill_type="solid"
            )
            header_alignment = Alignment(
                horizontal='center', vertical='center', wrap_text=True
            )
            for col in range(1, len(headers) + 1):
                cell = ws.cell(row=1, column=col)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = header_alignment

            for item in self.missing_data:
                ws.append([
                    self.selected_class["name"] if self.selected_class else "",
                    self.selected_student_name,
                    item["date"],
                    item["subject"],
                    item["teacher"],
                    item["topic"],
                    item["reason"],
                ])

            col_widths = {
                'A': 12, 'B': 35, 'C': 12, 'D': 25,
                'E': 25, 'F': 40, 'G': 20,
            }
            for col_letter, width in col_widths.items():
                ws.column_dimensions[col_letter].width = width
            building_map.excel_add_column(ws)
            ws.auto_filter.ref = ws.dimensions
            ws.freeze_panes = 'A2'

            # Лист 2: общая сводка, как в окне пропусков
            ws2 = wb.create_sheet("Сводка")
            ws2.append(["Класс", self.selected_class["name"]
                        if self.selected_class else ""])
            ws2.append(["Ученик", self.selected_student_name])
            ws2.append(["Всего пропусков", len(self.missing_data)])
            for r in (1, 2, 3):
                ws2.cell(row=r, column=1).font = Font(bold=True)
            ws2.append([])
            ws2.append(["Предмет", "Количество пропусков"])
            head_row = ws2.max_row
            for col in (1, 2):
                cell = ws2.cell(row=head_row, column=col)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = header_alignment
            by_subject = defaultdict(int)
            for item in self.missing_data:
                by_subject[item["subject"]] += 1
            for subject, count in sorted(by_subject.items(),
                                         key=lambda x: x[1], reverse=True):
                ws2.append([subject, count])
                cell = ws2.cell(row=ws2.max_row, column=2)
                cell.alignment = Alignment(horizontal='center')
                if count >= 5:
                    cell.fill = PatternFill(start_color="FECACA",
                                            end_color="FECACA",
                                            fill_type="solid")
                elif count >= 2:
                    cell.fill = PatternFill(start_color="FEF08A",
                                            end_color="FEF08A",
                                            fill_type="solid")
            ws2.append(["Итого", len(self.missing_data)])
            for col in (1, 2):
                ws2.cell(row=ws2.max_row, column=col).font = Font(bold=True)
            ws2.cell(row=ws2.max_row, column=2).alignment = \
                Alignment(horizontal='center')
            ws2.column_dimensions['A'].width = 40
            ws2.column_dimensions['B'].width = 24

            wb.save(file_path)
            self.log_signal.emit(f"✅ Excel экспортирован: {file_path}")
            reply = QMessageBox.question(
                self, "Готово",
                f"Файл сохранён:\n{file_path}\n\nОткрыть файл?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                os.startfile(file_path)
        except Exception as e:
            self.log_signal.emit(f"❌ Ошибка экспорта: {str(e)}")
            QMessageBox.critical(
                self, "Ошибка", f"Не удалось сохранить файл:\n{str(e)}"
            )

    def append_to_console(self, text):
        self.console.append_text(text)
        QApplication.processEvents()