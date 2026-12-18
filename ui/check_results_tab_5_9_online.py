# -*- coding: utf-8 -*-
"""
Вкладка «🎯 Итоги онлайн» (2–11 классы).

Классы выбираются так же, как в проверке журналов: по отдельности, всей
параллелью или корпусом. По каждому ученику и предмету показываются средние
баллы за периоды и отметки, выставленные в ЭЖД; отметка, не соответствующая
среднему баллу по положению (границы — на вкладке «Настройки»), выделяется
красным. Невыставленная отметка — прочерк на светло-красном фоне.
Расчёты — в final_results.py и grade_rules.py, запросы — в school_api.py.
Отмеченные галочками строки можно проверить повторно.
"""
import os
from datetime import datetime

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMessageBox, QProgressBar, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)
from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import building_map
import final_results
from grade_rules import current_rules
from school_api import SchoolApi
from ui.check_journals_online_tab import (
    CollapsibleSection, OnlineClassesLoadThread,
)
from ui.class_picker import ClassPicker, buildings_summary

# цвета статусов: (фон, текст)
STATUS_COLORS = {
    "mismatch": ("FECACA", "991B1B"),
    "match": ("D1FAE5", "065F46"),
    "debt": ("FED7AA", "7C2D12"),
    "npa": ("FED7AA", "7C2D12"),
    "not_set": ("FEF08A", "854D0E"),
    "missing_gpa": ("FEF08A", "854D0E"),
    "no_year": ("FEF08A", "854D0E"),
    "missing_data": ("E2E8F0", "1E293B"),
}
RED_MARK = "FF9E9E"      # отметка не соответствует положению
RED_AVG = "FEE2E2"       # средний балл рядом с ней
MISSING = "FFD6D6"       # отметка не выставлена

TAB_STYLE = """
    QWidget { font-size: 9pt; color: #1e293b; }
    QLineEdit, QComboBox {
        min-height: 24px; padding: 2px 8px;
        border: 1px solid #cbd5e1; border-radius: 5px; background: #ffffff;
    }
    QLineEdit:focus { border: 1px solid #059669; }
    QPushButton {
        min-height: 24px; padding: 4px 12px;
        border: 1px solid #cbd5e1; border-radius: 5px;
        background: #f8fafc; color: #1e293b; font-weight: 500;
    }
    QPushButton:hover { background: #e2e8f0; }
    QPushButton:disabled {
        background: #f1f5f9; color: #94a3b8; border-color: #e2e8f0;
    }
    QTableWidget {
        border: 1px solid #e2e8f0; border-radius: 6px;
        gridline-color: #e2e8f0; alternate-background-color: #f8fafc;
    }
    QTableWidget::item { padding: 3px 6px; }
    QHeaderView::section {
        background: #f1f5f9; color: #1e293b; padding: 5px; border: none;
        border-right: 1px solid #e2e8f0; border-bottom: 1px solid #e2e8f0;
        font-weight: 600;
    }
    QProgressBar {
        min-height: 18px; border: 1px solid #cbd5e1; border-radius: 6px;
        background: #f8fafc; text-align: center; font-weight: 600;
    }
    QProgressBar::chunk { background-color: #059669; border-radius: 5px; }
"""


def _button_style(bg, hover, text="#ffffff"):
    return f"""
        QPushButton {{
            background-color: {bg}; color: {text};
            font-weight: 700; border: none; border-radius: 7px;
        }}
        QPushButton:hover {{ background-color: {hover}; }}
        QPushButton:disabled {{ background-color: #cbd5e1; color: #64748b; }}
    """


class SortItem(QTableWidgetItem):
    """Ячейка, которая сортируется по ключу: числа — как числа."""

    def __init__(self, text, key):
        super().__init__(text)
        self.sort_key = key

    def __lt__(self, other):
        return self.sort_key < getattr(other, "sort_key", self.sort_key)


def _number_key(value):
    return -1.0 if value is None else float(value)


def _class_key(name):
    """«2-А» раньше «10-А»."""
    digits = "".join(ch for ch in str(name).split("-")[0] if ch.isdigit())
    return (int(digits or 0), str(name))


# ============================================================
# Таблица: колонки и значения (общие для экрана и Excel)
# ============================================================
def table_columns(rows):
    """[(заголовок, вид, период)] — только те периоды, что есть в строках."""
    present = {key for row in rows for key in row["periods"]}
    columns = [("Класс", "class", None), ("Ученик", "student", None),
               ("Предмет", "subject", None), ("Учитель", "teacher", None)]
    for key in final_results.ALL_PERIODS:
        if key in present:
            columns.append((f"ср. {key}", "avg", key))
            columns.append((key, "mark", key))
    columns += [("ГПА", "gpa", None), ("ср. балл", "calculated", None),
                ("ГОД должно", "expected_year", None),
                ("ГОД выст.", "year", None), ("Статус", "status", None),
                ("Замечания", "comment", None)]
    return columns


def cell_info(row, kind, key):
    """Содержимое ячейки: (текст, ключ сортировки, цвет фона, подсказка)."""
    if kind in ("avg", "mark"):
        period = row["periods"].get(key)
        if period is None:                       # у этого класса другие периоды
            return "", _number_key(None), None, ""
        bad = period["mismatch"]
        if kind == "avg":
            value = period["avg"]
            text = "-" if value is None else f"{value:.2f}"
            tip = f"Отметок за период: {period['count']}"
            return text, _number_key(value), RED_AVG if bad else None, tip
        tip = ""
        if bad:
            should = period["expected"] or "ниже «3»"
            tip = (f"Средний балл {period['avg']:.2f}: по положению "
                   f"{should}, выставлено {period['mark']}")
        if period["missing"]:
            return "—", _number_key(None), MISSING, "Отметка не выставлена"
        number = final_results.mark_number(period["mark"])
        return (period["mark"] or "-", _number_key(number),
                RED_MARK if bad else None, tip)

    if kind == "class":
        return row["class"], _class_key(row["class"]), None, ""
    if kind == "calculated":
        value = row["calculated"]
        text = "-" if value is None else f"{value:.2f}"
        return text, _number_key(value), None, ""
    if kind == "expected_year":
        value = row["expected_year"]
        return str(value or "-"), _number_key(value), None, ""
    if kind in ("gpa", "year"):
        if row[f"{kind}_missing"]:
            return "—", _number_key(None), MISSING, "Отметка не выставлена"
        text = row[kind] or "-"
        bad = kind == "year" and row["year_mismatch"]
        return (text, _number_key(final_results.mark_number(row[kind])),
                RED_MARK if bad else None, row["comment"] if bad else "")
    if kind == "status":
        return (row["status"], row["status"],
                STATUS_COLORS[row["status_type"]][0], row["comment"])
    text = str(row.get(kind) or "")
    return text, text.lower(), None, text


def save_report(path, rows):
    """Excel-отчёт с теми же колонками и подсветкой, что и на экране."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Итоги онлайн"
    columns = table_columns(rows)
    ws.append([title for title, _, _ in columns])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF", size=10)
        cell.fill = PatternFill("solid", start_color="059669")
        cell.alignment = Alignment(horizontal="center", vertical="center",
                                   wrap_text=True)

    fills = {}
    for row_idx, row in enumerate(rows, start=2):
        for col_idx, (_, kind, key) in enumerate(columns, start=1):
            text, _, color, _ = cell_info(row, kind, key)
            value = text
            if kind in ("avg", "calculated") and text not in ("", "-"):
                value = float(text)
            elif kind in ("mark", "gpa", "year", "expected_year"):
                number = final_results.mark_number(text)
                value = text if number is None else number
            cell = ws.cell(row=row_idx, column=col_idx, value=value)
            if kind in ("avg", "calculated"):
                cell.number_format = "0.00"
            if kind not in ("student", "subject", "teacher", "comment"):
                cell.alignment = Alignment(horizontal="center")
            if color:
                if color not in fills:
                    fills[color] = PatternFill("solid", start_color=color)
                cell.fill = fills[color]

    widths = {"class": 8, "student": 32, "subject": 28, "teacher": 30,
              "status": 20, "comment": 60, "expected_year": 12, "year": 11}
    for col_idx, (_, kind, _) in enumerate(columns, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = (
            widths.get(kind, 9))
    ws.freeze_panes = "C2"
    building_map.excel_add_column(ws)
    ws.auto_filter.ref = (
        f"A1:{get_column_letter(ws.max_column)}{ws.max_row}")
    wb.save(path)


# ============================================================
# Поток: проверка выбранных классов
# ============================================================
class OnlineResultsThread(QThread):
    progress = Signal(int, int, str)
    rows_ready = Signal(list)
    done = Signal(list)          # список проблем
    log = Signal(str)
    old_portal = Signal(str)     # что пришлось взять со старого портала

    def __init__(self, auth, classes, academic_year_id):
        super().__init__()
        self.auth = auth
        self.classes = classes
        self.academic_year_id = academic_year_id
        self.unknown_by_class = {}   # класс -> неопознанные ID периодов
        self._is_running = True

    def stop(self):
        self._is_running = False

    def run(self):
        problems, old = [], set()
        try:
            from collector import MarksDataCollector
            self.auth.aid = str(self.academic_year_id)
            self.auth.curr_aid = str(self.academic_year_id)
            collector = MarksDataCollector(self.auth)
            api = SchoolApi(self.auth)
            y1 = final_results.year_start(self.academic_year_id)

            total = len(self.classes)
            for number, class_info in enumerate(self.classes, start=1):
                if not self._is_running:
                    self.log.emit("[Итоги] ⏹ Проверка остановлена.")
                    break
                name = class_info.get("name", "")
                self.progress.emit(number, total, name)
                try:
                    data = final_results.load_class(
                        self.auth, collector, class_info, y1, api)
                except Exception as e:
                    problems.append(f"{name}: {type(e).__name__}: {e}")
                    continue
                problems.extend(data["problems"])
                old |= data["old"]
                for note in data["notes"]:
                    self.log.emit(f"[Итоги] {name}: {note}")
                unknown = sorted(data["unknown"], key=str)
                self.unknown_by_class[name] = set(unknown)
                if unknown:
                    problems.append(
                        f"{name}: не удалось определить периоды аттестации "
                        f"{unknown} — их отметки не показаны")
                self.log.emit(f"[Итоги] {name}: строк {len(data['rows'])}")
                self.rows_ready.emit(data["rows"])
            if old:
                reasons = "; ".join(
                    f"{kind}: {why}" for kind, why in sorted(api.errors.items())
                    if kind in old)
                text = (f"со старого портала взяты {', '.join(sorted(old))}"
                        + (f" ({reasons})" if reasons else ""))
                self.log.emit(f"[Итоги] ⚠ {text}")
                self.old_portal.emit(text)
        except Exception as e:
            problems.append(f"{type(e).__name__}: {e}")
        finally:
            self.done.emit(problems)


# ============================================================
# Вкладка
# ============================================================
class CheckResultsTab5_9Online(QWidget):
    """Проверка итоговых отметок 2–11 классов по данным ЭЖД."""

    def __init__(self, parent):
        super().__init__()
        self.main_window = parent
        self.auth = None
        self.academic_year_id = 14
        self.all_results = []
        self.shown_results = []
        self._titles = []                # заголовки колонок таблицы
        self._load_failed = False
        self._old_portal = ""            # что взято со старого портала
        self.classes_thread = None
        self.check_thread = None
        self._is_loading = False
        self._discard = False
        self._rechecking = False
        self._classes = {}               # классы показанной проверки
        self._unknown = {}               # их неопознанные периоды
        self._fresh_rows = []            # ответ повторной проверки
        self._recheck_keys = set()
        self._filter_timer = QTimer(self)
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(250)
        self._filter_timer.timeout.connect(self.apply_filter)
        self.initUI()

    # ================================================================
    # UI
    # ================================================================
    def initUI(self):
        outer = QVBoxLayout(self)
        outer.setSpacing(6)
        outer.setContentsMargins(10, 8, 10, 8)

        title = QLabel("🎯  Проверка итогов Online (2-11)")
        title.setStyleSheet(
            "font-size: 13pt; font-weight: 700; color: #0f172a;"
            "padding: 2px 0 4px 0;")
        outer.addWidget(title)

        subtitle = QLabel(
            "Сравнение отметок, выставленных в ЭЖД, со средними баллами. "
            "Выберите классы, параллели или корпуса. Блоки сворачиваются "
            "щелчком по заголовку.")
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #64748b; margin-bottom: 4px;")
        outer.addWidget(subtitle)

        # === Секция 1: классы ===
        self.section_classes = CollapsibleSection(
            "🎓  Параллели и классы (2-11)", expanded=True,
            accent_color="#7c3aed", accent_border="#c4b5fd",
            accent_bg="#f5f3ff", accent_hover="#ede9fe")
        layout = self.section_classes.content_layout()
        row = QHBoxLayout()
        self.load_classes_btn = QPushButton("📋  Загрузить классы")
        self.load_classes_btn.setEnabled(False)
        self.load_classes_btn.clicked.connect(self.load_classes)
        row.addWidget(self.load_classes_btn)
        row.addStretch()
        layout.addLayout(row)
        self.class_picker = ClassPicker(min_h=220, max_h=420)
        self.class_picker.changed.connect(self._update_buttons)
        layout.addWidget(self.class_picker)
        outer.addWidget(self.section_classes)

        # === Секция 2: управление ===
        self.section_control = CollapsibleSection(
            "⚙️  Управление", expanded=True,
            accent_color="#059669", accent_border="#6ee7b7",
            accent_bg="#ecfdf5", accent_hover="#d1fae5")
        layout = self.section_control.content_layout()
        row = QHBoxLayout()
        row.setSpacing(6)
        self.check_btn = QPushButton("🔍  Проверить выбранные классы")
        self.check_btn.setMinimumHeight(32)
        self.check_btn.setEnabled(False)
        self.check_btn.setStyleSheet(_button_style("#059669", "#047857"))
        self.check_btn.clicked.connect(self.check_results)
        row.addWidget(self.check_btn)
        self.stop_btn = QPushButton("⏹  Остановить")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop_check)
        row.addWidget(self.stop_btn)
        row.addStretch()
        self.export_btn = QPushButton("📊  Экспорт в Excel")
        self.export_btn.setEnabled(False)
        self.export_btn.setStyleSheet(_button_style("#0284c7", "#0369a1"))
        self.export_btn.clicked.connect(self.export_to_excel)
        row.addWidget(self.export_btn)
        layout.addLayout(row)
        self.rules_label = QLabel("")
        self.rules_label.setWordWrap(True)
        self.rules_label.setStyleSheet("color: #475569;")
        layout.addWidget(self.rules_label)
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)
        outer.addWidget(self.section_control)

        # === Секция 3: фильтры ===
        self.section_filters = CollapsibleSection(
            "🔎  Фильтры", expanded=True,
            accent_color="#0369a1", accent_border="#7dd3fc",
            accent_bg="#f0f9ff", accent_hover="#e0f2fe")
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        self.text_filters = {}
        for col, (key, caption, hint) in enumerate((
                ("class", "Класс:", "напр. 5-А"),
                ("subject", "Предмет:", "напр. Алгебра"),
                ("student", "Ученик:", "ФИО"),
                ("teacher", "Учитель:", "ФИО"))):
            grid.addWidget(QLabel(caption), 0, col * 2)
            edit = QLineEdit()
            edit.setPlaceholderText(hint)
            edit.textChanged.connect(self._filters_changed)
            grid.addWidget(edit, 0, col * 2 + 1)
            self.text_filters[key] = edit
        grid.addWidget(QLabel("Статус:"), 1, 0)
        self.filter_status = QComboBox()
        self.filter_status.addItem("Все статусы", None)
        for code, text in final_results.STATUSES.items():
            self.filter_status.addItem(text, code)
        self.filter_status.currentIndexChanged.connect(self._filters_changed)
        grid.addWidget(self.filter_status, 1, 1)
        self.mismatch_only_cb = QCheckBox("Только несоответствия")
        self.mismatch_only_cb.setStyleSheet(
            "font-weight: 700; color: #b91c1c;")
        self.mismatch_only_cb.stateChanged.connect(self._filters_changed)
        grid.addWidget(self.mismatch_only_cb, 1, 2, 1, 2)
        clear = QPushButton("Очистить фильтры")
        clear.clicked.connect(self.clear_filters)
        grid.addWidget(clear, 1, 7)
        wrap = QWidget()
        wrap.setLayout(grid)
        self.section_filters.content_layout().addWidget(wrap)
        outer.addWidget(self.section_filters)

        # === Выбор строк для повторной проверки ===
        row = QHBoxLayout()
        row.setSpacing(8)
        self.select_all_btn = QPushButton("✓  Выбрать всё")
        self.select_all_btn.clicked.connect(self.select_all)
        self.deselect_all_btn = QPushButton("✗  Снять всё")
        self.deselect_all_btn.clicked.connect(self.deselect_all)
        self.select_visible_btn = QPushButton("✓  Выбрать видимые")
        self.select_visible_btn.setToolTip(
            "Отметить строки, которые остались после фильтров")
        self.select_visible_btn.clicked.connect(self.select_visible)
        for button in (self.select_all_btn, self.deselect_all_btn,
                       self.select_visible_btn):
            button.setEnabled(False)
            row.addWidget(button)
        row.addStretch()
        self.selected_count_label = QLabel("Выбрано: 0")
        self.selected_count_label.setStyleSheet(
            "color: #1d4ed8; background: #eff6ff; border: 1px solid #bfdbfe;"
            " border-radius: 6px; padding: 5px 10px; font-weight: 700;")
        row.addWidget(self.selected_count_label)
        self.recheck_btn = QPushButton("🔄  Перепроверить выбранные")
        self.recheck_btn.setMinimumHeight(30)
        self.recheck_btn.setEnabled(False)
        self.recheck_btn.setToolTip("Заново загрузить отмеченные строки")
        self.recheck_btn.setStyleSheet(_button_style("#7c3aed", "#6d28d9"))
        self.recheck_btn.clicked.connect(self.recheck_selected)
        row.addWidget(self.recheck_btn)
        outer.addLayout(row)

        # === Таблица ===
        self.results_table = QTableWidget()
        self.results_table.setAlternatingRowColors(True)
        self.results_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows)
        self.results_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers)
        self.results_table.horizontalHeader().setStretchLastSection(True)
        self.results_table.verticalHeader().setDefaultSectionSize(28)
        self.results_table.setMinimumHeight(320)
        self.results_table.itemChanged.connect(self._on_item_changed)
        outer.addWidget(self.results_table, 1)

        self.status_label = QLabel("Готов к работе")
        self.status_label.setStyleSheet(
            "color: #065f46; background: #ecfdf5; border-radius: 6px;"
            "padding: 4px 8px; font-weight: 600;")
        outer.addWidget(self.status_label)

        self.setStyleSheet(TAB_STYLE)
        self._show_rules()

    def append_to_status(self, text):
        self.status_label.setText(str(text)[:200])

    def _show_rules(self):
        rules = current_rules()
        threshold = f"{rules.period[0]:.2f}".replace(".", ",")
        self.rules_label.setText(
            f"📏 За период: {rules.describe(rules.period)}.\n"
            f"Годовая: {rules.describe(rules.year)}. "
            "Изменить границы можно в «Настройках».\n"
            f"Физкультура в 5–7 классах: «{final_results.PASS}» при среднем "
            f"от {threshold}, ниже — «{final_results.FAIL}».\n"
            "Красный — отметка не соответствует баллу; «—» на светло-красном — "
            f"не выставлена (за {final_results.DUE_DAYS} дней до конца "
            "периода и позже).")

    # ================================================================
    # Авторизация, год, настройки
    # ================================================================
    def on_auth_updated(self, auth):
        self.auth = auth
        self.load_classes_btn.setEnabled(bool(auth) and not self._is_loading)
        self._update_buttons()

    def on_academic_year_updated(self, aid):
        self.academic_year_id = aid
        if self.auth:
            self.auth.aid = str(aid)
            self.auth.curr_aid = str(aid)
        if self._is_loading:
            self._discard = True         # данные прошлого года не показываем
            self.stop_check()
        self.all_results = []
        self.class_picker.set_classes([])
        self.apply_filter()
        self._update_buttons()

    def reload_settings(self):
        """Изменились настройки: пересчитываем уже загруженные строки."""
        self._show_rules()
        if self.all_results and not self._is_loading:
            self._evaluate_all()
            self.apply_filter()

    # ================================================================
    # Классы
    # ================================================================
    def load_classes(self):
        if not self.auth:
            QMessageBox.warning(self, "Ошибка", "Нет авторизации.")
            return
        self.auth.aid = str(self.academic_year_id)
        self.load_classes_btn.setEnabled(False)
        self.load_classes_btn.setText("⏳  Загрузка...")
        self._load_failed = False
        self.classes_thread = OnlineClassesLoadThread(self.auth)
        self.classes_thread.log.connect(self.append_to_status)
        self.classes_thread.finished.connect(self.on_classes_loaded)
        self.classes_thread.error.connect(self.on_load_error)
        self.classes_thread.start()

    def on_classes_loaded(self, classes):
        self.load_classes_btn.setEnabled(True)
        self.load_classes_btn.setText("📋  Загрузить классы")
        classes = [c for c in classes if 2 <= c.get("level", 0) <= 11]
        if not classes:
            if not self._load_failed:    # об ошибке уже сообщили
                QMessageBox.warning(self, "Ошибка", "Список классов пуст.")
            return
        self.class_picker.set_classes(classes)
        self._update_buttons()
        self.append_to_status(f"✅ Загружено классов 2-11: {len(classes)}")
        print("🏫 " + buildings_summary(classes))

    def on_load_error(self, text):
        self._load_failed = True
        QMessageBox.critical(self, "Ошибка загрузки", text)

    def _update_buttons(self, *_):
        selected = len(self.class_picker.checked_classes())
        self.check_btn.setEnabled(
            bool(selected and self.auth and not self._is_loading))
        self.section_classes.set_status_suffix(
            f"выбрано классов: {selected}" if selected else "")

    # ================================================================
    # Проверка
    # ================================================================
    def check_results(self):
        if self._is_loading:
            return
        classes = self.class_picker.checked_classes()
        if not classes:
            QMessageBox.warning(self, "Ошибка",
                                "Выберите хотя бы один класс.")
            return
        self._is_loading = True
        self._rechecking = False
        self._discard = False
        self._old_portal = ""
        self._classes = {c.get("name", ""): c for c in classes}
        self._unknown = {}
        self.all_results = []
        self.apply_filter()
        self.check_btn.setEnabled(False)
        self.load_classes_btn.setEnabled(False)
        self.export_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, len(classes))
        self.progress_bar.setValue(0)

        self.check_thread = OnlineResultsThread(
            self.auth, classes, self.academic_year_id)
        self.check_thread.progress.connect(self._on_progress)
        self.check_thread.rows_ready.connect(self._on_rows_ready)
        self.check_thread.log.connect(self.append_to_status)
        self.check_thread.old_portal.connect(self._on_old_portal)
        self.check_thread.done.connect(self._on_check_done)
        self.check_thread.start()

    def stop_check(self):
        if self.check_thread:
            self.check_thread.stop()
            self.stop_btn.setEnabled(False)
            self.append_to_status("Останавливаю после текущего класса...")

    def _on_progress(self, current, total, name):
        self.progress_bar.setValue(current - 1)
        self.progress_bar.setFormat(f"Проверка {current}/{total}: {name}")

    def _on_old_portal(self, text):
        self._old_portal = text

    def _on_rows_ready(self, rows):
        if not self._discard:
            self.all_results.extend(rows)

    def _on_check_done(self, problems):
        self._is_loading = False
        self.progress_bar.setVisible(False)
        self.stop_btn.setEnabled(False)
        self.load_classes_btn.setEnabled(bool(self.auth))
        self._update_buttons()
        if self._discard:
            self._discard = False
            self.all_results = []
            self.apply_filter()
            return
        self._unknown = dict(self.check_thread.unknown_by_class)
        self._evaluate_all()
        self.apply_filter()
        if self._old_portal:
            QMessageBox.information(
                self, "Новый портал отдал не всё",
                "school.mos.ru не ответил на часть запросов, поэтому "
                f"{self._old_portal}.")
        if problems:
            shown = "\n".join(problems[:15])
            if len(problems) > 15:
                shown += f"\n… и ещё {len(problems) - 15}"
            QMessageBox.warning(
                self, "Проверено не всё",
                "Часть данных загрузить не удалось:\n\n" + shown)
        elif not self.all_results:
            QMessageBox.information(
                self, "Нет данных",
                "У выбранных классов не найдено ни отметок, ни итогов.")

    # ================================================================
    # Повторная проверка отмеченных строк
    # ================================================================
    @staticmethod
    def _row_key(row):
        return (row["class"], row["subject"], row["student_id"])

    @staticmethod
    def _row_data(row):
        """То, что пришло с портала, — чтобы заметить изменения."""
        return (row["teacher"], row["gpa"], row["year"],
                row.get("transfer"),
                {key: (p["avg"], p["count"], p["mark"])
                 for key, p in row["periods"].items()})

    def recheck_selected(self):
        if self._is_loading or not self.auth:
            return
        selected = [r for r in self.all_results if r.get("selected")]
        if not selected:
            QMessageBox.warning(self, "Ошибка", "Не выбрано ни одной строки.")
            return
        names = {r["class"] for r in selected}
        classes = [info for name, info in self._classes.items()
                   if name in names]
        self._recheck_keys = {self._row_key(r) for r in selected}
        self._fresh_rows = []
        self._is_loading = self._rechecking = True
        self._discard = False
        self._old_portal = ""
        self.check_btn.setEnabled(False)
        self.load_classes_btn.setEnabled(False)
        self.export_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, len(classes))
        self.progress_bar.setValue(0)
        self._update_selection_state()
        self.append_to_status(
            f"🔄 Перепроверка строк: {len(selected)}, "
            f"классов: {len(classes)}")

        self.check_thread = OnlineResultsThread(
            self.auth, classes, self.academic_year_id)
        self.check_thread.progress.connect(self._on_progress)
        self.check_thread.rows_ready.connect(self._on_recheck_rows)
        self.check_thread.log.connect(self.append_to_status)
        self.check_thread.old_portal.connect(self._on_old_portal)
        self.check_thread.done.connect(self._on_recheck_done)
        self.check_thread.start()

    def _on_recheck_rows(self, rows):
        self._fresh_rows.extend(rows)

    def _on_recheck_done(self, problems):
        self._is_loading = self._rechecking = False
        self.progress_bar.setVisible(False)
        self.stop_btn.setEnabled(False)
        self.load_classes_btn.setEnabled(bool(self.auth))
        self._update_buttons()
        fresh_rows, self._fresh_rows = self._fresh_rows, []
        if self._discard:                   # сменили учебный год
            self._discard = False
            self.all_results = []
            self.apply_filter()
            return

        # если период перестал определяться, его отметки пропали бы из строк
        blocked = {
            name for name, unknown
            in self.check_thread.unknown_by_class.items()
            if unknown - self._unknown.get(name, set())}
        fresh = {self._row_key(r): r for r in fresh_rows
                 if r["class"] not in blocked}
        updated = changed = 0
        kept = []                           # строки, оставшиеся прежними
        for row in self.all_results:
            key = self._row_key(row)
            if key not in self._recheck_keys:
                continue
            new = fresh.get(key)
            if new is None:
                kept.append(
                    f"{row['class']}, {row['subject']}, {row['student']}")
                continue
            if new["teacher"] == "Не указан":   # имя не загрузилось
                new["teacher"] = row["teacher"]
            if self._row_data(row) != self._row_data(new):
                changed += 1
            selected = row.get("selected")
            row.clear()                     # тот же объект — в нём и галочка
            row.update(new, selected=selected)
            updated += 1

        self._evaluate_all()      # правила могли поменяться во время загрузки
        scroll = self.results_table.verticalScrollBar()
        position = scroll.value()
        self.apply_filter()
        scroll.setValue(position)
        summary = (f"🔄 Перепроверено строк: {updated} из "
                   f"{len(self._recheck_keys)}, изменились: {changed}")
        self.append_to_status(summary)

        old = ("school.mos.ru не ответил на часть запросов, поэтому "
               f"{self._old_portal}." if self._old_portal else "")
        if kept:
            lines = problems[:10]
            if blocked:
                lines.append(
                    "Строки этих классов не обновлены из-за периодов: "
                    + ", ".join(sorted(blocked)))
            lines.append(f"Остались прежними ({len(kept)}):")
            lines += kept[:10]
            if len(kept) > 10:
                lines.append(f"… и ещё {len(kept) - 10}")
            if old:
                lines.append(old)
            QMessageBox.warning(self, "Перепроверка с замечаниями",
                                "\n".join(lines))
        elif old:
            QMessageBox.information(self, "Новый портал отдал не всё", old)

    # ================================================================
    # Выбор строк
    # ================================================================
    def select_all(self):
        self._set_selected(self.all_results, True)

    def deselect_all(self):
        self._set_selected(self.all_results, False)

    def select_visible(self):
        if self._filter_timer.isActive():   # фильтр ещё не применился
            self._filter_timer.stop()
            self.apply_filter()
        self._set_selected(self.shown_results, True)

    def _set_selected(self, rows, value):
        for row in rows:
            row["selected"] = value
        table = self.results_table
        # список ячеек заранее: при сортировке по галочкам строки переезжают
        items = [table.item(i, 0) for i in range(table.rowCount())]
        table.blockSignals(True)
        for item in items:
            row = self.shown_results[item.data(Qt.ItemDataRole.UserRole)]
            item.setCheckState(self._check_state(row))
        table.blockSignals(False)
        self._update_selection_state()

    @staticmethod
    def _check_state(row):
        return (Qt.CheckState.Checked if row.get("selected")
                else Qt.CheckState.Unchecked)

    def _on_item_changed(self, item):
        if item.column() != 0:
            return
        number = item.data(Qt.ItemDataRole.UserRole)
        if number is None or not 0 <= number < len(self.shown_results):
            return
        self.shown_results[number]["selected"] = (
            item.checkState() == Qt.CheckState.Checked)
        self._update_selection_state()

    def _update_selection_state(self):
        selected = [r for r in self.all_results if r.get("selected")]
        shown = {id(r) for r in self.shown_results}
        hidden = sum(1 for r in selected if id(r) not in shown)
        text = f"Выбрано: {len(selected)}"
        if hidden:
            text += f" (скрыто фильтрами: {hidden})"
        self.selected_count_label.setText(text)
        ready = bool(self.all_results) and not self._is_loading
        for button in (self.select_all_btn, self.deselect_all_btn,
                       self.select_visible_btn):
            button.setEnabled(ready)
        self.recheck_btn.setEnabled(
            ready and bool(selected) and self.auth is not None)

    def _evaluate_all(self):
        rules = current_rules()
        for row in self.all_results:
            final_results.evaluate(row, rules)

    # ================================================================
    # Фильтры и таблица
    # ================================================================
    def _filters_changed(self, *_):
        self._filter_timer.start()

    def clear_filters(self):
        for edit in self.text_filters.values():
            edit.clear()
        self.filter_status.setCurrentIndex(0)
        self.mismatch_only_cb.setChecked(False)
        self._filter_timer.stop()
        self.apply_filter()

    def _filtered(self):
        wanted = {key: edit.text().strip().lower()
                  for key, edit in self.text_filters.items()}
        status = self.filter_status.currentData()
        mismatch_only = self.mismatch_only_cb.isChecked()
        result = []
        for row in self.all_results:
            if any(text and text not in str(row[key]).lower()
                   for key, text in wanted.items() if key != "class"):
                continue
            # «5а», «5-А» и «5 а» — один и тот же класс
            if wanted["class"] and (building_map.norm(wanted["class"])
                                    not in building_map.norm(row["class"])):
                continue
            if status and row["status_type"] != status:
                continue
            if mismatch_only and row["status_type"] != "mismatch":
                continue
            result.append(row)
        return result

    def apply_filter(self):
        if self._is_loading and not self._rechecking and self.all_results:
            return                       # строки ещё не оценены
        self.shown_results = self._filtered()
        self._fill_table(self.shown_results)
        self.export_btn.setEnabled(
            bool(self.shown_results) and not self._is_loading)
        self._update_selection_state()
        if self.all_results:
            bad = sum(r["status_type"] == "mismatch"
                      for r in self.shown_results)
            self.append_to_status(
                f"Показано: {len(self.shown_results)} из "
                f"{len(self.all_results)} строк, несоответствий: {bad}")

    def _fill_table(self, rows):
        table = self.results_table
        # запоминаем, по какой колонке отсортировал пользователь
        header = table.horizontalHeader()
        sorted_title, order = None, Qt.SortOrder.AscendingOrder
        section = header.sortIndicatorSection()
        if 0 <= section < len(self._titles):
            sorted_title = self._titles[section]
            order = header.sortIndicatorOrder()
        table.blockSignals(True)
        table.setUpdatesEnabled(False)
        table.setSortingEnabled(False)
        try:
            table.setRowCount(0)
            if not rows:
                table.setColumnCount(0)
                return
            columns = table_columns(rows)
            self._titles = ["✓"] + [c[0] for c in columns]
            table.setColumnCount(len(self._titles))
            table.setHorizontalHeaderLabels(self._titles)
            header.setSortIndicator(
                self._titles.index(sorted_title)
                if sorted_title in self._titles else -1, order)
            table.setRowCount(len(rows))
            for i, row in enumerate(rows):
                check = SortItem("", 0)
                check.setFlags(Qt.ItemFlag.ItemIsUserCheckable
                               | Qt.ItemFlag.ItemIsEnabled
                               | Qt.ItemFlag.ItemIsSelectable)
                # номер строки в shown_results переезжает вместе с ячейкой
                check.setData(Qt.ItemDataRole.UserRole, i)
                check.setCheckState(self._check_state(row))
                table.setItem(i, 0, check)
                for col, (_, kind, key) in enumerate(columns, start=1):
                    text, sort_key, color, tip = cell_info(row, kind, key)
                    item = SortItem(text, sort_key)
                    if color:
                        item.setBackground(QColor(f"#{color}"))
                    if kind == "status":
                        item.setForeground(QColor(
                            f"#{STATUS_COLORS[row['status_type']][1]}"))
                    if tip:
                        item.setToolTip(tip)
                    table.setItem(i, col, item)
            table.resizeColumnsToContents()
            table.setColumnWidth(0, 36)
            for col, (_, kind, _) in enumerate(columns, start=1):
                width = {"student": 230, "subject": 190,
                         "teacher": 210}.get(kind)
                if width:
                    table.setColumnWidth(col, width)
        finally:
            table.setSortingEnabled(True)
            table.setUpdatesEnabled(True)
            table.blockSignals(False)

    def _rows_in_table_order(self):
        """Показанные строки в том порядке, в котором они отсортированы."""
        ordered = []
        for r in range(self.results_table.rowCount()):
            item = self.results_table.item(r, 0)
            if item is not None:
                ordered.append(
                    self.shown_results[item.data(Qt.ItemDataRole.UserRole)])
        return ordered

    # ================================================================
    # Экспорт
    # ================================================================
    def export_to_excel(self):
        rows = self._rows_in_table_order()
        if not rows:
            QMessageBox.warning(self, "Ошибка", "Нет данных для экспорта!")
            return
        filename = ("Проверка_итогов_online_"
                    f"{datetime.now():%Y%m%d_%H%M%S}.xlsx")
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить отчёт", filename, "Excel files (*.xlsx)")
        if not path:
            return
        try:
            save_report(path, rows)
        except Exception as e:
            QMessageBox.critical(
                self, "Ошибка", f"Не удалось сохранить отчёт:\n{e}")
            return
        self.append_to_status(f"Отчёт сохранён: {path}")
        reply = QMessageBox.question(
            self, "Готово", f"Отчёт сохранён:\n{path}\n\nОткрыть файл?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            try:
                os.startfile(path)
            except Exception as e:
                self.append_to_status(f"Не удалось открыть файл: {e}")
