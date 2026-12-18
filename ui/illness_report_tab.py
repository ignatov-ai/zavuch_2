# -*- coding: utf-8 -*-
"""
Вкладка «🤒 Отчёт по болезням».

Источники (сбор — collector_illness.py; сначала school.mos.ru, при отказе
dnevnik.mos.ru):
  • ученики — весь контингент класса;
  • ЕМИАС  — периоды болезни и освобождения;
  • уроки  — расписание (столбцы электронного журнала);
  • «н»    — пропуски из журнала.

Область: класс / параллель / корпус / вся школа.
Матрица ученики × предметы:
  • «б»   — уроки, попавшие в болезнь (SICK / SICK_WITH_INFECTION);
  • «осв» — уроки, попавшие в освобождение EXEMPT;
  • «н»   — без уважительной причины в журнале за период (для сверки).
Двойной клик по ячейке — детализация.
Экспорт в Excel: листы «Матрица», «Детализация», «Сводка по ученикам» и,
если есть замечания о неполноте данных, «Замечания».
"""
from collections import defaultdict
from datetime import date

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QComboBox, QDateEdit, QGroupBox, QTableWidget, QTableWidgetItem,
    QFileDialog, QMessageBox, QDialog, QDialogButtonBox, QProgressBar,
    QCheckBox,
)
from PySide6.QtCore import Qt, QDate, Signal, QThread
from PySide6.QtGui import QColor, QFont

from ui.console import ConsoleWidget
from ui import doc_widgets as dw
import building_map
import final_results as fr
from ui.class_picker import ClassPicker
from certificate_data import YearAuth, year_choices
from collector_illness import (
    ABSENT_TYPE, EXEMPT_TYPE, SICK_SERIOUS, SICK_TYPES, IllnessCollector,
    IllnessError, class_summary,
)


# ============================================================
# Стиль (зелёный — болезнь)
# ============================================================
TAB_STYLE = """
    QWidget { font-size: 9pt; color: #1e293b; }
    QGroupBox {
        font-size: 9.5pt; font-weight: 700;
        color: #15803d; border: 1px solid #86efac;
        border-radius: 8px; margin-top: 9px;
        padding: 12px 10px 8px 10px; background: #ffffff;
    }
    QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }
    QLineEdit, QComboBox, QDateEdit {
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
    QPushButton:disabled { background: #f1f5f9; color: #94a3b8; border-color: #e2e8f0; }
    QTableWidget { border: 1px solid #e2e8f0; border-radius: 6px; gridline-color: #e2e8f0; }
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
        background-color: #16a34a; color: #ffffff;
        font-weight: 700; border: none; border-radius: 7px;
    }
    QPushButton:hover { background-color: #15803d; }
    QPushButton:pressed { background-color: #14532d; }
    QPushButton:disabled { background-color: #cbd5e1; color: #64748b; }
"""

SUCCESS_BTN = """
    QPushButton {
        background-color: #0284c7; color: #ffffff;
        font-weight: 600; border: none; border-radius: 6px;
    }
    QPushButton:hover { background-color: #0369a1; }
    QPushButton:disabled { background-color: #cbd5e1; color: #64748b; }
"""


TYPE_TEXT = {
    "SICK": "Простое заболевание (синий градусник)",
    "SICK_WITH_INFECTION": "Серьёзное заболевание (красный градусник)",
    EXEMPT_TYPE: "EXEMPT (освобождение)",
    ABSENT_TYPE: "Пропуск без уважительной причины",
}
STATUS_COLORS = {"б": (187, 247, 208), "бс": (253, 186, 116),
                 "осв": (191, 219, 254), "н": (254, 226, 226)}


def status_of(kind):
    """Обозначение записи в матрице: «б», «бс», «осв» или «н»."""
    if kind == SICK_SERIOUS:
        return "бс"
    if kind in SICK_TYPES:
        return "б"
    return {EXEMPT_TYPE: "осв", ABSENT_TYPE: "н"}.get(kind, "—")


def cell_text(b, bi, ex, n=0):
    parts = ((b, "б"), (bi, "бс"), (ex, "осв"), (n, "н"))
    return " + ".join(f"{count}{mark}" for count, mark in parts if count)


HEAD_TOTALS = ["Всего б", "Всего бс", "Всего осв", "Н в журнале"]
# Сводка по классам: заголовки и ключи строки (collector_illness.class_summary)
CLASS_HEADERS = ["Класс", "Учеников", "Болели (чел.)", "из них простое (чел.)",
                 "из них серьёзное (чел.)", "С освобождением (чел.)",
                 "Уроков б", "Уроков бс", "Уроков осв", "Н в журнале"]
CLASS_KEYS = ["students", "sick_people", "simple_people", "serious_people",
              "exempt_people", "b", "bi", "ex", "n"]


def illness_people(rows, cells, subjects, kind):
    """
    Строки листа «Простое/Серьёзное заболевание»: только ученики, у которых
    есть уроки такого вида. [класс, ученик, уроков, дни болезни].
    """
    lines = []
    for cls, sid, sname in rows:
        days, count = set(), 0
        for subj in subjects:
            cell = cells.get((cls, sid, subj))
            for record in (cell or {}).get("records") or []:
                if record.get("type") != kind:
                    continue
                count += 1
                days.add(record.get("date", ""))
        if not count:
            continue
        ordered = sorted(days, key=lambda d: d.split(".")[::-1])
        lines.append([cls, sname, count, ", ".join(ordered)])
    return lines


def class_row_values(row):
    return [row["class"]] + [row[k] for k in CLASS_KEYS]


# ============================================================
# Поток загрузки
# ============================================================
class IllnessLoadThread(QThread):
    # Первым аргументом поток передаёт себя: так вкладка отличает свежий
    # ответ от устаревшего. Результат — object: в нём словарь с ключами-
    # кортежами, который Signal(dict) передать не может.
    progress = Signal(object, int, int, str)
    loaded = Signal(object, object)
    log = Signal(str)

    def __init__(self, auth, classes, start_date, end_date, include_ndo=False):
        super().__init__()
        self.auth = auth
        self.classes = classes
        self.start_date = start_date       # date
        self.end_date = end_date           # date
        self.include_ndo = include_ndo
        self.error = ""
        self._is_running = True

    def stop(self):
        self._is_running = False

    def run(self):
        result = None
        try:
            collector = IllnessCollector(self.auth, log=self.log.emit)
            result = collector.build_report(
                self.classes,
                self.start_date,
                self.end_date,
                include_ndo=self.include_ndo,
                progress_cb=lambda d, t, s: self.progress.emit(self, d, t, s),
                stop_flag=lambda: not self._is_running,
            )
        except IllnessError as e:
            self.error = str(e)
        except Exception as e:
            import traceback
            self.error = f"{type(e).__name__}: {e}"
            self.log.emit(traceback.format_exc())
        self.loaded.emit(self, result)


# ============================================================
# Диалог детализации
# ============================================================
class IllnessDetailDialog(QDialog):
    def __init__(self, title, records, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(1080, 520)

        layout = QVBoxLayout(self)

        info = QLabel(
            f"<b>Записей:</b> {len(records)}"
        )
        info.setStyleSheet("padding: 8px; background: #f0fdf4; border-radius: 6px;")
        layout.addWidget(info)

        table = QTableWidget()
        table.setColumnCount(7)
        table.setHorizontalHeaderLabels(
            ["Дата", "Урок", "Предмет", "Учитель", "Тема урока", "Тип",
             "Статус"]
        )
        table.setRowCount(len(records))
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for i, r in enumerate(records):
            kind = r.get("type", "")
            for j, key in enumerate(("date", "lesson", "subject", "teacher",
                                     "topic")):
                table.setItem(i, j, QTableWidgetItem(r.get(key, "")))
            table.setItem(i, 5, QTableWidgetItem(TYPE_TEXT.get(kind, kind)))
            status = status_of(kind)
            it = QTableWidgetItem(status)
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if status in STATUS_COLORS:
                it.setBackground(QColor(*STATUS_COLORS[status]))
            table.setItem(i, 6, it)
        table.resizeColumnsToContents()
        table.setColumnWidth(4, 340)
        layout.addWidget(table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


# ============================================================
# Вкладка
# ============================================================
class IllnessReportTab(QWidget):
    log_signal = Signal(str)

    def __init__(self, parent):
        super().__init__()
        self.main_window = parent
        self.auth = None
        self.academic_year_id = None
        self.classes_list = []
        self._classes_request = 0
        self._is_loading = False
        self._load_thread = None
        self._threads = []       # ссылки, пока потоки не закончили работу

        # Результат последней загрузки
        self._result = {}
        self._rows = []          # [(class_name, sid, student_name)]
        self._cells = {}
        self._subjects = []

        self.initUI()
        self.log_signal.connect(self.append_to_console)

    # ==================================================================
    # UI
    # ==================================================================
    def initUI(self):
        main = QVBoxLayout(self)
        main.setSpacing(7)
        main.setContentsMargins(10, 8, 10, 8)

        title = QLabel("🤒  Отчёт по болезням")
        title.setStyleSheet(
            "font-size: 13pt; font-weight: 700; color: #0f172a; padding: 2px 0 6px 0;"
        )
        main.addWidget(title)

        subtitle = QLabel(
            "Периоды болезни берутся из ЕМИАС, уроки — из расписания "
            "электронного журнала, ученики — из контингента класса. "
            "Матрица «ученики × предметы»: «б» — уроки, попавшие в простое заболевание "
            "(синий градусник), «бс» — в серьёзное (красный градусник), "
            "«осв» — освобождение EXEMPT по предмету, «н» — без уваж. причины "
            "в журнале. Математика в 7–11 классах не учитывается. "
            "Двойной клик по ячейке — детализация."
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #64748b; margin-bottom: 4px;")
        main.addWidget(subtitle)

        # --- Верхняя панель ---
        sel_content = QWidget()
        sel = QGridLayout(sel_content)
        sel.setContentsMargins(0, 0, 0, 0)
        sel.setVerticalSpacing(8)
        sel.setHorizontalSpacing(10)

        # учебный год и период
        sel.addWidget(QLabel("Учебный год:"), 1, 0)
        self.year_combo = QComboBox()
        sel.addWidget(self.year_combo, 1, 1)

        sel.addWidget(QLabel("Период с:"), 0, 0)
        self.start_edit = QDateEdit()
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDisplayFormat("dd.MM.yyyy")
        sel.addWidget(self.start_edit, 0, 1)

        sel.addWidget(QLabel("по:"), 0, 2)
        self.end_edit = QDateEdit()
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDisplayFormat("dd.MM.yyyy")
        sel.addWidget(self.end_edit, 0, 3)
        self._fill_years(None)
        self.year_combo.currentIndexChanged.connect(self._on_year_chosen)

        # кнопки периода
        period_box = QHBoxLayout()
        period_box.setSpacing(6)
        for code, tooltip, color, bg in [
            ("Т1", "Сен-Ноя", "#1d4ed8", "#eff6ff"),
            ("Т2", "Дек-Фев", "#7c3aed", "#f5f3ff"),
            ("Т3", "Мар-Май", "#059669", "#ecfdf5"),
            ("П1", "Сен-Дек", "#0369a1", "#f0f9ff"),
            ("П2", "Янв-Май", "#c2410c", "#fff7ed"),
            ("Год", "Весь год", "#475569", "#f8fafc"),
            ("Сегодня", "Только сегодняшний день", "#be123c", "#fff1f2"),
        ]:
            btn = QPushButton(code)
            btn.setToolTip(tooltip)
            btn.setMaximumWidth(80 if code == "Сегодня" else 60)
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {bg}; color: {color};
                    border: 1px solid {color}40; font-weight: 700; font-size: 9pt;
                }}
                QPushButton:hover {{ background: {color}; color: #ffffff; }}
            """)
            btn.clicked.connect(lambda _, c=code: self._set_period(c))
            period_box.addWidget(btn)
        period_wrap = QWidget()
        period_wrap.setLayout(period_box)
        sel.addWidget(period_wrap, 0, 4, 1, 3)

        # --- классы: можно отметить сразу несколько, из разных параллелей ---
        self.picker = ClassPicker(min_h=150, max_h=320)
        self.picker.changed.connect(self._update_controls)

        # --- кнопки ---
        btn_row = QHBoxLayout()
        self.load_btn = QPushButton("📥  Загрузить отчёт")
        self.load_btn.setEnabled(False)
        self.load_btn.setMinimumHeight(30)
        self.load_btn.setStyleSheet(PRIMARY_BTN)
        self.load_btn.clicked.connect(self.load_report)
        btn_row.addWidget(self.load_btn)

        self.stop_btn = QPushButton("⏹ Остановить")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setMinimumHeight(30)
        self.stop_btn.clicked.connect(self.stop_loading)
        btn_row.addWidget(self.stop_btn)
        btn_row.addStretch(1)

        self.export_btn = QPushButton("📊  Экспорт в Excel")
        self.export_btn.setEnabled(False)
        self.export_btn.setMinimumHeight(30)
        self.export_btn.setStyleSheet(SUCCESS_BTN)
        self.export_btn.clicked.connect(self.export_to_excel)
        btn_row.addWidget(self.export_btn)

        # блоки сворачиваются флажком в заголовке
        self.period_group = dw.collapsible("📅  Период", sel_content, **dw.GREEN)
        main.addWidget(self.period_group)
        self.classes_group = dw.collapsible("🏫  Классы", self.picker, **dw.GREEN)
        main.addWidget(self.classes_group)
        main.addLayout(btn_row)

        # прогресс
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        main.addWidget(self.progress)

        # замечания о неполноте данных
        self.notes_label = QLabel()
        self.notes_label.setWordWrap(True)
        self.notes_label.setStyleSheet(
            "background: #fef9c3; color: #854d0e; border: 1px solid #fde047;"
            " border-radius: 6px; padding: 6px 10px;")
        self.notes_label.setVisible(False)
        main.addWidget(self.notes_label)

        # матрица
        matrix_group = QGroupBox("📋  Матрица «ученики × предметы»")
        m_layout = QVBoxLayout(matrix_group)
        self.table = QTableWidget()
        self.table.setAlternatingRowColors(True)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        self.table.doubleClicked.connect(self._on_cell_double_clicked)
        m_layout.addWidget(self.table)
        main.addWidget(matrix_group, 1)

        # сводка по классам
        summary_group = QGroupBox("🏫  Сводка по классам")
        s_layout = QVBoxLayout(summary_group)
        self.summary_table = QTableWidget()
        self.summary_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers)
        self.summary_table.setMaximumHeight(190)
        s_layout.addWidget(self.summary_table)
        main.addWidget(summary_group)

        # консоль
        self.console = ConsoleWidget()
        self.console_group = dw.collapsible("📜  Журнал работы", self.console, **dw.GREY)
        main.addWidget(self.console_group)

        self.setStyleSheet(TAB_STYLE)
        self._update_controls()

    # ==================================================================
    # Авторизация / год
    # ==================================================================
    def on_auth_updated(self, auth):
        self.auth = auth
        if auth:
            self.log_signal.emit("✅ Авторизация получена.")
            self._fill_years(getattr(auth, "aid", None))
        self._reload_year()

    def on_academic_year_updated(self, aid):
        """Смена года в настройках программы."""
        self._fill_years(aid)
        self._reload_year()

    def _on_year_chosen(self, *_):
        self.academic_year_id = self.year_combo.currentData()
        self._apply_default_period()
        self._reload_year()

    def _fill_years(self, current):
        self.year_combo.blockSignals(True)
        self.year_combo.clear()
        for title, aid in year_choices(current):
            self.year_combo.addItem(title, aid)
        try:
            index = self.year_combo.findData(int(current))
        except (TypeError, ValueError):
            today = date.today()
            start = today.year if today.month >= 9 else today.year - 1
            index = self.year_combo.findData(13 + start - 2025)
        self.year_combo.setCurrentIndex(max(index, 0))
        self.year_combo.blockSignals(False)
        self.academic_year_id = self.year_combo.currentData()
        self._apply_default_period()

    def _reload_year(self):
        """Прежние отчёт и список классов относятся к другому году."""
        self.stop_loading()
        self._load_thread = None
        self._is_loading = False
        self.progress.setVisible(False)
        self._show_result(None)
        self._update_controls()
        if self.auth:
            self.load_classes()

    def reload_settings(self):
        pass

    # ==================================================================
    # Классы и область
    # ==================================================================
    def load_classes(self):
        """Список классов выбранного года загружается в фоне."""
        self._classes_request += 1
        request = self._classes_request
        auth, aid = self.auth, self.academic_year_id
        self.classes_list = []
        self.picker.set_classes([])
        self.log_signal.emit("📚 Загрузка списка классов...")

        def work():
            from collector import MarksDataCollector
            # «класс → корпус» запоминается только по году из настроек
            current = str(aid) == str(getattr(auth, "aid", None))
            classes = MarksDataCollector(YearAuth(auth, aid)).get_classes(
                remember_buildings=current) or []
            return sorted(classes, key=lambda c: (c["level"], c["name"]))

        def done(classes):
            if request != self._classes_request:
                return
            self.classes_list = classes
            if not classes:
                self.log_signal.emit("⚠️ Не удалось загрузить классы")
                return
            self.picker.set_classes(classes)
            self._update_controls()
            self.log_signal.emit(f"✅ Загружено классов: {len(classes)}")

        def failed(error):
            if request == self._classes_request:
                self.log_signal.emit(f"❌ Ошибка загрузки классов: {error}")

        dw.Task(self, work, done, failed).start()

    def _refill(self, *_):
        self._update_controls()

    def _update_controls(self, *_):
        ok = self.auth is not None and bool(self.picker.checked_classes())
        self.load_btn.setEnabled(ok and not self._is_loading)
        self.stop_btn.setEnabled(self._is_loading)

    def _target_classes(self):
        return self.picker.checked_classes()

    # ==================================================================
    # Период
    # ==================================================================
    def _set_dates(self, first, last):
        self.start_edit.setDate(QDate(first.year, first.month, first.day))
        self.end_edit.setDate(QDate(last.year, last.month, last.day))

    def _apply_default_period(self):
        """С 1 сентября по сегодня; для прошедшего года — по 31 мая."""
        y1 = fr.year_start(self.academic_year_id)
        first, today = date(y1, 9, 1), date.today()
        current = first <= today <= date(y1 + 1, 8, 31)
        self._set_dates(first, today if current else date(y1 + 1, 5, 31))

    def _set_period(self, code):
        y1 = fr.year_start(self.academic_year_id)
        periods = dict(fr.period_dates(y1))
        periods["Год"] = (date(y1, 9, 1), date(y1 + 1, 5, 31))
        periods["Сегодня"] = (date.today(), date.today())
        if code in periods:
            self._set_dates(*periods[code])

    def _get_period(self):
        s = self.start_edit.date()
        e = self.end_edit.date()
        return (date(s.year(), s.month(), s.day()),
                date(e.year(), e.month(), e.day()))

    # ==================================================================
    # Загрузка
    # ==================================================================
    def load_report(self):
        if not self.auth:
            QMessageBox.warning(self, "Ошибка", "Нет авторизации.")
            return
        classes = self._target_classes()
        if not classes:
            QMessageBox.warning(self, "Ошибка",
                                "Не выбраны классы.")
            return
        start_dt, end_dt = self._get_period()
        if start_dt > end_dt:
            QMessageBox.warning(self, "Ошибка",
                                "Дата начала позже даты окончания.")
            return
        if len(classes) > 40:
            if QMessageBox.question(
                self, "Много классов",
                f"Выбрано классов: {len(classes)}. Загрузка может занять "
                f"несколько минут. Продолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            ) != QMessageBox.StandardButton.Yes:
                return

        self._is_loading = True
        self._update_controls()
        self.progress.setVisible(True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("%p%")
        self.console.clear()
        self._show_result(None)
        self.log_signal.emit(
            f"📥 Загрузка отчёта по болезням: {start_dt:%d.%m.%Y}–{end_dt:%d.%m.%Y}, "
            f"классов: {len(classes)}"
        )

        # копия авторизации с выбранным годом: общий объект не меняется
        thread = IllnessLoadThread(
            YearAuth(self.auth, self.academic_year_id), classes,
            start_dt, end_dt, include_ndo=self.picker.include_ndo(),
        )
        thread.progress.connect(self._on_progress)
        thread.log.connect(self.append_to_console)
        thread.loaded.connect(self._on_loaded)
        self._load_thread = thread
        self._threads = [t for t in self._threads if not t.isFinished()]
        self._threads.append(thread)
        thread.start()

    def stop_loading(self):
        if self._load_thread and self._is_loading:
            self._load_thread.stop()
            self.log_signal.emit("⏹ Остановка...")

    def _on_progress(self, thread, done, total, text):
        if thread is not self._load_thread:
            return
        if total:
            self.progress.setValue(int(done / total * 100))
        self.progress.setFormat(f"%p% — {text}")

    def _on_loaded(self, thread, result):
        if thread is not self._load_thread:
            return                          # ответ прерванной загрузки
        self._is_loading = False
        self.progress.setVisible(False)
        self._update_controls()

        if thread.error:
            self.log_signal.emit(f"❌ {thread.error}")
            QMessageBox.critical(self, "Отчёт не сформирован", thread.error)
            return
        if not result or result.get("stopped"):
            self.log_signal.emit("⏹ Загрузка остановлена, отчёт не сформирован.")
            return

        for note in result.get("errors") or []:
            self.log_signal.emit(f"⚠️ {note}")
        self._show_result(result)
        if not self._rows:
            self.log_signal.emit("⚠️ Нет данных для отображения.")
            return
        self.log_signal.emit(
            f"✅ Готово: учеников {len(self._rows)}, "
            f"предметов {len(self._subjects)}, "
            f"ячеек с данными {len(self._cells)}"
        )

    def _show_result(self, result):
        """Показывает результат (None — очищает отчёт)."""
        result = result or {}
        self._result = result
        self._subjects = list(result.get("subjects") or [])
        self._cells = dict(result.get("cells") or {})
        # все ученики классов, даже без пропусков; порядок — как собраны
        self._rows = [
            (cls, int(st["id"]), st.get("name") or "")
            for cls, info in (result.get("classes") or {}).items()
            for st in info.get("students") or []
        ]
        notes = result.get("errors") or []
        shown = [n if len(n) <= 200 else n[:197] + "…" for n in notes[:4]]
        if len(notes) > 4:
            shown.append(f"…и ещё {len(notes) - 4} — см. журнал работы")
        self.notes_label.setText(
            "⚠️ Проверьте, данные могут быть неполными:\n• "
            + "\n• ".join(shown) if notes else "")
        self.notes_label.setToolTip("\n".join(notes))
        self.notes_label.setVisible(bool(notes))
        self._render()
        self.export_btn.setEnabled(bool(self._rows))

    # ==================================================================
    # Отрисовка матрицы
    # ==================================================================
    def _class_rows(self):
        rows = self._result.get("class_summary")
        if rows is None:
            rows = class_summary(self._result)
        return rows

    def _render_summary(self):
        rows = self._class_rows()
        table = self.summary_table
        table.setColumnCount(len(CLASS_HEADERS))
        table.setHorizontalHeaderLabels(CLASS_HEADERS)
        table.setRowCount(len(rows) + (1 if len(rows) > 1 else 0))
        bold = QFont("", -1, QFont.Weight.Bold)
        values = [class_row_values(r) for r in rows]
        if len(rows) > 1:
            values.append(["Итого"] + [sum(r[k] for r in rows)
                                       for k in CLASS_KEYS])
        for i, line in enumerate(values):
            for j, value in enumerate(line):
                it = QTableWidgetItem(str(value))
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if i == len(values) - 1 and len(rows) > 1:
                    it.setFont(bold)
                table.setItem(i, j, it)
        table.resizeColumnsToContents()

    def _render(self):
        self._render_summary()
        subjects = self._subjects
        rows = self._rows
        bold = QFont("", -1, QFont.Weight.Bold)

        headers = ["Класс", "Ученик"] + subjects + HEAD_TOTALS
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        self.table.setRowCount(len(rows) + 1 if rows else 0)

        columns = defaultdict(lambda: [0, 0, 0, 0])   # б, бс, осв, н по предмету
        grand = {"b": 0, "bi": 0, "ex": 0, "n": 0}

        for i, (cls, sid, sname) in enumerate(rows):
            self.table.setItem(i, 0, QTableWidgetItem(cls))
            self.table.setItem(i, 1, QTableWidgetItem(sname))
            tot = {"b": 0, "bi": 0, "ex": 0, "n": 0}
            for j, subj in enumerate(subjects):
                cell = self._cells.get((cls, sid, subj))
                if not cell:
                    it = QTableWidgetItem("")
                    self.table.setItem(i, 2 + j, it)
                    continue
                b = int(cell.get("b") or 0)
                bi = int(cell.get("bi") or 0)
                ex = int(cell.get("ex") or 0)
                nj = int(cell.get("n_journal") or 0)
                tot["b"] += b
                tot["bi"] += bi
                tot["ex"] += ex
                tot["n"] += nj
                for k, value in enumerate((b, bi, ex, nj)):
                    columns[j][k] += value

                it = QTableWidgetItem(cell_text(b, bi, ex, nj))
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if bi:
                    it.setBackground(QColor(*STATUS_COLORS["бс"]))
                elif b:
                    it.setBackground(QColor(187, 247, 208))
                elif ex:
                    it.setBackground(QColor(191, 219, 254))
                elif nj:
                    it.setBackground(QColor(254, 226, 226))
                self.table.setItem(i, 2 + j, it)

            for k, key in enumerate(("b", "bi", "ex", "n")):
                it = QTableWidgetItem(str(tot[key]))
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                it.setFont(bold)
                if key == "b":
                    it.setBackground(QColor(220, 252, 231))
                elif key == "bi":
                    it.setBackground(QColor(254, 215, 170))
                elif key == "ex":
                    it.setBackground(QColor(219, 234, 254))
                elif key == "n":
                    it.setBackground(QColor(254, 226, 226))
                self.table.setItem(i, 2 + len(subjects) + k, it)
                grand[key] += tot[key]

        if not rows:
            return

        # итоговая строка
        tr = len(rows)
        it = QTableWidgetItem("Итого")
        it.setFont(bold); it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self.table.setItem(tr, 0, it)
        self.table.setItem(tr, 1, QTableWidgetItem(""))
        for j in range(len(subjects)):
            it = QTableWidgetItem(cell_text(*columns[j]))
            it.setFont(bold)
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(tr, 2 + j, it)
        for k, key in enumerate(("b", "bi", "ex", "n")):
            it = QTableWidgetItem(str(grand[key]))
            it.setFont(bold)
            it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(tr, 2 + len(subjects) + k, it)

        self.table.setColumnWidth(0, 70)
        self.table.setColumnWidth(1, 220)
        for j in range(len(subjects)):
            self.table.setColumnWidth(2 + j, 110)
        for k in range(len(HEAD_TOTALS)):
            self.table.setColumnWidth(2 + len(subjects) + k, 100)

    # ==================================================================
    # Двойной клик
    # ==================================================================
    def _on_cell_double_clicked(self, index):
        row = index.row()
        col = index.column()
        if row >= len(self._rows):
            return
        if col < 2 or col >= 2 + len(self._subjects):
            return
        cls, sid, sname = self._rows[row]
        subj = self._subjects[col - 2]
        cell = self._cells.get((cls, sid, subj))
        if not cell or not cell.get("records"):
            QMessageBox.information(
                self, "Пусто",
                f"У {sname} нет записей по предмету «{subj}»."
            )
            return
        dlg = IllnessDetailDialog(f"{sname} — {subj}", cell["records"], self)
        dlg.exec()

    # ==================================================================
    # Экспорт
    # ==================================================================
    def export_to_excel(self):
        if not self._rows:
            QMessageBox.warning(self, "Ошибка", "Нет данных.")
            return
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Alignment, Font, PatternFill
            from openpyxl.utils import get_column_letter
        except ImportError:
            QMessageBox.warning(self, "Ошибка", "openpyxl не установлен.")
            return

        period = (self._result.get("period") or ("", ""))
        default = f"Отчет_по_болезням_{period[0].replace('.', '')}-{period[1].replace('.', '')}.xlsx"
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить отчёт", default, "Excel files (*.xlsx)")
        if not path:
            return
        try:
            self._save_excel(path)
            self.log_signal.emit(f"✅ Excel: {path}")
            dw.ask_open_file(self, path)
        except Exception as e:
            self.log_signal.emit(f"❌ {e}")
            QMessageBox.critical(self, "Ошибка", str(e))

    def _save_excel(self, path):
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter

        wb = Workbook()

        header_font = Font(bold=True, color="FFFFFF", size=11)
        header_fill = PatternFill(start_color="16A34A", end_color="16A34A",
                                  fill_type="solid")
        header_align = Alignment(horizontal="center", vertical="center",
                                 wrap_text=True)
        b_fill = PatternFill(start_color="DCFCE7", end_color="DCFCE7",
                             fill_type="solid")
        ex_fill = PatternFill(start_color="DBEAFE", end_color="DBEAFE",
                              fill_type="solid")
        n_fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2",
                             fill_type="solid")
        bi_fill = PatternFill(start_color="FDBA74", end_color="FDBA74",
                              fill_type="solid")

        # --- Матрица ---
        ws = wb.active
        ws.title = "Матрица"
        headers = ["Класс", "Ученик"] + self._subjects + HEAD_TOTALS
        ws.append(headers)
        for c in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=c)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align

        for cls, sid, sname in self._rows:
            row = [cls, sname]
            tb = tbi = tex = tn = 0
            for subj in self._subjects:
                cell = self._cells.get((cls, sid, subj))
                if not cell:
                    row.append("")
                    continue
                b = int(cell.get("b") or 0)
                bi = int(cell.get("bi") or 0)
                ex = int(cell.get("ex") or 0)
                nj = int(cell.get("n_journal") or 0)
                tb += b; tbi += bi; tex += ex; tn += nj
                row.append(cell_text(b, bi, ex, nj))
            row += [tb, tbi, tex, tn]
            ws.append(row)
            r = ws.max_row
            for j, subj in enumerate(self._subjects):
                cell = self._cells.get((cls, sid, subj))
                if not cell:
                    continue
                x = ws.cell(row=r, column=3 + j)
                b = int(cell.get("b") or 0)
                bi = int(cell.get("bi") or 0)
                ex = int(cell.get("ex") or 0)
                nj = int(cell.get("n_journal") or 0)
                if bi:
                    x.fill = bi_fill
                elif b:
                    x.fill = b_fill
                elif ex:
                    x.fill = ex_fill
                elif nj:
                    x.fill = n_fill

        ws.column_dimensions["A"].width = 10
        ws.column_dimensions["B"].width = 30
        for c in range(3, len(headers) + 1):
            ws.column_dimensions[get_column_letter(c)].width = 14
        ws.freeze_panes = "C2"

        # --- Детализация ---
        ws2 = wb.create_sheet("Детализация")
        h2 = ["Класс", "Ученик", "Предмет", "Дата", "Урок", "Учитель",
              "Тема урока", "Тип", "Статус"]
        ws2.append(h2)
        for c in range(1, len(h2) + 1):
            cell = ws2.cell(row=1, column=c)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
        for cls, sid, sname in self._rows:
            for subj in self._subjects:
                cell = self._cells.get((cls, sid, subj))
                if not cell:
                    continue
                for r in cell.get("records") or []:
                    kind = r.get("type", "")
                    ws2.append([
                        cls, sname, subj, r.get("date", ""),
                        r.get("lesson", ""), r.get("teacher", ""),
                        r.get("topic", ""), TYPE_TEXT.get(kind, kind),
                        status_of(kind),
                    ])
        for letter, w in {
            "A": 10, "B": 30, "C": 30, "D": 12, "E": 16,
            "F": 28, "G": 45, "H": 34, "I": 10,
        }.items():
            ws2.column_dimensions[letter].width = w
        ws2.freeze_panes = "A2"
        if ws2.max_row > 1:
            ws2.auto_filter.ref = ws2.dimensions

        # --- Сводка по ученикам ---
        ws3 = wb.create_sheet("Сводка по ученикам")
        h3 = ["Класс", "Ученик"] + HEAD_TOTALS
        ws3.append(h3)
        for c in range(1, len(h3) + 1):
            cell = ws3.cell(row=1, column=c)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
        for cls, sid, sname in self._rows:
            tb = tbi = tex = tn = 0
            for subj in self._subjects:
                cell = self._cells.get((cls, sid, subj))
                if not cell:
                    continue
                tb += int(cell.get("b") or 0)
                tbi += int(cell.get("bi") or 0)
                tex += int(cell.get("ex") or 0)
                tn += int(cell.get("n_journal") or 0)
            ws3.append([cls, sname, tb, tbi, tex, tn])
        for letter, w in {"A": 10, "B": 30, "C": 12, "D": 12, "E": 12,
                          "F": 12}.items():
            ws3.column_dimensions[letter].width = w
        ws3.freeze_panes = "A2"

        # --- Списки болевших: простое (синий) и серьёзное (красный) ---
        for title, kind, color in (
                ("Простое заболевание", "SICK", "DBEAFE"),
                ("Серьёзное заболевание", SICK_SERIOUS, "FEE2E2")):
            wsk = wb.create_sheet(title)
            hk = ["Класс", "Ученик", "Уроков", "Дни болезни"]
            wsk.append(hk)
            for c in range(1, len(hk) + 1):
                cell = wsk.cell(row=1, column=c)
                cell.font = header_font
                cell.fill = PatternFill(start_color=color, end_color=color,
                                        fill_type="solid")
                cell.font = Font(bold=True, color="1E293B", size=11)
                cell.alignment = header_align
            for line in illness_people(self._rows, self._cells,
                                       self._subjects, kind):
                wsk.append(line)
            for letter, w in {"A": 10, "B": 30, "C": 10, "D": 60}.items():
                wsk.column_dimensions[letter].width = w
            for row in wsk.iter_rows(min_row=2):
                for x in row:
                    x.alignment = Alignment(wrap_text=True, vertical="top")
            wsk.freeze_panes = "A2"
            if wsk.max_row > 1:
                wsk.auto_filter.ref = wsk.dimensions

        # --- Сводка по классам ---
        ws5 = wb.create_sheet("Сводка по классам")
        ws5.append(CLASS_HEADERS)
        for c in range(1, len(CLASS_HEADERS) + 1):
            cell = ws5.cell(row=1, column=c)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
        summary = self._class_rows()
        for row in summary:
            ws5.append(class_row_values(row))
        if len(summary) > 1:
            total = [sum(r[k] for r in summary) for k in CLASS_KEYS]
            ws5.append(["Итого"] + total)
            for c in range(1, len(CLASS_HEADERS) + 1):
                ws5.cell(row=ws5.max_row, column=c).font = Font(bold=True)
        ws5.column_dimensions["A"].width = 10
        for c in range(2, len(CLASS_HEADERS) + 1):
            ws5.column_dimensions[get_column_letter(c)].width = 15
        ws5.row_dimensions[1].height = 48
        ws5.freeze_panes = "B2"

        # колонка «Корпус» на всех листах
        for _ws in wb.worksheets:
            try:
                building_map.excel_add_column(_ws)
            except Exception:
                pass

        # --- Замечания ---
        notes = self._result.get("errors") or []
        if notes:
            ws4 = wb.create_sheet("Замечания")
            ws4.append(["Замечания о данных отчёта"])
            ws4.cell(row=1, column=1).font = header_font
            ws4.cell(row=1, column=1).fill = header_fill
            for note in notes:
                ws4.append([note])
                ws4.cell(row=ws4.max_row, column=1).alignment = Alignment(
                    wrap_text=True, vertical="top")
            ws4.column_dimensions["A"].width = 120

        # текст с портала, начинающийся с «=», не должен стать формулой
        for sheet in wb.worksheets:
            for line in sheet.iter_rows():
                for x in line:
                    if x.data_type == "f":
                        x.data_type = "s"

        wb.save(path)

    # ==================================================================
    def append_to_console(self, text):
        try:
            self.console.append_text(text)
        except Exception:
            pass
