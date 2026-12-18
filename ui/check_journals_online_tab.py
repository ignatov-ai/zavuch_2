# -*- coding: utf-8 -*-
"""
Вкладка «🔍 Проверка журналов Online».
Онлайн-проверка накопляемости, средних баллов, КР и пропусков.

Логика:
  • Отметки — school.mos.ru (core/teacher/v1/marks), отдельно по каждому
    предмету; при отказе — старый портал. Удалённые не учитываются.
  • Ученики — school.mos.ru (при отказе — старый портал).
  • Переведённый из другого класса или подгруппы: учитываются и отметки из
    прежних групп по предмету (на портале их показывает значок «глаз») — в
    числе отметок, среднем балле и КР. Пропуски из другого класса не входят.
  • Пропуски — school.mos.ru (core/teacher/v1/attendances) с group_ids
    журнала; при отказе — старый /core/api/attendances, постранично по 50.
    Запись: student_profile_id,
    schedule_lesson_id, date, absence_reason_id, nonattendance_reason_id.
    «б» — пропуск с причиной «болезнь» (nonattendance_reason_id из
    SICK_NONATTENDANCE_IDS_DEFAULT, по умолчанию 6; уточняется по справочнику
    портала), остальные — «н». Считаются уникальные пары (ученик, урок);
    отчёт missing/by_student больше не используется.
  • Уроки/нед — teachers[0].max_hours, fallback — учебный план.
  • КР — по КТП (/jersey/api/lesson_plans): is_test_planned=true
    и «Контрольная работа» в названии.
  • «Математика» для 7-11 не показывается.
  • Колонка «Кол-во отметок для аттестации»: 1→3, 2→5, ≥3→7.
  • Произвольный период: старт = 1 сентября текущего УГ.
  • Подгруппы одного предмета склеиваются: одна строка на
    (класс, предмет, ученик); учителя — через « / ».
"""
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from collections import defaultdict
from datetime import datetime
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QLineEdit,
    QPushButton, QMessageBox, QGroupBox, QTableWidget, QTableWidgetItem,
    QProgressBar, QComboBox, QFileDialog, QCheckBox, QRadioButton,
    QButtonGroup, QDateEdit, QScrollArea, QApplication,
    QSpinBox, QDoubleSpinBox, QToolButton, QSizePolicy,
)
from PySide6.QtCore import QThread, Signal, Qt, QDate
from PySide6.QtGui import QColor
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from paths import SETTINGS_FILE
from ui.class_picker import ClassPicker, buildings_summary
import building_map
from grade_rules import average2, current_rules
import final_results
from school_api import SchoolApi


# ============================================================
# Утилиты
# ============================================================
def load_project_settings() -> dict:
    try:
        if SETTINGS_FILE.exists():
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def load_curriculum_from_file(path: str) -> dict:
    data = {}
    if not path or not os.path.exists(path):
        return data
    try:
        wb = load_workbook(path, data_only=True)
        for sheet in wb.worksheets:
            max_row = sheet.max_row
            max_col = sheet.max_column
            classes_in_sheet = []
            for col in range(2, max_col + 1):
                cell_value = sheet.cell(row=1, column=col).value
                if cell_value:
                    class_name = str(cell_value)
                    if len(class_name) > 1 and class_name[1].isalpha():
                        class_name = f"{class_name[0]}-{class_name[1:]}"
                    class_name = class_name.upper()
                    classes_in_sheet.append(class_name)
            for row in range(2, max_row + 1):
                subject = sheet.cell(row=row, column=1).value
                if not subject:
                    continue
                subject = str(subject).strip()
                for col_idx, class_name in enumerate(classes_in_sheet, start=2):
                    hours = sheet.cell(row=row, column=col_idx).value
                    if hours and isinstance(hours, (int, float)):
                        if class_name not in data:
                            data[class_name] = {}
                        data[class_name][subject] = int(hours)
        wb.close()
    except Exception as e:
        print(f"[УП] Ошибка загрузки: {e}")
    return data


def get_min_marks_required(lessons_per_week: int) -> int:
    if lessons_per_week <= 0:
        return 0
    if lessons_per_week == 1:
        return 3
    if lessons_per_week == 2:
        return 5
    return 7


def parse_date_str(date_str):
    if not date_str:
        return None
    try:
        d, m, y = date_str.split(".")
        return datetime(int(y), int(m), int(d))
    except Exception:
        return None


def _normalize_lesson_name(name: str) -> str:
    if not name:
        return ""
    return " ".join(str(name).replace("\n", " ").split()).strip()


def _normalize_subject(s: str) -> str:
    if not s:
        return ""
    return " ".join(str(s).replace("\n", " ").lower().split()).strip()


def _subjects_match(a: str, b: str) -> bool:
    a = _normalize_subject(a)
    b = _normalize_subject(b)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def is_control_work_by_mark(mark: dict) -> bool:
    if not isinstance(mark, dict):
        return False
    if mark.get("is_exam"):
        return True
    if mark.get("is_control_once"):
        return True
    mt = mark.get("mark_type_id")
    if mt is not None and mt not in (1,):
        return True
    return False


def is_control_work_by_name(course_lesson_name: str,
                             ktp_control_names: set) -> bool:
    if not course_lesson_name:
        return False
    norm = _normalize_lesson_name(course_lesson_name)
    if norm in ktp_control_names:
        return True
    if "контрольная работа" in norm.lower():
        return True
    return False


def average_text(score_sum, weight_sum):
    """Расчёт среднего балла для сверки с порталом."""
    exact = f"{score_sum / weight_sum:.4f}".replace(".", ",")
    return (f"сумма отметок с учётом веса {score_sum} ÷ сумма весов "
            f"{weight_sum} = {exact} → "
            + f"{average2(score_sum, weight_sum):.2f}".replace(".", ",")
            + " (округление как на school.mos.ru)")


def mark_value_to_int(mark: dict):
    if not isinstance(mark, dict):
        return None
    val = mark.get("name")
    if val is None:
        values = mark.get("values") or []
        if values and isinstance(values[0], dict):
            grade = values[0].get("grade") or {}
            if isinstance(grade, dict):
                val = grade.get("origin") or grade.get("five")
    if val is None:
        return None
    try:
        return int(float(str(val).replace(",", ".")))
    except Exception:
        return None


def get_academic_year_start() -> int:
    today = datetime.now()
    if today.month >= 9:
        return today.year
    return today.year - 1


# ============================================================
# Сворачиваемая секция
# ============================================================
class CollapsibleSection(QWidget):
    """Сворачиваемый блок с заголовком-кнопкой (▶ / ▼)."""

    def __init__(self, title: str, parent=None, expanded: bool = True,
                 accent_color: str = "#1d4ed8",
                 accent_border: str = "#bfdbfe",
                 accent_bg: str = "#eff6ff",
                 accent_hover: str = "#dbeafe"):
        super().__init__(parent)
        self._title_text = title
        self._status_suffix = ""
        self._expanded = expanded

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        self._header_btn = QToolButton()
        self._header_btn.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextOnly
        )
        self._header_btn.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._header_btn.setCheckable(True)
        self._header_btn.setChecked(expanded)
        self._header_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._header_btn.clicked.connect(self._on_header_clicked)
        self._header_btn.setStyleSheet(f"""
            QToolButton {{
                border: 1px solid {accent_border};
                border-radius: 8px;
                background-color: {accent_bg};
                padding: 5px 10px;
                font-weight: 700;
                font-size: 9.5pt;
                color: {accent_color};
                text-align: left;
            }}
            QToolButton:hover {{
                background-color: {accent_hover};
            }}
            QToolButton:checked {{
                border-bottom-left-radius: 0px;
                border-bottom-right-radius: 0px;
                border-bottom: none;
                background-color: {accent_hover};
            }}
        """)
        main_layout.addWidget(self._header_btn)

        self._content = QWidget()
        self._content.setObjectName("CollapsibleContent")
        self._content.setStyleSheet(f"""
            QWidget#CollapsibleContent {{
                background-color: #ffffff;
                border: 1px solid {accent_border};
                border-top: none;
                border-bottom-left-radius: 8px;
                border-bottom-right-radius: 8px;
            }}
        """)
        self._content_layout = QVBoxLayout(self._content)
        self._content_layout.setContentsMargins(10, 8, 10, 8)
        self._content_layout.setSpacing(8)
        main_layout.addWidget(self._content)

        self._apply_state()
        self._update_header_text()

    def _on_header_clicked(self):
        self._expanded = self._header_btn.isChecked()
        self._apply_state()
        self._update_header_text()

    def _apply_state(self):
        if self._expanded:
            self._content.setVisible(True)
            self._header_btn.setArrowType(Qt.ArrowType.DownArrow)
        else:
            self._content.setVisible(False)
            self._header_btn.setArrowType(Qt.ArrowType.RightArrow)

    def _update_header_text(self):
        arrow = "▼" if self._expanded else "▶"
        suffix = f"  —  {self._status_suffix}" if self._status_suffix else ""
        self._header_btn.setText(f"{arrow}  {self._title_text}{suffix}")

    def content_layout(self) -> QVBoxLayout:
        return self._content_layout

    def set_expanded(self, expanded: bool):
        self._expanded = expanded
        self._header_btn.setChecked(expanded)
        self._apply_state()
        self._update_header_text()

    def set_status_suffix(self, text: str):
        self._status_suffix = text or ""
        self._update_header_text()


# ============================================================
# Поток: загрузка классов
# ============================================================
class OnlineClassesLoadThread(QThread):
    finished = Signal(list)
    error = Signal(str)
    log = Signal(str)

    def __init__(self, auth):
        super().__init__()
        self.auth = auth

    def run(self):
        try:
            from collector import MarksDataCollector
            collector = MarksDataCollector(self.auth)
            self.log.emit("[Online] Загружаю список классов...")
            classes = collector.get_classes() or []
            classes = [c for c in classes if 1 <= c.get("level", 0) <= 11]
            self.log.emit(f"[Online] Получено классов: {len(classes)}")
            note = getattr(collector, "classes_note", "")
            if note:
                self.log.emit(f"[Online] {note}")
            self.finished.emit(classes)
        except Exception as e:
            import traceback
            self.error.emit(f"{type(e).__name__}: {e}\n\n{traceback.format_exc()}")
            self.finished.emit([])


# ============================================================
# Поток: проверка выбранных классов
# ============================================================
class OnlineCheckJournalsThread(QThread):
    progress = Signal(int, int, str)
    row_ready = Signal(dict)
    finished = Signal(int)
    error = Signal(str)
    log = Signal(str)
    incomplete = Signal(list)        # что не удалось учесть

    def __init__(self, auth, selected_classes, period_start, period_end,
                 curriculum_data, academic_year_id, only_subjects=None):
        super().__init__()
        # {класс: {предметы}} — перепроверка отмеченных строк; None — всё
        self.only_subjects = only_subjects
        self.completed = set()       # классы, загруженные без пробелов
        self.problems = []
        self._failed = set()         # что не загрузилось в текущем классе
        self.auth = auth
        self.selected_classes = selected_classes
        self.period_start = period_start
        self.period_end = period_end
        self.curriculum_data = curriculum_data
        self.academic_year_id = academic_year_id
        self._is_running = True

    def stop(self):
        self._is_running = False

    # ------------------------------------------------------------
    # Запросы
    # ------------------------------------------------------------
    # Причина «болезнь». По данным портала: у пропусков «по болезни»
    # absence_reason_id=1 и nonattendance_reason_id=6; пропуски без причины
    # (absence_reason_id=2) в журнале отображаются как «н». Если справочник
    # портала доступен — id берутся по названию («болез»).
    SICK_NONATTENDANCE_IDS_DEFAULT = {6}

    def _load_sick_reason_ids(self):
        """-> (sick_absence_ids, sick_nonattendance_ids)."""
        sick_abs, sick_na = set(), set()
        for endpoint, target in (("core/api/absence_reasons", sick_abs),
                                 ("core/api/nonattendance_reasons", sick_na)):
            try:
                data = self.auth.fetch(endpoint, params={"pid": self.auth.pid})
            except Exception:
                data = None
            if isinstance(data, dict):
                data = data.get("items") or []
            if not isinstance(data, list) or not data:
                self.log.emit(f"[Online] справочник {endpoint}: недоступен")
                continue
            names = []
            for r in data:
                if not isinstance(r, dict):
                    continue
                nm = str(r.get("name") or r.get("short_name") or "")
                names.append(f"{r.get('id')}={nm}")
                if "болез" in nm.lower():
                    target.add(r.get("id"))
            self.log.emit(f"[Online] справочник {endpoint}: {', '.join(names)}")
        if not sick_na:
            sick_na = set(self.SICK_NONATTENDANCE_IDS_DEFAULT)
        return sick_abs, sick_na

    ATT_PER_PAGE = 50        # сервер отдаёт не больше 50 записей на страницу
    ATT_PAGES_AHEAD = 3      # сколько страниц одной группы грузим одновременно
    ATT_MAX_PAGES = 300
    WORKERS = 8

    def _get_json(self, endpoint, params, retries=2):
        """auth.fetch с повтором: при сбое он возвращает None."""
        for attempt in range(retries + 1):
            try:
                data = self.auth.fetch(endpoint, params=params)
            except Exception:
                data = None
            if data is not None:
                return data
            if attempt < retries:
                time.sleep(0.4 * (attempt + 1))
        return None

    def _att_params(self, ids_param, class_level_id, start_str, end_str, page):
        return {
            "academic_year_id": self.academic_year_id,
            "class_level_id": class_level_id,
            "group_ids": ids_param,
            "start_at": start_str,
            "stop_at": end_str,
            "page": page,
            "per_page": self.ATT_PER_PAGE,
            "pid": self.auth.pid,
        }

    def _prefetch_attendances(self, pool, scopes, class_level_id,
                              start_str, end_str):
        """
        Параллельно загружает пропуски для набора областей (scope = набор
        group_ids) и кладёт в кэш. Конец определяем по пустой странице или
        по отсутствию новых id (а не по len(data) < per_page: сервер отдаёт
        не больше 50 записей на страницу). Страницы одной области грузятся
        пачками по ATT_PAGES_AHEAD, разные области — одновременно.
        """
        cache = self.__dict__.get("_att_cache")
        if cache is None:
            cache = self._att_cache = {}
        # области, пропуски которых загрузились не полностью
        broken = self.__dict__.setdefault("_att_broken", set())
        state = {}
        for scope in scopes:
            key = (tuple(sorted(scope)), start_str, end_str)
            if key in broken:
                self._failed.add("пропуски")
            if key in cache or key in state:
                continue
            state[key] = {"ids": ",".join(str(g) for g in key[0]),
                          "seen": set(), "out": [], "next": 1,
                          "done": False}

        # сначала новый портал; что он не отдал — берём со старого
        api = self.__dict__.get("_school")
        if api is not None and state:
            first, last = parse_date_str(start_str), parse_date_str(end_str)
            futures = {
                key: pool.submit(api.attendances, st["ids"], class_level_id,
                                 first, last)
                for key, st in state.items()}
            for key, future in futures.items():
                data = future.result()
                if data is not None:
                    cache[key] = data
                    del state[key]
        from_old = set(state) if api is not None else set()

        while self._is_running:
            active = [(k, st) for k, st in state.items() if not st["done"]]
            if not active:
                break
            futures = []
            for k, st in active:
                for pg in range(st["next"], st["next"] + self.ATT_PAGES_AHEAD):
                    futures.append((k, pg, pool.submit(
                        self._get_json, "core/api/attendances",
                        self._att_params(st["ids"], class_level_id,
                                         start_str, end_str, pg))))
            results = defaultdict(dict)
            for k, pg, fut in futures:
                results[k][pg] = fut.result()
            for k, st in active:
                for pg in sorted(results[k]):
                    data = results[k][pg]
                    if data is None:
                        self._failed.add("пропуски")
                        broken.add(k)
                        if pg == 1:
                            self.log.emit(
                                f"[Online] ⚠ /core/api/attendances (группы "
                                f"{st['ids']}): нет ответа — пропуски не "
                                f"загружены")
                        else:
                            self.log.emit(
                                f"[Online] ⚠ /core/api/attendances (группы "
                                f"{st['ids']}), стр. {pg}: нет ответа")
                        st["done"] = True
                        break
                    if isinstance(data, dict):
                        data = data.get("items") or []
                    new = [r for r in data if isinstance(r, dict)
                           and r.get("id") not in st["seen"]]
                    if not new:
                        st["done"] = True
                        break
                    st["seen"].update(r.get("id") for r in new)
                    st["out"].extend(new)
                    st["next"] = pg + 1
                    if st["next"] > self.ATT_MAX_PAGES:
                        st["done"] = True
                        break
        for key, st in state.items():
            cache[key] = st["out"]
        if from_old - broken:
            self._old_attendances = True

    def _fetch_attendances(self, group_ids, class_level_id,
                           start_str, end_str):
        """Пропуски области из кэша (при промахе — загрузка в одном потоке)."""
        key = (tuple(sorted(group_ids)), start_str, end_str)
        cache = self.__dict__.get("_att_cache") or {}
        if key not in cache:
            with ThreadPoolExecutor(max_workers=self.ATT_PAGES_AHEAD) as pool:
                self._prefetch_attendances(pool, [group_ids], class_level_id,
                                           start_str, end_str)
            cache = self._att_cache
        return cache[key]

    def _fetch_lesson_plans(self, group_ids):
        """Названия контрольных работ по группам: из расписания
        school.mos.ru, а для групп, где оно не получено, — из КТП
        старого портала."""
        api = self.__dict__.get("_school")
        ktp_map = defaultdict(set)
        left = list(group_ids)
        if api is not None and left:
            from datetime import date
            y1 = final_results.year_start(self.academic_year_id)
            first, last = date(y1, 9, 1), date(y1 + 1, 8, 31)
            with ThreadPoolExecutor(max_workers=self.WORKERS) as pool:
                futures = {g: pool.submit(api.schedule, g, first, last)
                           for g in left}
                left = []
                for gid, future in futures.items():
                    try:
                        items = future.result()
                    except Exception:
                        items = None
                    if items is None:
                        left.append(gid)
                        continue
                    ktp_map[gid]            # группа без КР тоже получена
                    for item in items:
                        name = _normalize_lesson_name(
                            item.get("lesson_name") if isinstance(item, dict)
                            else "")
                        if (name and item.get("is_test_planned")
                                and "контрольная работа" in name.lower()):
                            ktp_map[gid].add(name)
            if left:
                self.log.emit(
                    f"[Online] ⚠ КТП {len(left)} групп взято со старого "
                    f"портала")
        if left:
            for gid, names in self._fetch_old_lesson_plans(left).items():
                ktp_map[gid].update(names)
        return ktp_map

    def _fetch_old_lesson_plans(self, group_ids):
        ids_param = ",".join(str(g) for g in group_ids)
        all_plans = []
        page = 1
        per_page = 1000
        while True:
            params = {
                "group_ids": ids_param,
                "ignore_owner": "true",
                "per_page": per_page,
                "page": page,
                "pid": self.auth.pid,
                "status": "for_calendar_plan",
                "with_lessons": "true",
                "with_module_dates": "true",
                "with_modules": "true",
                "with_topics": "true",
            }
            data = self._get_json("jersey/api/lesson_plans", params)
            if data is None:
                self._failed.add("КТП")
                self.log.emit(
                    "[Online] ❌ /jersey/api/lesson_plans: нет ответа")
                break
            if not data:
                break
            if isinstance(data, dict):
                data = data.get("items") or []
            all_plans.extend(data)
            if len(data) < per_page:
                break
            page += 1

        ktp_map = defaultdict(set)
        for plan in all_plans:
            if not isinstance(plan, dict):
                continue
            gid_raw = plan.get("group_id")
            gids = plan.get("group_ids")
            if gid_raw is not None:
                group_id_list = [gid_raw]
            elif isinstance(gids, list):
                group_id_list = gids
            else:
                group_id_list = []

            control_names = set()
            for module in (plan.get("modules") or []):
                for topic in (module.get("topics") or []):
                    for lesson in (topic.get("lessons") or []):
                        name = lesson.get("name") or ""
                        is_test = bool(lesson.get("is_test_planned"))
                        norm = _normalize_lesson_name(name)
                        if not norm:
                            continue
                        if is_test and "контрольная работа" in norm.lower():
                            control_names.add(norm)

            for gid in group_id_list:
                ktp_map[gid].update(control_names)

        return ktp_map

    def _fetch_previous(self, api, auth, previous, ktp_map, y1):
        """
        Отметки учеников из прежних групп за выбранный период. Темы КР этих
        групп дописываются в ktp_map. Возвращает (отметки, множество
        (предмет, ID ученика), у которых отметки не загрузились).
        """
        jobs = []
        for key, old_groups in previous.items():
            for gid, (begin, end, _) in old_groups.items():
                begin = max(begin, self.period_start.date())
                end = min(end, self.period_end.date())
                if begin <= end:
                    jobs.append((key, gid, begin, end))
        marks, missed = [], set()
        if not jobs:
            return marks, missed
        with ThreadPoolExecutor(max_workers=self.WORKERS) as pool:
            f_plans = pool.submit(self._fetch_lesson_plans,
                                  sorted({job[1] for job in jobs}, key=str))
            futures = [
                (key, pool.submit(final_results.load_previous_marks, api,
                                  auth, gid, key[1], begin, end, y1))
                for key, gid, begin, end in jobs]
            for key, future in futures:
                data, _ = future.result()
                if data is None:
                    missed.add(key)
                else:
                    marks.extend(m for m in data if not m.get("deleted_by"))
            for gid, names in f_plans.result().items():
                ktp_map[gid].update(names)
        return marks, missed

    # ------------------------------------------------------------
    # Основной цикл
    # ------------------------------------------------------------
    def run(self):
        try:
            from collector import MarksDataCollector
            collector = MarksDataCollector(self.auth)
            collector.auth.aid = str(self.academic_year_id)
            collector.auth.curr_aid = str(self.academic_year_id)

            total = len(self.selected_classes)
            rows = 0
            api = self._school = SchoolApi(collector.auth)
            y1 = final_results.year_start(self.academic_year_id)
            problems = []
            old_students = False     # были ли ученики со старого портала
            old_mark_subjects = []   # где отметки взяты со старого портала

            start_str = self.period_start.strftime("%d.%m.%Y")
            end_str = self.period_end.strftime("%d.%m.%Y")

            for idx, class_info in enumerate(self.selected_classes):
                if not self._is_running:
                    self.log.emit("[Online] ⏹ Остановка проверки.")
                    break

                class_name = class_info.get("name", "")
                class_id = class_info.get("id")
                class_level = class_info.get("level", 0)
                self.progress.emit(idx + 1, total, class_name)
                self._failed = set()

                try:
                    groups = collector.get_groups_for_class(class_id) or []
                except Exception as e:
                    self.log.emit(f"[Online] ❌ {class_name}: группы — {e}")
                    continue

                valid_groups = []
                for g in groups:
                    if not g.get("id"):
                        continue
                    if g.get("is_metagroup"):
                        continue
                    if g.get("is_ndo"):
                        continue
                    valid_groups.append(g)

                if self.only_subjects is not None:
                    # все подгруппы нужных предметов: отметки и пропуски
                    # ученика считаются по ним вместе
                    wanted = self.only_subjects.get(class_name, set())
                    valid_groups = [
                        g for g in valid_groups
                        if final_results.subject_of(g) in wanted]
                    if not valid_groups:
                        problems.append(
                            f"{class_name}: не получены журналы отмеченных "
                            f"предметов")

                if not valid_groups:
                    continue

                request_group_ids = set()
                subgroup_scope = {}
                for g in valid_groups:
                    gid = g["id"]
                    meta_ids = g.get("meta_group_ids") or []
                    scope = [gid] + [m for m in meta_ids if m]
                    request_group_ids.update(scope)
                    subgroup_scope[gid] = set(scope)

                request_group_ids = list(request_group_ids)

                # Всё, что нужно классу, грузим параллельно: отметки, КТП,
                # ученики групп и пропуски (только для групп, которые будут
                # обрабатываться — «Математика» 7–11 пропускается).
                work_groups = [
                    g for g in valid_groups
                    if not (class_level >= 7 and (
                        g.get("subject_name") or g.get("name", "") or ""
                    ).strip().lower() == "математика")
                ]
                subject_groups = defaultdict(list)
                for g in work_groups:
                    subject_groups[final_results.subject_of(g)].append(g)
                with ThreadPoolExecutor(max_workers=self.WORKERS) as pool:
                    f_marks = {
                        subject: pool.submit(
                            final_results.load_marks, api, collector.auth,
                            items, class_info, y1)
                        for subject, items in subject_groups.items()}
                    f_plans = pool.submit(self._fetch_lesson_plans,
                                          request_group_ids)
                    f_students = {
                        g["id"]: pool.submit(final_results.load_students, api,
                                             collector.auth, g["id"], class_id)
                        for g in work_groups}
                    if self.__dict__.get("_sick_ids") is None:
                        self._sick_ids = self._load_sick_reason_ids()
                        self.log.emit(
                            f"[Online] «болезнь»: absence_reason_id="
                            f"{sorted(self._sick_ids[0], key=str)}, "
                            f"nonattendance_reason_id="
                            f"{sorted(self._sick_ids[1], key=str)}")
                    self._prefetch_attendances(
                        pool, [subgroup_scope[g["id"]] for g in work_groups],
                        class_level, start_str, end_str)
                    marks, seen_marks = [], set()
                    no_marks = set()     # предметы без отметок из-за сбоя
                    for subject, future in f_marks.items():
                        try:
                            data, old = future.result()
                        except Exception as e:
                            self.log.emit(
                                f"[Online] ❌ {class_name}, {subject}: "
                                f"отметки — {e}")
                            data, old = None, False
                        if data is None:
                            self._failed.add("отметки")
                            no_marks.add(subject)
                            problems.append(
                                f"{class_name}, {subject}: не загружены "
                                f"отметки, строки не выведены")
                            continue
                        if old:
                            old_mark_subjects.append(
                                f"{class_name} {subject}")
                        for m in data:
                            mark_id = m.get("id")
                            if mark_id is not None:
                                if mark_id in seen_marks:
                                    continue
                                seen_marks.add(mark_id)
                            marks.append(m)
                    ktp_map = f_plans.result()
                    students_by_group = {}
                    for group in work_groups:
                        gid = group["id"]
                        try:
                            data, old = f_students[gid].result()
                        except Exception as e:
                            self.log.emit(
                                f"[Online] ❌ {class_name}: ученики группы "
                                f"{gid} — {e}")
                            data, old = None, False
                        if data is None:
                            self._failed.add("ученики")
                            problems.append(
                                f"{class_name}, "
                                f"{final_results.subject_of(group)}: не "
                                f"загружены ученики группы {gid}")
                        elif old:
                            old_students = True
                        students_by_group[gid] = data or []

                # Другие подгруппы и прежние группы переведённых учеников
                previous = final_results.previous_groups(
                    work_groups, students_by_group, y1)
                old_marks, missed = self._fetch_previous(
                    api, collector.auth, previous, ktp_map, y1)
                marks = marks + old_marks
                additions = final_results.subgroup_additions(
                    work_groups, students_by_group, subgroup_scope, previous)
                for subject, sid in sorted(missed, key=str):
                    fio = next(
                        (self._student_fio(s)
                         for group_students in students_by_group.values()
                         for s in group_students if s.get("id") == sid),
                        f"ID {sid}")
                    problems.append(
                        f"{class_name}, {subject}, {fio}: не загружены "
                        f"отметки из прежней группы, строка не выведена")

                self.log.emit(
                    f"[Online] {class_name}: групп={len(valid_groups)}, "
                    f"отметок={len(marks)}, КТП-групп={len(ktp_map)}"
                )

                # при перепроверке неполные данные не заменяют прежние
                if self.only_subjects is not None and self._failed:
                    problems.append(
                        f"{class_name}: не загружены "
                        f"{', '.join(sorted(self._failed))} — строки класса "
                        f"оставлены прежними")
                    continue

                for group in valid_groups:
                    if not self._is_running:
                        break
                    if final_results.subject_of(group) in no_marks:
                        continue
                    try:
                        rows += self._process_group(
                            collector, class_name, class_level,
                            class_id, group, marks,
                            ktp_map, subgroup_scope,
                            students_by_group.get(group.get("id")),
                            additions, missed
                        )
                    except Exception as e:
                        self._failed.add("часть журналов")
                        self.log.emit(
                            f"[Online] ❌ {class_name} / "
                            f"{group.get('subject_name', '?')}: {e}"
                        )
                        continue

                if self._is_running and not self._failed:
                    self.completed.add(class_name)
                elif self.only_subjects is not None and self._is_running:
                    problems.append(
                        f"{class_name}: не обработана часть журналов — "
                        f"строки класса оставлены прежними")

            if self.__dict__.get("_reason_stat"):
                self.log.emit(
                    "[Online] пропуски по (absence_reason_id, "
                    "nonattendance_reason_id): "
                    + ", ".join(f"{k}: {v}" for k, v in
                                sorted(self._reason_stat.items(),
                                       key=lambda kv: str(kv[0]))))
            if old_mark_subjects:
                shown = ", ".join(old_mark_subjects[:5])
                if len(old_mark_subjects) > 5:
                    shown += f" и ещё {len(old_mark_subjects) - 5}"
                problems.append(
                    f"Отметки взяты со старого портала ({shown}): они могут "
                    f"отличаться от нового журнала")
            if self.__dict__.get("_old_attendances"):
                self.log.emit(
                    "[Online] ⚠ часть пропусков загружена со старого портала"
                    + (f" (school.mos.ru: {api.errors['пропуски']})"
                       if "пропуски" in api.errors else ""))
            if old_students:
                problems.append(
                    "Часть учеников загружена со старого портала: оценки из "
                    "прежних классов могли учесться не полностью")
            self.problems = problems
            self.finished.emit(rows)
            if problems and self.only_subjects is None:
                self.incomplete.emit(problems)

        except Exception as e:
            import traceback
            self.error.emit(
                f"{type(e).__name__}: {e}\n\n{traceback.format_exc()}"
            )
            self.finished.emit(0)

    # ------------------------------------------------------------
    # Обработка одной группы
    # ------------------------------------------------------------
    def _process_group(self, collector, class_name, class_level,
                       class_id, group, marks_all,
                       ktp_map, subgroup_scope, students=None,
                       additions=None, missed=()):
        group_id = group.get("id")
        subject_name = (
            group.get("subject_name")
            or group.get("name", "")
            or ""
        )
        if not group_id:
            return 0

        # Пропуск «Математика» для 7-11
        if class_level >= 7 and subject_name.strip().lower() == "математика":
            self.log.emit(
                f"[Online] ⏭ Пропуск «Математика» "
                f"({class_name}, {class_level} кл.)"
            )
            return 0

        teacher_name = collector.get_teacher_name(None, group_id) or "Не указан"
        lessons_per_week = 0
        teachers = group.get("teachers") or []
        if teachers:
            try:
                lessons_per_week = int(teachers[0].get("max_hours") or 0)
            except Exception:
                lessons_per_week = 0

        if lessons_per_week == 0:
            class_key = (class_name or "").upper()
            if class_key in self.curriculum_data:
                subj_lower = subject_name.lower()
                for curr_subj, hours in self.curriculum_data[class_key].items():
                    if (subj_lower == curr_subj.lower()
                            or subj_lower in curr_subj.lower()
                            or curr_subj.lower() in subj_lower):
                        lessons_per_week = hours
                        break
        min_marks = get_min_marks_required(lessons_per_week)

        if students is None:
            students = collector.get_students_for_group(group_id, class_id) or []
        if not students:
            return 0

        scope = subgroup_scope.get(group_id, {group_id})

        ktp_control_names = set()
        for gid in scope:
            ktp_control_names.update(ktp_map.get(gid, set()))

        # ученик -> что учесть сверх этой группы
        extra = {sid: info for (gid, sid), info in (additions or {}).items()
                 if gid == group_id}
        subject_key = final_results.subject_of(group)

        # ----- Отметки -----
        marks_group = []
        for m in marks_all:
            if not isinstance(m, dict) or m.get("deleted_by"):
                continue
            mg = m.get("group_id")
            if mg not in scope:
                info = extra.get(m.get("student_profile_id"))
                if not info or mg not in info["groups"]:
                    continue
            dt = parse_date_str(m.get("date"))
            if not dt or not (self.period_start <= dt <= self.period_end):
                continue
            marks_group.append(m)

        marks_by_student = defaultdict(list)
        for m in marks_group:
            sid = m.get("student_profile_id")
            if sid is None:
                continue
            marks_by_student[sid].append(m)

        # ----- Пропуски -----
        # /core/api/attendances журнала: считаем уникальные пары
        # (ученик, урок). Причина «болезнь» — «б», остальные — «н».
        if self.__dict__.get("_sick_ids") is None:
            self._sick_ids = self._load_sick_reason_ids()
        student_ids = {s.get("id") for s in students
                       if s.get("id") is not None}
        period = (self.period_start.strftime("%d.%m.%Y"),
                  self.period_end.strftime("%d.%m.%Y"))
        atts = list(self._fetch_attendances(scope, class_level, *period))
        # пропуски в других подгруппах класса, из которых ученик перешёл
        for sid, info in extra.items():
            for other in info["scopes"]:
                atts.extend(
                    r for r in self._fetch_attendances(other, class_level,
                                                       *period)
                    if r.get("student_profile_id") == sid)
        absences_by_student = defaultdict(lambda: {"н": 0, "б": 0})
        sick_abs, sick_na = self._sick_ids
        reason_stat = self.__dict__.get("_reason_stat")
        if reason_stat is None:
            reason_stat = self._reason_stat = defaultdict(int)
        # Одна пара (ученик, урок) может прийти несколькими записями
        # (причину меняли) — берём последнюю, с наибольшим id.
        latest = {}
        for rec in atts:
            sid = rec.get("student_profile_id")
            if sid not in student_ids:
                continue
            dt = parse_date_str(rec.get("date"))
            if not dt or not (self.period_start <= dt <= self.period_end):
                continue
            pair = (sid, rec.get("schedule_lesson_id") or rec.get("id"))
            prev = latest.get(pair)
            if prev is None or (rec.get("id") or 0) > (prev.get("id") or 0):
                latest[pair] = rec
        for (sid, _), rec in latest.items():
            rid = rec.get("absence_reason_id")
            nid = rec.get("nonattendance_reason_id")
            reason_stat[(rid, nid)] += 1
            # «б» — только если причина неявки именно «болезнь»
            # (nonattendance_reason_id из справочника портала, по умолчанию 6).
            # absence_reason_id («уважительная/неуважительная») не учитываем.
            is_sick = nid is not None and nid in sick_na
            absences_by_student[sid]["б" if is_sick else "н"] += 1

        rows_emitted = 0
        for student in students:
            if not self._is_running:
                break
            sid = student.get("id")
            if sid is None or (subject_key, sid) in missed:
                continue
            fio = self._student_fio(student)
            info = extra.get(sid) or {}
            control_names = ktp_control_names.union(
                *(ktp_map.get(g, set()) for g in info.get("groups", ())))
            old_titles = info.get("old", {})
            from_old = defaultdict(int)   # прежняя группа -> число отметок

            marks_count = 0
            weight_sum = 0
            score_sum = 0
            kr_count = 0
            kr_marks_count = 0

            for m in marks_by_student.get(sid, []):
                mv = mark_value_to_int(m)
                if mv is None:
                    continue
                try:
                    w = int(m.get("weight") or 1)
                except Exception:
                    w = 1
                marks_count += 1
                if m.get("group_id") in old_titles:
                    from_old[m["group_id"]] += 1
                weight_sum += w
                score_sum += mv * w

                course_lesson_name = m.get("course_lesson_name") or ""
                is_kr = is_control_work_by_name(
                    course_lesson_name, control_names
                )
                if not is_kr:
                    is_kr = is_control_work_by_mark(m)

                if is_kr:
                    kr_count += 1
                    kr_marks_count += w

            abs_n = absences_by_student[sid]["н"]
            abs_b = absences_by_student[sid]["б"]

            row = {
                "class": class_name,
                "subject": subject_name,
                "student": fio,
                "teacher": teacher_name,
                "marks_count": marks_count,
                "min_marks_required": min_marks,
                "avg_mark": 0.0,
                "kr_count": kr_count,
                "kr_marks_count": kr_marks_count,
                "abs_n": abs_n,
                "abs_b": abs_b,
                "lessons_per_week": lessons_per_week,
                "_weight_sum": weight_sum,
                "_score_sum": score_sum,
                "transfer": [f"{old_titles[g]}: {count}"
                             for g, count in sorted(from_old.items())],
            }
            self.row_ready.emit(row)
            rows_emitted += 1

        return rows_emitted

    @staticmethod
    def _student_fio(student):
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


# ============================================================
# Вкладка
# ============================================================
class CheckJournalsOnlineTab(QWidget):
    """Вкладка «🔍 Проверка журналов Online»."""

    log_signal = Signal(str)

    COL_CHECK = 12
    # что сравнивается, чтобы сказать, изменилась ли строка
    COMPARED = ("teacher", "marks_count", "min_marks_required", "avg_mark",
                "kr_count", "kr_marks_count", "abs_n", "abs_b", "transfer")

    def __init__(self, parent):
        super().__init__()
        self.main_window = parent
        self.auth = None
        self.academic_year_id = 14
        self.all_classes = []
        self.class_checkboxes = []
        self.parallel_checkboxes = {}
        self.all_results = []
        self.filtered_results = []
        self.curriculum_data = {}
        self._is_loading = False
        self._context = None          # период и классы показанной проверки
        self._raw_rows = []           # строки идущей перепроверки
        self._recheck_keys = set()
        self.check_thread = None
        self.classes_thread = None
        self.last_export_path = None
        self.initUI()
        self.log_signal.connect(self.append_to_status)

    # ================================================================
    # UI
    # ================================================================
    def initUI(self):
        outer = QVBoxLayout(self)
        outer.setSpacing(6)
        outer.setContentsMargins(10, 8, 10, 8)

        title = QLabel("🔍  Проверка журналов Online")
        title.setStyleSheet(
            "font-size: 13pt; font-weight: 700; color: #0f172a; padding: 2px 0 4px 0;"
        )
        outer.addWidget(title)

        subtitle = QLabel(
            "Онлайн-проверка накопляемости, средних баллов, КР и пропусков. "
            "Данные загружаются напрямую из ЭЖД МЭШ."
        )
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("color: #64748b; margin-bottom: 4px;")
        outer.addWidget(subtitle)

        # === Секция 1: Период ===
        self.section_period = CollapsibleSection(
            "📅  Период проверки", expanded=True
        )
        period_layout = self.section_period.content_layout()

        rb_row = QHBoxLayout()
        rb_row.setSpacing(8)
        self.rb_group = QButtonGroup(self)
        for i, (code, label) in enumerate([
            ("Т1", "Триместр 1"), ("Т2", "Триместр 2"), ("Т3", "Триместр 3"),
            ("П1", "Полугодие 1"), ("П2", "Полугодие 2"), ("Год", "Весь год"),
            ("custom", "Свой период (даты ниже)"),
        ]):
            rb = QRadioButton("Свой" if code == "custom" else code)
            rb.setToolTip(label)
            rb.setProperty("period_code", code)
            self.rb_group.addButton(rb, i)
            rb_row.addWidget(rb)
            if code == "Т2":
                rb.setChecked(True)
        rb_row.addStretch()
        rb_wrap = QWidget()
        rb_wrap.setLayout(rb_row)
        period_layout.addWidget(rb_wrap)

        custom_row = QHBoxLayout()
        custom_row.setSpacing(8)
        custom_row.addWidget(QLabel("с:"))

        start_year = get_academic_year_start()
        self.start_date_edit = QDateEdit()
        self.start_date_edit.setCalendarPopup(True)
        self.start_date_edit.setDisplayFormat("dd.MM.yyyy")
        self.start_date_edit.setDate(QDate(start_year, 9, 1))
        self.start_date_edit.setEnabled(False)
        custom_row.addWidget(self.start_date_edit)

        custom_row.addWidget(QLabel("по:"))
        self.end_date_edit = QDateEdit()
        self.end_date_edit.setCalendarPopup(True)
        self.end_date_edit.setDisplayFormat("dd.MM.yyyy")
        self.end_date_edit.setDate(QDate.currentDate())
        self.end_date_edit.setEnabled(False)
        custom_row.addWidget(self.end_date_edit)
        custom_row.addStretch()
        custom_wrap = QWidget()
        custom_wrap.setLayout(custom_row)
        period_layout.addWidget(custom_wrap)

        self.rb_group.buttonToggled.connect(self._on_period_changed)
        outer.addWidget(self.section_period)

        # === Секция 2: Параллели и классы ===
        self.section_classes = CollapsibleSection(
            "🎓  Параллели и классы (1-11)", expanded=True,
            accent_color="#7c3aed", accent_border="#c4b5fd",
            accent_bg="#f5f3ff", accent_hover="#ede9fe",
        )
        classes_layout = self.section_classes.content_layout()

        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        self.load_classes_btn = QPushButton("📋 Загрузить классы")
        self.load_classes_btn.setMinimumHeight(26)
        self.load_classes_btn.setEnabled(False)
        self.load_classes_btn.setStyleSheet("""
            QPushButton {
                background: #eff6ff; color: #1d4ed8;
                border: 1px solid #bfdbfe; font-weight: 600;
            }
            QPushButton:hover { background: #dbeafe; }
            QPushButton:disabled { background: #f1f5f9; color: #94a3b8; border-color: #e2e8f0; }
        """)
        self.load_classes_btn.clicked.connect(self.load_classes)
        top_row.addWidget(self.load_classes_btn)
        top_row.addStretch()
        classes_layout.addLayout(top_row)

        self.class_picker = ClassPicker(min_h=220, max_h=420)
        self.class_picker.changed.connect(self._update_check_button)
        classes_layout.addWidget(self.class_picker)
        outer.addWidget(self.section_classes)

        # === Секция 3: Управление ===
        self.section_control = CollapsibleSection(
            "⚙️  Управление", expanded=True,
            accent_color="#0369a1", accent_border="#7dd3fc",
            accent_bg="#f0f9ff", accent_hover="#e0f2fe",
        )
        control_layout = self.section_control.content_layout()

        ctl_row = QHBoxLayout()
        ctl_row.setSpacing(6)

        self.check_btn = QPushButton("🔍  Проверить выбранные классы")
        self.check_btn.setMinimumHeight(32)
        self.check_btn.setEnabled(False)
        self.check_btn.setStyleSheet("""
            QPushButton {
                background-color: #1d4ed8; color: #ffffff;
                font-weight: 700; border: none; border-radius: 7px;
                font-size: 9.5pt;
            }
            QPushButton:hover { background-color: #1e40af; }
            QPushButton:disabled { background-color: #cbd5e1; color: #64748b; }
        """)
        self.check_btn.clicked.connect(self.check_selected)
        ctl_row.addWidget(self.check_btn)

        self.stop_btn = QPushButton("⏹  Остановить")
        self.stop_btn.setMinimumHeight(32)
        self.stop_btn.setEnabled(False)
        self.stop_btn.setMaximumWidth(140)
        self.stop_btn.setStyleSheet("""
            QPushButton {
                background-color: #fff1f2; color: #be123c;
                border: 1px solid #fecdd3; font-weight: 600;
            }
            QPushButton:hover { background-color: #ffe4e6; }
            QPushButton:disabled { background: #f1f5f9; color: #94a3b8; border-color: #e2e8f0; }
        """)
        self.stop_btn.clicked.connect(self.stop_check)
        ctl_row.addWidget(self.stop_btn)

        ctl_row.addStretch()

        self.export_btn = QPushButton("📊  Экспорт в Excel")
        self.export_btn.setMinimumHeight(28)
        self.export_btn.setEnabled(False)
        self.export_btn.setStyleSheet("""
            QPushButton {
                background-color: #059669; color: #ffffff;
                font-weight: 600; border: none; border-radius: 6px;
            }
            QPushButton:hover { background-color: #047857; }
            QPushButton:disabled { background-color: #cbd5e1; color: #64748b; }
        """)
        self.export_btn.clicked.connect(self.export_to_excel)
        ctl_row.addWidget(self.export_btn)

        ctl_wrap = QWidget()
        ctl_wrap.setLayout(ctl_row)
        control_layout.addWidget(ctl_wrap)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        control_layout.addWidget(self.progress_bar)
        outer.addWidget(self.section_control)

        # === Секция 4: Фильтры ===
        self.section_filters = CollapsibleSection(
            "🔎  Фильтры", expanded=True,
            accent_color="#0369a1", accent_border="#7dd3fc",
            accent_bg="#f0f9ff", accent_hover="#e0f2fe",
        )
        filter_grid = QGridLayout()
        filter_grid.setVerticalSpacing(8)
        filter_grid.setHorizontalSpacing(10)

        filter_grid.addWidget(QLabel("Класс:"), 0, 0)
        self.filter_class = QLineEdit()
        self.filter_class.setPlaceholderText("напр. 5А")
        self.filter_class.setFixedWidth(100)
        self.filter_class.textChanged.connect(self.apply_filter)
        filter_grid.addWidget(self.filter_class, 0, 1)

        filter_grid.addWidget(QLabel("Предмет:"), 0, 2)
        self.filter_subject = QLineEdit()
        self.filter_subject.setPlaceholderText("напр. Математика")
        self.filter_subject.setFixedWidth(160)
        self.filter_subject.textChanged.connect(self.apply_filter)
        filter_grid.addWidget(self.filter_subject, 0, 3)

        filter_grid.addWidget(QLabel("Ученик:"), 0, 4)
        self.filter_student = QLineEdit()
        self.filter_student.setPlaceholderText("ФИО")
        self.filter_student.setFixedWidth(180)
        self.filter_student.textChanged.connect(self.apply_filter)
        filter_grid.addWidget(self.filter_student, 0, 5)

        filter_grid.addWidget(QLabel("Учитель:"), 0, 6)
        self.filter_teacher = QLineEdit()
        self.filter_teacher.setPlaceholderText("ФИО")
        self.filter_teacher.setFixedWidth(180)
        self.filter_teacher.textChanged.connect(self.apply_filter)
        filter_grid.addWidget(self.filter_teacher, 0, 7)

        self.problems_only_cb = QCheckBox("Только проблемные")
        self.problems_only_cb.setStyleSheet("font-weight: 700; color: #b91c1c;")
        self.problems_only_cb.stateChanged.connect(self.apply_filter)
        filter_grid.addWidget(self.problems_only_cb, 1, 0, 1, 2)

        filter_grid.addWidget(QLabel("Накопляемость <"), 1, 2)
        self.filter_accumulation_spin = QSpinBox()
        self.filter_accumulation_spin.setRange(0, 100)
        self.filter_accumulation_spin.setSuffix(" %")
        self.filter_accumulation_spin.setFixedWidth(90)
        self.filter_accumulation_spin.valueChanged.connect(self.apply_filter)
        filter_grid.addWidget(self.filter_accumulation_spin, 1, 3)

        filter_grid.addWidget(QLabel("Средний балл <"), 1, 4)
        self.filter_avg_spin = QDoubleSpinBox()
        self.filter_avg_spin.setRange(2.0, 5.0)
        self.filter_avg_spin.setSingleStep(0.1)
        self.filter_avg_spin.setFixedWidth(90)
        self.filter_avg_spin.valueChanged.connect(self.apply_filter)
        filter_grid.addWidget(self.filter_avg_spin, 1, 5)

        self.clear_filters_btn = QPushButton("Очистить фильтры")
        self.clear_filters_btn.setStyleSheet("""
            QPushButton {
                background: #fff1f2; color: #be123c;
                border: 1px solid #fecdd3; font-weight: 600;
            }
            QPushButton:hover { background: #ffe4e6; }
        """)
        self.clear_filters_btn.clicked.connect(self.clear_filters)
        filter_grid.addWidget(self.clear_filters_btn, 1, 7)

        filters_wrap = QWidget()
        filters_wrap.setLayout(filter_grid)
        self.section_filters.content_layout().addWidget(filters_wrap)
        outer.addWidget(self.section_filters)

        # === Выбор строк для повторной проверки ===
        select_row = QHBoxLayout()
        select_row.setSpacing(8)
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
            select_row.addWidget(button)
        select_row.addStretch()
        self.selected_count_label = QLabel("Выбрано: 0")
        self.selected_count_label.setStyleSheet(
            "color: #1d4ed8; background: #eff6ff; border: 1px solid #bfdbfe;"
            " border-radius: 6px; padding: 5px 10px; font-weight: 700;")
        select_row.addWidget(self.selected_count_label)
        self.recheck_btn = QPushButton("🔄  Перепроверить выбранные")
        self.recheck_btn.setMinimumHeight(30)
        self.recheck_btn.setEnabled(False)
        self.recheck_btn.setToolTip(
            "Заново загрузить отмеченные строки за тот же период")
        self.recheck_btn.setStyleSheet("""
            QPushButton {
                background-color: #7c3aed; color: #ffffff;
                font-weight: 700; border: none; border-radius: 7px;
                padding: 4px 14px;
            }
            QPushButton:hover { background-color: #6d28d9; }
            QPushButton:disabled { background-color: #cbd5e1; color: #64748b; }
        """)
        self.recheck_btn.clicked.connect(self.recheck_selected)
        select_row.addWidget(self.recheck_btn)
        outer.addLayout(select_row)

        # === Таблица предпросмотра ===
        self.results_table = QTableWidget()
        self.results_table.setAlternatingRowColors(True)
        self.results_table.setSortingEnabled(True)
        self.results_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self.results_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self.results_table.horizontalHeader().setStretchLastSection(True)
        self.results_table.setColumnCount(13)
        self.results_table.setHorizontalHeaderLabels([
            "Класс", "Предмет", "Ученик", "Учитель",
            "Кол-во отметок", "Кол-во отметок для аттестации",
            "Средний балл", "Кол-во КР", "Отметок за КР",
            "Пропуски (н)", "Пропуски (б)", "Учтены из прежних групп", "✓",
        ])
        # колонка с галочками — последняя по номеру, но показана первой
        self.results_table.horizontalHeader().moveSection(self.COL_CHECK, 0)
        self.results_table.itemChanged.connect(self._on_item_changed)
        self.results_table.verticalHeader().setDefaultSectionSize(28)
        outer.addWidget(self.results_table, 1)

        self.status_label = QLabel("Готов к работе")
        self.status_label.setStyleSheet("""
            color: #1e40af; background: #eff6ff;
            border-radius: 6px; padding: 4px 8px;
            font-weight: 600;
        """)
        outer.addWidget(self.status_label)

        self._load_settings()

    def _on_period_changed(self, btn, checked):
        if not checked:
            return
        code = btn.property("period_code")
        is_custom = (code == "custom")
        self.start_date_edit.setEnabled(is_custom)
        self.end_date_edit.setEnabled(is_custom)

        if is_custom:
            start_year = get_academic_year_start()
            current = self.start_date_edit.date()
            if current.month() != 9 or current.day() != 1:
                self.start_date_edit.setDate(QDate(start_year, 9, 1))

    def _load_settings(self):
        settings = load_project_settings()
        try:
            acc = int(settings.get("threshold_accumulation", 70))
            self.filter_accumulation_spin.setValue(acc)
        except Exception:
            pass
        try:
            avg = float(settings.get("threshold_avg_mark", 3.5))
            self.filter_avg_spin.setValue(avg)
        except Exception:
            pass
        cur_path = settings.get("curriculum_file", "")
        if cur_path:
            self.curriculum_data = load_curriculum_from_file(cur_path)
            print(f"[Online] УП загружен: {len(self.curriculum_data)} классов")

    def reload_settings(self):
        self._load_settings()
        self.append_to_status("Настройки перезагружены")

    # ================================================================
    # Авторизация / год
    # ================================================================
    def on_auth_updated(self, auth):
        self.auth = auth
        self.load_classes_btn.setEnabled(bool(auth))
        if auth:
            self.append_to_status("✅ Авторизация получена")
            self._load_settings()

    def on_academic_year_updated(self, aid):
        self.academic_year_id = aid
        if self.auth:
            self.auth.aid = str(aid)
            self.auth.curr_aid = str(aid)
        self.append_to_status(f"📅 Учебный год: {aid}")

    # ================================================================
    # Загрузка классов
    # ================================================================
    def load_classes(self):
        if not self.auth:
            QMessageBox.warning(self, "Ошибка", "Нет авторизации.")
            return
        self.load_classes_btn.setEnabled(False)
        self.load_classes_btn.setText("⏳ Загрузка...")
        self.classes_thread = OnlineClassesLoadThread(self.auth)
        self.classes_thread.log.connect(self.append_to_status)
        self.classes_thread.finished.connect(self.on_classes_loaded)
        self.classes_thread.error.connect(
            lambda e: QMessageBox.critical(self, "Ошибка", e)
        )
        self.classes_thread.start()

    def on_classes_loaded(self, classes):
        self.load_classes_btn.setEnabled(True)
        self.load_classes_btn.setText("📋  Загрузить классы")
        if not classes:
            QMessageBox.warning(self, "Ошибка", "Список классов пуст.")
            return
        self.all_classes = classes
        self.class_picker.set_classes(classes)
        self._update_check_button()
        self.append_to_status(
            f"✅ Загружено классов: {len(classes)} "
            f"(из них НДО: {self.class_picker.ndo_count()})")
        self.append_to_status("🏫 " + buildings_summary(classes))

    def _get_selected_classes(self):
        return self.class_picker.checked_classes()

    def _update_check_button(self, *_):
        selected = self._get_selected_classes()
        self.check_btn.setEnabled(
            bool(selected) and not self._is_loading and self.auth is not None
        )

    # ================================================================
    # Проверка
    # ================================================================
    def _get_period_dates(self):
        checked_btn = self.rb_group.checkedButton()
        code = checked_btn.property("period_code") if checked_btn else "Т2"

        if code == "custom":
            s = self.start_date_edit.date()
            e = self.end_date_edit.date()
            start_dt = datetime(s.year(), s.month(), s.day())
            end_dt = datetime(e.year(), e.month(), e.day())
            if start_dt > end_dt:
                return None, None, ""
            return start_dt, end_dt, f"{s.toString('dd.MM.yyyy')}–{e.toString('dd.MM.yyyy')}"

        now = datetime.now()
        if now.month >= 9:
            y1, y2 = now.year, now.year + 1
        else:
            y1, y2 = now.year - 1, now.year

        if code == "Т1":
            return datetime(y1, 9, 1), datetime(y1, 11, 30), "Триместр 1"
        if code == "Т2":
            return datetime(y1, 12, 1), datetime(y2, 2, 28), "Триместр 2"
        if code == "Т3":
            return datetime(y2, 3, 1), datetime(y2, 5, 31), "Триместр 3"
        if code == "П1":
            return datetime(y1, 9, 1), datetime(y1, 12, 31), "Полугодие 1"
        if code == "П2":
            return datetime(y2, 1, 1), datetime(y2, 5, 31), "Полугодие 2"
        if code == "Год":
            return datetime(y1, 9, 1), datetime(y2, 5, 31), "Учебный год"
        return None, None, ""

    def check_selected(self):
        if self._is_loading:
            return
        selected = self._get_selected_classes()
        if not selected:
            QMessageBox.warning(self, "Ошибка", "Выберите хотя бы один класс.")
            return
        start_dt, end_dt, period_name = self._get_period_dates()
        if not start_dt or not end_dt:
            QMessageBox.warning(self, "Ошибка", "Некорректный период.")
            return

        settings = load_project_settings()
        cur_path = settings.get("curriculum_file", "")
        if cur_path:
            self.curriculum_data = load_curriculum_from_file(cur_path)

        self._is_loading = True
        self.check_btn.setEnabled(False)
        self.export_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.results_table.setRowCount(0)
        self.all_results = []
        self.filtered_results = []
        self._context = {
            "start": start_dt, "end": end_dt, "name": period_name,
            "year": self.academic_year_id,
            "classes": {c.get("name", ""): c for c in selected},
        }
        self._update_selection_state()

        self.append_to_status(f"🚀 Запуск проверки: {len(selected)} классов")
        self.append_to_status(f"📅 Период: {period_name}")

        self.check_thread = OnlineCheckJournalsThread(
            self.auth, selected, start_dt, end_dt,
            self.curriculum_data, self.academic_year_id,
        )
        self.check_thread.progress.connect(self._on_progress)
        self.check_thread.row_ready.connect(self._on_row_ready)
        self.check_thread.finished.connect(self._on_check_finished)
        self.check_thread.error.connect(
            lambda e: QMessageBox.critical(self, "Ошибка", e)
        )
        self.check_thread.log.connect(self.append_to_status)
        self.check_thread.incomplete.connect(self._show_incomplete)
        self.check_thread.start()

    def _show_incomplete(self, problems):
        shown = "\n".join(problems[:15])
        if len(problems) > 15:
            shown += f"\n… и ещё {len(problems) - 15}"
        QMessageBox.warning(self, "Проверка с замечаниями", shown)

    def _on_progress(self, current, total, name):
        if total > 0:
            pct = int(current / total * 100)
            self.progress_bar.setValue(pct)
            self.progress_bar.setFormat(
                f"Проверка {current}/{total}: {name} ({pct}%)"
            )

    def _on_row_ready(self, row):
        self.all_results.append(row)

    def _merge_rows(self, raw_rows):
        # Мерж дублирующихся строк (по подгруппам одного предмета)
        merged = {}
        order = []

        for r in raw_rows:
            key = (r.get("class", ""), r.get("subject", ""),
                   r.get("student", ""))
            if key not in merged:
                merged[key] = {
                    "class": r["class"],
                    "subject": r["subject"],
                    "student": r["student"],
                    "teachers": [],
                    "marks_count": 0,
                    "min_marks_required": 0,
                    "kr_count": 0,
                    "kr_marks_count": 0,
                    "abs_n": 0,
                    "abs_b": 0,
                    "lessons_per_week": 0,
                    "_weight_sum": 0,
                    "_score_sum": 0,
                    "transfer": [],
                }
                order.append(key)

            agg = merged[key]

            t = r.get("teacher", "") or "Не указан"
            if t not in agg["teachers"]:
                agg["teachers"].append(t)

            agg["marks_count"] += r.get("marks_count", 0)
            agg["kr_count"] += r.get("kr_count", 0)
            agg["kr_marks_count"] += r.get("kr_marks_count", 0)
            agg["abs_n"] += r.get("abs_n", 0)
            agg["abs_b"] += r.get("abs_b", 0)
            agg["_weight_sum"] += r.get("_weight_sum", 0)
            agg["_score_sum"] += r.get("_score_sum", 0)
            agg["transfer"] += [x for x in r.get("transfer", [])
                                if x not in agg["transfer"]]
            if r.get("min_marks_required", 0) > agg["min_marks_required"]:
                agg["min_marks_required"] = r["min_marks_required"]
            if r.get("lessons_per_week", 0) > agg["lessons_per_week"]:
                agg["lessons_per_week"] = r["lessons_per_week"]

        final_rows = []
        for key in order:
            agg = merged[key]
            w_sum = agg["_weight_sum"]
            s_sum = agg["_score_sum"]
            avg = average2(s_sum, w_sum) if w_sum else 0.0
            final_rows.append({
                "class": agg["class"],
                "subject": agg["subject"],
                "student": agg["student"],
                "teacher": " / ".join(agg["teachers"]) or "Не указан",
                "marks_count": agg["marks_count"],
                "min_marks_required": agg["min_marks_required"],
                "avg_mark": avg,
                "avg_calc": (average_text(s_sum, w_sum) if w_sum else ""),
                "kr_count": agg["kr_count"],
                "kr_marks_count": agg["kr_marks_count"],
                "abs_n": agg["abs_n"],
                "abs_b": agg["abs_b"],
                "lessons_per_week": agg["lessons_per_week"],
                "transfer": agg["transfer"],
            })

        return final_rows

    def _finish_loading(self):
        self._is_loading = False
        self.stop_btn.setEnabled(False)
        self.progress_bar.setVisible(False)
        self._update_check_button()
        self.export_btn.setEnabled(bool(self.all_results))

    def _on_check_finished(self, count):
        self.all_results = self._merge_rows(self.all_results)
        for number, row in enumerate(self.all_results):
            row["_id"], row["selected"] = number, False

        self._finish_loading()
        self.apply_filter()
        self.append_to_status(
            f"✅ Проверка завершена. Строк: {len(self.all_results)}"
        )

    # ================================================================
    # Повторная проверка отмеченных строк
    # ================================================================
    @staticmethod
    def _row_key(row):
        return (row.get("class", ""), row.get("subject", ""),
                row.get("student", ""))

    def recheck_selected(self):
        if self._is_loading or not self.auth or not self._context:
            return
        selected = [r for r in self.all_results if r.get("selected")]
        if not selected:
            QMessageBox.warning(self, "Ошибка", "Не выбрано ни одной строки.")
            return
        context = self._context
        if str(context["year"]) != str(self.academic_year_id):
            QMessageBox.warning(
                self, "Ошибка",
                "Учебный год изменён. Запустите проверку классов заново.")
            return
        settings = load_project_settings()
        cur_path = settings.get("curriculum_file", "")
        if cur_path:
            self.curriculum_data = load_curriculum_from_file(cur_path)

        subjects = defaultdict(set)
        for row in selected:
            subjects[row["class"]].add(str(row["subject"]).strip())
        classes = [info for name, info in context["classes"].items()
                   if name in subjects]
        self._recheck_keys = {self._row_key(r) for r in selected}
        self._raw_rows = []

        self._is_loading = True
        self.check_btn.setEnabled(False)
        self.export_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self._update_selection_state()
        self.append_to_status(
            f"🔄 Перепроверка строк: {len(selected)}, классов: "
            f"{len(classes)}, период: {context['name']}")

        self.check_thread = OnlineCheckJournalsThread(
            self.auth, classes, context["start"], context["end"],
            self.curriculum_data, context["year"],
            only_subjects=dict(subjects),
        )
        self.check_thread.progress.connect(self._on_progress)
        self.check_thread.row_ready.connect(self._on_recheck_row)
        self.check_thread.finished.connect(self._on_recheck_finished)
        self.check_thread.error.connect(
            lambda e: QMessageBox.critical(self, "Ошибка", e)
        )
        self.check_thread.log.connect(self.append_to_status)
        self.check_thread.start()

    def _on_recheck_row(self, row):
        self._raw_rows.append(row)

    def _on_recheck_finished(self, count):
        thread = self.check_thread
        fresh = {self._row_key(r): r
                 for r in self._merge_rows(self._raw_rows)
                 if r["class"] in thread.completed}
        updated = changed = 0
        kept = []                       # строки, оставшиеся прежними
        for row in self.all_results:
            key = self._row_key(row)
            if key not in self._recheck_keys:
                continue
            new = fresh.get(key)
            if new is None:
                kept.append(", ".join(key))
                continue
            if any(row.get(f) != new.get(f) for f in self.COMPARED):
                changed += 1
            row.update(new)             # номер и галочка сохраняются
            updated += 1
        self._raw_rows = []

        self._finish_loading()
        scroll = self.results_table.verticalScrollBar()
        position = scroll.value()
        self.apply_filter()
        scroll.setValue(position)
        summary = (f"🔄 Перепроверено строк: {updated} из "
                   f"{len(self._recheck_keys)}, изменились: {changed}")
        self.append_to_status(summary)
        if kept:
            lines = list(thread.problems[:10])
            lines.append(f"Остались прежними ({len(kept)}):")
            lines += kept[:10]
            if len(kept) > 10:
                lines.append(f"… и ещё {len(kept) - 10}")
            QMessageBox.warning(self, "Перепроверка с замечаниями",
                                "\n".join(lines))
        elif thread.problems:
            self._show_incomplete(thread.problems)

    # ================================================================
    # Выбор строк
    # ================================================================
    def select_all(self):
        self._set_selected(self.all_results, True)

    def deselect_all(self):
        self._set_selected(self.all_results, False)

    def select_visible(self):
        self._set_selected(self.filtered_results, True)

    def _set_selected(self, rows, value):
        for row in rows:
            row["selected"] = value
        by_id = {r.get("_id"): r for r in self.all_results}
        table = self.results_table
        # список ячеек заранее: при сортировке по галочкам строки переезжают
        items = [table.item(i, self.COL_CHECK)
                 for i in range(table.rowCount())]
        table.blockSignals(True)
        for item in items:
            row = by_id.get(item.data(Qt.ItemDataRole.UserRole))
            if row is not None:
                item.setCheckState(self._check_state(row))
        table.blockSignals(False)
        self._update_selection_state()

    @staticmethod
    def _check_state(row):
        return (Qt.CheckState.Checked if row.get("selected")
                else Qt.CheckState.Unchecked)

    def _on_item_changed(self, item):
        if item.column() != self.COL_CHECK:
            return
        number = item.data(Qt.ItemDataRole.UserRole)
        for row in self.all_results:
            if number is not None and row.get("_id") == number:
                row["selected"] = item.checkState() == Qt.CheckState.Checked
                break
        self._update_selection_state()

    def _update_selection_state(self):
        selected = [r for r in self.all_results if r.get("selected")]
        visible = {r.get("_id") for r in self.filtered_results}
        hidden = sum(1 for r in selected if r.get("_id") not in visible)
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

    def stop_check(self):
        if self.check_thread and self.check_thread.isRunning():
            self.check_thread.stop()
            self.append_to_status("⏹ Остановка проверки...")

    # ================================================================
    # Фильтры
    # ================================================================
    def apply_filter(self):
        if not self.all_results:
            self.filtered_results = []
            self._update_table([])
            self._update_selection_state()
            return

        cls_f = self.filter_class.text().lower().strip()
        subj_f = self.filter_subject.text().lower().strip()
        stud_f = self.filter_student.text().lower().strip()
        teach_f = self.filter_teacher.text().lower().strip()
        only_problems = self.problems_only_cb.isChecked()
        acc_thr = self.filter_accumulation_spin.value()
        avg_thr = self.filter_avg_spin.value()

        result = []
        for r in self.all_results:
            if cls_f and cls_f not in str(r.get("class", "")).lower():
                continue
            if subj_f and subj_f not in str(r.get("subject", "")).lower():
                continue
            if stud_f and stud_f not in str(r.get("student", "")).lower():
                continue
            if teach_f and teach_f not in str(r.get("teacher", "")).lower():
                continue
            if only_problems:
                if not self._is_problem(r, acc_thr, avg_thr):
                    continue
            result.append(r)

        self.filtered_results = result
        self._update_table(result)
        self._update_selection_state()
        self.append_to_status(
            f"Показано: {len(result)} из {len(self.all_results)}"
        )

    @staticmethod
    def _is_problem(row, acc_thr, avg_thr):
        min_req = row.get("min_marks_required", 0)
        marks_count = row.get("marks_count", 0)
        avg = row.get("avg_mark", 0.0)

        if min_req > 0 and marks_count < min_req:
            return True
        if min_req > 0:
            percentage = marks_count / min_req * 100
            if percentage < acc_thr:
                return True
        if avg and avg < avg_thr:
            return True
        if marks_count == 0:
            return True
        return False

    def clear_filters(self):
        self.filter_class.clear()
        self.filter_subject.clear()
        self.filter_student.clear()
        self.filter_teacher.clear()
        self.problems_only_cb.setChecked(False)
        self.apply_filter()

    # ================================================================
    # Таблица
    # ================================================================
    def _update_table(self, rows):
        self.results_table.blockSignals(True)
        self.results_table.setSortingEnabled(False)
        self.results_table.setUpdatesEnabled(False)
        self.results_table.setRowCount(len(rows))

        red_bg = QColor(254, 202, 202)
        yellow_bg = QColor(254, 240, 138)
        green_bg = QColor(209, 250, 229)

        for i, r in enumerate(rows):
            marks_count = r.get("marks_count", 0)
            min_marks = r.get("min_marks_required", 0)
            avg = r.get("avg_mark", 0.0)

            values = [
                r.get("class", ""),
                r.get("subject", ""),
                r.get("student", ""),
                r.get("teacher", ""),
                str(marks_count),
                str(min_marks) if min_marks > 0 else "—",
                f"{avg:.2f}" if avg else "0.00",
                str(r.get("kr_count", 0)),
                str(r.get("kr_marks_count", 0)),
                str(r.get("abs_n", 0)),
                str(r.get("abs_b", 0)),
                "; ".join(r.get("transfer", [])),
            ]
            for j, v in enumerate(values):
                item = QTableWidgetItem(v)
                if 4 <= j <= 10:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                elif j == 11 and v:
                    item.setToolTip(v)
                self.results_table.setItem(i, j, item)

            check = QTableWidgetItem("")
            if "_id" in r:      # во время проверки строки ещё не выбираются
                check.setFlags(Qt.ItemFlag.ItemIsUserCheckable
                               | Qt.ItemFlag.ItemIsEnabled
                               | Qt.ItemFlag.ItemIsSelectable)
                # номер строки переезжает вместе с ней при сортировке
                check.setData(Qt.ItemDataRole.UserRole, r["_id"])
                check.setCheckState(self._check_state(r))
            self.results_table.setItem(i, self.COL_CHECK, check)

            if min_marks > 0:
                cell = self.results_table.item(i, 4)
                if marks_count < min_marks:
                    cell.setBackground(red_bg)
                elif marks_count < int(min_marks * 1.3):
                    cell.setBackground(yellow_bg)
                else:
                    cell.setBackground(green_bg)

            avg_cell = self.results_table.item(i, 6)
            if r.get("avg_calc"):
                avg_cell.setToolTip(r["avg_calc"])
            if avg and avg < current_rules().period[0]:
                avg_cell.setBackground(red_bg)
            elif avg and avg < 3.5:
                avg_cell.setBackground(yellow_bg)
            elif avg and avg >= 4.5:
                avg_cell.setBackground(green_bg)

        self.results_table.setUpdatesEnabled(True)
        self.results_table.setSortingEnabled(True)
        self.results_table.setColumnWidth(0, 70)
        self.results_table.setColumnWidth(1, 200)
        self.results_table.setColumnWidth(2, 220)
        self.results_table.setColumnWidth(3, 260)
        self.results_table.setColumnWidth(4, 110)
        self.results_table.setColumnWidth(5, 150)
        self.results_table.setColumnWidth(6, 110)
        self.results_table.setColumnWidth(7, 90)
        self.results_table.setColumnWidth(8, 110)
        self.results_table.setColumnWidth(9, 110)
        self.results_table.setColumnWidth(10, 110)
        self.results_table.setColumnWidth(11, 340)
        self.results_table.setColumnWidth(self.COL_CHECK, 36)
        self.results_table.blockSignals(False)

    # ================================================================
    # Экспорт
    # ================================================================
    def export_to_excel(self):
        rows = self.filtered_results or self.all_results
        if not rows:
            QMessageBox.warning(self, "Ошибка", "Нет данных для экспорта.")
            return
        _, _, period_name = self._get_period_dates()
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"Проверка_журналов_online_{period_name}_{timestamp}.xlsx"
        file_path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить отчёт", default_name, "Excel files (*.xlsx)"
        )
        if not file_path:
            return
        try:
            wb = Workbook()
            ws = wb.active
            ws.title = "Проверка журналов Online"
            headers = [
                "Класс", "Предмет", "Ученик", "Учитель",
                "Кол-во отметок", "Кол-во отметок для аттестации",
                "Средний балл", "Кол-во КР", "Отметок за КР",
                "Пропуски (н)", "Пропуски (б)",
                "Уроков в неделю", "Учтены из прежних групп",
            ]
            ws.append(headers)

            header_font = Font(bold=True, color="FFFFFF", size=11)
            header_fill = PatternFill(
                start_color="1D4ED8", end_color="1D4ED8", fill_type="solid"
            )
            header_align = Alignment(
                horizontal="center", vertical="center", wrap_text=True
            )
            for c in range(1, len(headers) + 1):
                cell = ws.cell(row=1, column=c)
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = header_align

            red_fill = PatternFill(
                start_color="FECACA", end_color="FECACA", fill_type="solid"
            )
            yellow_fill = PatternFill(
                start_color="FEF08A", end_color="FEF08A", fill_type="solid"
            )

            for r in rows:
                ws.append([
                    r.get("class", ""),
                    r.get("subject", ""),
                    r.get("student", ""),
                    r.get("teacher", ""),
                    r.get("marks_count", 0),
                    r.get("min_marks_required", 0) or "",
                    round(r.get("avg_mark", 0), 2),
                    r.get("kr_count", 0),
                    r.get("kr_marks_count", 0),
                    r.get("abs_n", 0),
                    r.get("abs_b", 0),
                    r.get("lessons_per_week", 0),
                    "; ".join(r.get("transfer", [])),
                ])
                row_idx = ws.max_row
                min_req = r.get("min_marks_required", 0)
                marks = r.get("marks_count", 0)
                if min_req > 0 and marks < min_req:
                    ws.cell(row=row_idx, column=5).fill = red_fill
                elif min_req > 0 and marks < int(min_req * 1.3):
                    ws.cell(row=row_idx, column=5).fill = yellow_fill
                avg = r.get("avg_mark", 0)
                if avg and avg < 3.5:
                    ws.cell(row=row_idx, column=7).fill = yellow_fill
                if avg and avg < current_rules().period[0]:
                    ws.cell(row=row_idx, column=7).fill = red_fill

            widths = {
                "A": 8, "B": 28, "C": 32, "D": 34,
                "E": 14, "F": 18, "G": 13, "H": 10,
                "I": 14, "J": 13, "K": 13, "L": 14, "M": 60,
            }
            for letter, w in widths.items():
                ws.column_dimensions[letter].width = w
            building_map.excel_add_column(ws)
            ws.auto_filter.ref = ws.dimensions
            ws.freeze_panes = "A2"

            wb.save(file_path)
            self.last_export_path = file_path
            self.append_to_status(f"💾 Отчёт сохранён: {file_path}")
            reply = QMessageBox.question(
                self, "Готово",
                f"Отчёт сохранён:\n{file_path}\n\nОткрыть файл?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                os.startfile(file_path)
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", f"Не удалось сохранить:\n{e}")

    # ================================================================
    # Статус
    # ================================================================
    def append_to_status(self, text):
        if hasattr(self, "status_label") and self.status_label:
            self.status_label.setText(str(text)[:200])
            QApplication.processEvents()