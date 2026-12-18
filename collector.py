# -*- coding: utf-8 -*-
from collections import defaultdict
from datetime import date, datetime, timedelta

from school_api import SchoolApi
from students_filter import active_students


class MarksDataCollector:
    """Класс для сбора данных об отметках"""

    def __init__(self, auth):
        self.auth = auth
        self.teacher_cache = {}         # {teacher_id: "Имя учителя"}
        self.group_teacher_cache = {}   # {group_id: "Имя учителя"}
        self.periods_cache = {}
        self.periods_mapping = {}
        self.lesson_plans_cache = {}    # {group_id: lessons_by_date}
        self.medical_cache = {}         # {student_id: {date: type}}
        self.class_level_cache = {}     # {class_unit_id: level}
        self.classes_note = ""          # что убрано из списка классов
        self.notes = []                 # сообщения о загрузке для журнала
        self._school = None

    @property
    def school(self):
        """Запросы к новой версии портала (school.mos.ru)."""
        if self._school is None:
            self._school = SchoolApi(self.auth)
        return self._school

    def _note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def take_notes(self):
        notes, self.notes = self.notes, []
        return notes

    # ================================================================
    # ПЕРИОДЫ АТТЕСТАЦИИ
    # ================================================================
    def _load_and_map_periods(self):
        """
        Загружает расписание периодов и создаёт маппинг ID -> номер триместра.
        Использует фиксированные ID для надёжности.
        """
        if self.periods_mapping:
            return self.periods_mapping

        try:
            # Фиксированные ID триместров
            self.periods_mapping = {
                83558: 1,  # Триместр 1
                83559: 2,  # Триместр 2
                83560: 3,  # Триместр 3
            }

            data = self.auth.fetch(
                "core/api/attestation_periods_schedules",
                params={
                    'school_id': self.auth.sid,
                    'academic_year_id': self.auth.aid,
                }
            )

            if data and len(data) > 0:
                schedule = data[0]
                all_periods = schedule.get('periods', [])

                for period in all_periods:
                    period_id = period.get('id')
                    if period_id in self.periods_mapping:
                        trimester_num = self.periods_mapping[period_id]
                        self.periods_cache[period_id] = {
                            'id': period_id,
                            'name': period.get('name'),
                            'begin_date': period.get('begin_date'),
                            'end_date': period.get('end_date'),
                            'trimester': trimester_num,
                        }

            return self.periods_mapping

        except Exception:
            self.periods_mapping = {
                83558: 1,
                83559: 2,
                83560: 3,
            }
            return self.periods_mapping

    def get_attestation_periods(self):
        """Возвращает кэшированные периоды аттестации."""
        if not self.periods_cache:
            self._load_and_map_periods()
        return self.periods_cache

    # ================================================================
    # КТП (планы уроков)
    # ================================================================
    def get_lesson_plans(self, group_id):
        """
        Даты уроков группы: из расписания school.mos.ru, при отказе — из
        /jersey/api/calendar_plans старого портала.
        Возвращает словарь {date_key: количество_уроков}
        """
        try:
            if group_id in self.lesson_plans_cache:
                return self.lesson_plans_cache[group_id]

            lessons_by_date = self._schedule_dates(group_id)
            if lessons_by_date:
                self.lesson_plans_cache[group_id] = lessons_by_date
                return lessons_by_date
            self._note("даты уроков взяты со старого портала")

            params = {
                'group_id': group_id,
                'pid': self.auth.pid,
            }

            data = self.auth.fetch(
                "https://dnevnik.mos.ru/jersey/api/calendar_plans",
                params=params,
            )

            lessons_by_date = defaultdict(int)

            if not data or len(data) == 0:
                self.lesson_plans_cache[group_id] = lessons_by_date
                return lessons_by_date

            for plan in data:
                lessons = plan.get('lessons', [])
                for lesson in lessons:
                    date_array = lesson.get('date')
                    if date_array and len(date_array) == 3:
                        year, month, day = date_array
                        date_key = f"{day:02d}.{month:02d}.{year}"
                        lessons_by_date[date_key] += 1

            self.lesson_plans_cache[group_id] = lessons_by_date
            return lessons_by_date

        except Exception as e:
            print(f"Ошибка получения КТП: {e}")
            return defaultdict(int)

    def _year_bounds(self):
        """Первый и последний день выбранного учебного года."""
        from final_results import year_start
        y1 = year_start(getattr(self.auth, "aid", None))
        return date(y1, 9, 1), date(y1 + 1, 8, 31)

    def _schedule_dates(self, group_id):
        """{дата: число уроков} по расписанию; пусто, если не получено."""
        from collector_illness import lesson_of
        first, last = self._year_bounds()
        slots = defaultdict(set)
        for item in self.school.schedule(group_id, first, last) or []:
            other = item.get("group_id") if isinstance(item, dict) else None
            if other is not None and str(other) != str(group_id):
                continue
            lesson = lesson_of(item)
            if lesson and first <= lesson["date"] <= last:
                slots[lesson["date"]].add(lesson["slot"])
        result = defaultdict(int)
        for day, found in slots.items():
            result[day.strftime("%d.%m.%Y")] = len(found)
        return result

    # ================================================================
    # МЕДИЦИНСКИЕ РЕКОМЕНДАЦИИ (болезни)
    # ================================================================
    def get_medical_recommendations(self, student_ids, start_date=None, end_date=None):
        """
        Получение медицинских рекомендаций (болезни) для списка учеников.
        Возвращает словарь {student_id: {date: type}}
        """
        try:
            if not student_ids:
                return {}

            now = datetime.now()
            if now.month >= 9:
                start = f"{now.year}-09-01"
                end = f"{now.year + 1}-08-31"
            else:
                start = f"{now.year - 1}-09-01"
                end = f"{now.year}-08-31"

            if start_date:
                start = start_date
            if end_date:
                end = end_date

            all_recommendations = {}

            for i in range(0, len(student_ids), 50):
                batch_ids = student_ids[i:i + 50]
                ids_param = ','.join(str(pid) for pid in batch_ids)

                params = {
                    'start_date': start,
                    'end_date': end,
                    'pid': self.auth.pid,
                    'student_profile_ids': ids_param,
                    'per_page': 1000,
                    'page': 1,
                }

                page = 1
                while True:
                    params['page'] = page
                    data = self.auth.fetch(
                        "https://dnevnik.mos.ru/core/api/emias_medical_recommendations",
                        params=params,
                    )

                    if not data:
                        break

                    for rec in data:
                        student_id = rec.get('student_profile_id')
                        rec_date = rec.get('date')
                        rec_type = rec.get('type')

                        if student_id and rec_date:
                            if student_id not in all_recommendations:
                                all_recommendations[student_id] = {}
                            all_recommendations[student_id][rec_date] = rec_type

                    if len(data) < 1000:
                        break
                    page += 1

            return all_recommendations

        except Exception as e:
            print(f"Ошибка получения медицинских рекомендаций: {e}")
            return {}

    # ================================================================
    # КЛАССЫ
    # ================================================================
    # Краткие обозначения корпусов: (часть названия/адреса, код)
    BUILDING_CODES = (
        ("лихач", "ЗИЛ"), ("зил", "ЗИЛ"),
        ("домодедов", "ДМД"),
        ("захаров", "ИНЖ"),
        ("совхоз", "ИНЖ"), ("ленин", "ИНЖ"),
        ("елецк", "ЕЛ"),
    )

    @classmethod
    def building_code(cls, text):
        t = str(text or "").lower()
        for part, code in cls.BUILDING_CODES:
            if part in t:
                return code
        return ""

    def _get_building_names(self):
        """{building_id: «название адрес»} — если портал отдаёт справочник."""
        cached = self.__dict__.get("_building_names")
        if cached is not None:
            return cached
        names = {}
        for ep in ("core/api/buildings", "core/api/schools/buildings"):
            try:
                data = self.auth.fetch(ep, params={"pid": self.auth.pid})
            except Exception:
                data = None
            if isinstance(data, dict):
                data = data.get("items") or data.get("data") or []
            if isinstance(data, list) and data:
                for b in data:
                    if not isinstance(b, dict):
                        continue
                    txt = " ".join(str(b.get(k) or "") for k in
                                   ("name", "short_name", "address",
                                    "full_name", "title"))
                    if b.get("id") is not None:
                        names[b.get("id")] = txt.strip()
                break
        self._building_names = names
        return names

    @staticmethod
    def _is_ndo_class(cl, class_name=""):
        """Класс надомного обучения (НДО)?

        Портал отдаёт такие классы при with_home_based=true. Признак
        ищем в любом булевом поле с «home»/«ndo» в названии
        (home_based, is_home_based, is_ndo …), а также по «НДО» в названии.
        """
        try:
            for k, v in cl.items():
                kl = str(k).lower()
                if ("home" in kl or "ndo" in kl) and v is True:
                    return True
        except Exception:
            pass
        return "НДО" in str(class_name or cl.get("name", "")).upper()

    @staticmethod
    def _class_building_text(cl):
        """Текст про корпус из самого class_unit (если он там есть)."""
        parts = []
        for k, v in cl.items():
            kl = str(k).lower()
            if "building" in kl or "address" in kl or "корпус" in kl:
                if isinstance(v, dict):
                    parts.append(" ".join(str(x) for x in v.values()
                                          if isinstance(x, (str, int))))
                elif isinstance(v, str):
                    parts.append(v)
        return " ".join(parts).strip()

    def _own_year(self, data):
        """(записи выбранного учебного года, сколько чужих отброшено)."""
        aid = str(getattr(self.auth, "aid", "") or "")
        own = [c for c in data
               if not aid or str(c.get("academic_year_id") or aid) == aid]
        if not own:             # поле значит что-то другое — не отбираем
            return data, 0
        return own, len(data) - len(own)

    @staticmethod
    def _unique_classes(classes):
        """
        Убирает повторы одной записи и пустые двойники: класс без учеников,
        рядом с которым есть одноимённый с учениками (в том же корпусе).
        Возвращает (классы, повторов, пустых двойников).
        """
        by_id, repeated = {}, 0
        for c in classes:
            key = c["id"] if c["id"] is not None else object()
            if key in by_id:
                repeated += 1
            else:
                by_id[key] = c
        same = defaultdict(list)
        for c in by_id.values():
            same[(c["name"].strip(), c["level"], c["is_ndo"])].append(c)

        def twin(a, b):
            return (a["building_id"] is None or b["building_id"] is None
                    or a["building_id"] == b["building_id"])

        result, empty = [], 0
        for c in by_id.values():
            others = same[(c["name"].strip(), c["level"], c["is_ndo"])]
            if not c["student_count"] and any(
                    o["student_count"] and twin(c, o) for o in others):
                empty += 1
            else:
                result.append(c)
        return result, repeated, empty

    @staticmethod
    def _classes_report(classes, other_year, repeated, empty):
        parts = []
        if other_year:
            parts.append(f"другого учебного года — {other_year}")
        if repeated:
            parts.append(f"повторов — {repeated}")
        if empty:
            parts.append(f"пустых двойников — {empty}")
        text = "Убрано лишних записей: " + ", ".join(parts) if parts else ""
        count = defaultdict(list)
        for c in classes:
            count[(c["name"], c["is_ndo"])].append(c)
        left = [f"{name} (ID {', '.join(str(c['id']) for c in found)})"
                for (name, _), found in count.items() if len(found) > 1]
        if left:
            text += (". " if text else "") + (
                "Портал отдаёт одноимённые классы, оставлены все: "
                + "; ".join(left[:10]))
        return text

    def get_classes(self, remember_buildings=True):
        """Получение списка всех классов школы (только 1-11 классы)"""
        try:
            data = self.school.class_units()
            if not data:                 # новый портал не ответил
                data = self.auth.fetch(
                    "core/api/class_units",
                    params={
                        'with_home_based': 'true',
                        'academic_year_id': self.auth.aid,
                    }
                )
                if data:
                    self._note("список классов взят со старого портала")

            if not data:
                return []

            data, other_year = self._own_year(data)
            classes = []
            for cl in data:
                class_name = cl.get("name", "").upper()
                class_level = cl.get("class_level_id", 0)

                if not class_level or class_level < 1 or class_level > 11:
                    continue

                classes.append({
                    "id": cl.get("id"),
                    "name": class_name,
                    "level": class_level,
                    "student_count": cl.get("student_count", 0),
                    "is_ndo": self._is_ndo_class(cl, class_name),
                    "building_id": cl.get("building_id"),
                    "building": self._class_building_text(cl),
                })
            classes, repeated, empty = self._unique_classes(classes)
            self.classes_note = self._classes_report(
                classes, other_year, repeated, empty)

            need_dict = any(not c["building"] and c["building_id"] is not None
                            for c in classes)
            names = self._get_building_names() if need_dict else {}
            for c in classes:
                txt = c["building"] or names.get(c["building_id"], "")
                if txt and not c["building"]:
                    c["building"] = txt
                c["building_code"] = self.building_code(txt)
            if remember_buildings:     # запоминаем «класс → корпус»
                try:
                    import building_map
                    building_map.update_from_classes(classes)
                except Exception:
                    pass
            return classes

        except Exception:
            return []

    # ================================================================
    # ГРУППЫ КЛАССА + УЧИТЕЛЯ
    # ================================================================
    def get_groups_for_class(self, class_id):
        """
        Получение групп (предметов) для класса.
        Сохраняет информацию об учителях для каждой группы.

        Сначала пробуем school.mos.ru API, при неудаче — /jersey/api/groups.
        После получения списка групп — дополнительно запрашиваем учителей
        через /jersey/api/groups с with_teacher_loads=true и заполняем кэш.
        """
        data = None
        try:
            # 1. Пробуем новый эндпоинт
            params = {
                'academic_year_id': self.auth.aid,
                'class_unit_ids': class_id,
                'with_teacher_loads': 'true',
                'with_lessons_only': 'false',
                'with_periods_schedule_id': 'true',
            }
            data = self.auth.fetch(
                "https://school.mos.ru/api/ej/plan/teacher/v1/groups",
                params=params,
            )
        except Exception:
            data = None

        # 2. Fallback: /jersey/api/groups
        if not data:
            try:
                data = self.auth.fetch_paginated(
                    "jersey/api/groups",
                    params={
                        'class_unit_id': class_id,
                        'academic_year_id': self.auth.aid,
                        'with_lessons_only': 'false',
                        'with_teacher_loads': 'true',
                        'with_periods_schedule_id': 'true',
                    }
                ) or []
            except Exception:
                data = []

        if not data:
            return []

        # 3. Обогащаем информацией об учителях
        try:
            # Сначала пробуем вытащить teachers из ответа нового API
            for group in data:
                group_id = group.get('id')
                teachers_data = group.get('teachers') or []
                if teachers_data and group_id:
                    t = teachers_data[0]
                    full_name = (t.get('full_name') or '').strip()
                    if not full_name:
                        last = t.get('last_name', '')
                        first = t.get('first_name', '')
                        middle = t.get('middle_name', '')
                        parts = [p for p in (last, first, middle) if p]
                        full_name = ' '.join(parts).strip()
                    if full_name:
                        full_name = ' '.join(full_name.split())
                        self.group_teacher_cache[str(group_id)] = full_name
                        teacher_id = t.get('id')
                        if teacher_id:
                            self.teacher_cache[str(teacher_id)] = full_name

            # Старый портал (/jersey/api/groups) спрашиваем только про
            # группы, учитель которых так и остался неизвестен
            group_ids = [g.get('id') for g in data if g.get('id')
                         and str(g.get('id')) not in self.group_teacher_cache]
            if group_ids:
                self._fetch_teachers_for_groups(group_ids)
        except Exception as e:
            print(f"[get_groups_for_class] teacher enrich: {e}")

        return data

    def _fetch_teachers_for_groups(self, group_ids):
        """
        Запрашивает /jersey/api/groups?group_ids=...&with_teacher_loads=true
        и сохраняет ФИО учителей в self.group_teacher_cache и self.teacher_cache.
        """
        if not group_ids:
            return
        try:
            ids_param = ",".join(str(gid) for gid in group_ids)
            params = {
                'academic_year_id': self.auth.aid,
                'group_ids': ids_param,
                'pid': self.auth.pid,
                'with_periods_schedule_id': 'true',
                'with_teacher_loads': 'true',
            }
            resp = self.auth.fetch(
                "https://dnevnik.mos.ru/jersey/api/groups",
                params=params,
            ) or []

            if not isinstance(resp, list):
                return

            for group in resp:
                group_id = group.get('id')
                teachers = group.get('teachers') or []
                if not teachers:
                    continue

                t = teachers[0]
                full_name = (t.get('full_name') or '').strip()
                if not full_name:
                    last = t.get('last_name', '')
                    first = t.get('first_name', '')
                    middle = t.get('middle_name', '')
                    parts = [p for p in (last, first, middle) if p]
                    full_name = ' '.join(parts).strip()
                if not full_name:
                    continue
                full_name = ' '.join(full_name.split())

                if group_id:
                    self.group_teacher_cache[str(group_id)] = full_name
                teacher_id = t.get('id')
                if teacher_id:
                    self.teacher_cache[str(teacher_id)] = full_name
        except Exception as e:
            print(f"[_fetch_teachers_for_groups] {e}")

    # ================================================================
    # УЧЕНИКИ ГРУППЫ
    # ================================================================
    def get_students_for_group(self, group_id, class_id, subject_id=None):
        """Получение списка учеников для группы с итоговыми отметками и ГПА"""
        try:
            if class_id not in self.class_level_cache:
                class_data = self.auth.fetch(
                    "core/api/class_units",
                    params={'ids': class_id},
                )
                if class_data and len(class_data) > 0:
                    self.class_level_cache[class_id] = class_data[0].get(
                        'class_level_id', 0
                    )
                else:
                    self.class_level_cache[class_id] = 0

            data = self.school.students(class_id, group_id)
            if data is None:
                data = self.auth.fetch(
                    "core/api/student_profiles",
                    params={
                        'academic_year_id': self.auth.aid,
                        'class_unit_ids': class_id,
                        'group_ids': group_id,
                        'per_page': 1000,
                        'pid': self.auth.pid,
                        'with_archived_groups': 'true',
                        'with_final_marks': 'true',
                        'with_groups': 'true',
                        'with_home_based': 'true',
                    }
                )
                if data is None:
                    self._note(f"ученики группы {group_id} не загружены")
                    return []
                self._note("ученики взяты со старого портала")
            data = active_students(data)      # без выбывших

            # отметки других предметов не берём, если предмет различим
            by_subject = subject_id is not None and any(
                m.get('subject_id') == subject_id
                for s in data for m in s.get('final_marks') or [])
            from final_results import parse_final_value

            for student in data:
                student_class_level = self.class_level_cache.get(class_id, 0)

                if student_class_level in [5, 6, 7, 8, 9]:
                    PERIOD_MAPPING = {
                        83558: 'Т1',
                        83559: 'Т2',
                        83560: 'Т3',
                        110577: 'Т1',      # 2026/2027
                    }
                else:
                    PERIOD_MAPPING = {
                        83561: 'П1',
                        83562: 'П2',
                    }

                final_marks_by_period = {}
                gpa_mark = ''
                attestation_mark = ''

                for mark in student.get('final_marks') or []:
                    if by_subject and mark.get('subject_id') not in (
                            None, subject_id):
                        continue
                    period_id = mark.get('attestation_period_id')
                    mark_type = mark.get('mark_type', '')
                    mark_value = parse_final_value(mark)
                    if mark_value is None:
                        continue

                    if mark_type == 'intermediate_attestation':
                        gpa_mark = mark_value
                        continue

                    if mark_type in ['attestation', 'final', 'final_attestation']:
                        attestation_mark = mark_value
                        continue

                    if period_id and period_id in PERIOD_MAPPING:
                        period_name = PERIOD_MAPPING[period_id]
                        final_marks_by_period[period_name] = mark_value

                    if mark.get('is_year_mark'):
                        final_marks_by_period['Год'] = mark_value

                student['final_marks_by_period'] = final_marks_by_period
                student['gpa_mark'] = gpa_mark
                student['attestation_mark'] = attestation_mark

            return data

        except Exception as e:
            print(f"Ошибка получения учеников: {e}")
            return []

    # ================================================================
    # УЧЕНИКИ КЛАССА
    # ================================================================
    def get_students_for_class(self, class_id):
        """Все обучающиеся класса (по всем подгруппам), без выбывших."""
        try:
            data = self.school.class_students(class_id)
            if data is None:
                data = self.auth.fetch(
                    "core/api/student_profiles",
                    params={
                        'academic_year_id': self.auth.aid,
                        'class_unit_ids': class_id,
                        'per_page': 1000,
                        'pid': self.auth.pid,
                        'with_home_based': 'true',
                    }
                ) or []
            return active_students(data)
        except Exception as e:
            print(f"Ошибка получения учеников класса: {e}")
            return []

    def _old_attendances(self, group_id, class_level, first, last):
        """Пропуски со старого портала, все страницы; None при сбое."""
        result, seen = [], set()
        for page in range(1, 300):
            params = {
                'academic_year_id': self.auth.aid,
                'group_ids': group_id,
                'start_at': first.strftime("%d.%m.%Y"),
                'stop_at': last.strftime("%d.%m.%Y"),
                'page': page,
                'per_page': 50,
                'pid': self.auth.pid,
            }
            if class_level:
                params['class_level_id'] = class_level
            data = self.auth.fetch("core/api/attendances", params=params)
            if isinstance(data, dict):
                data = data.get('items')
            if data is None:
                return None
            new = [r for r in data if r.get('id') is None
                   or r.get('id') not in seen]
            if not new:
                break
            seen.update(r.get('id') for r in new)
            result.extend(new)
        return result

    # ================================================================
    # ОТМЕТКИ + ПРОПУСКИ ГРУППЫ
    # ================================================================
    def get_marks_for_group(self, group_id, class_level=None):
        """
        Получение всех отметок и пропусков для группы за выбранный учебный год:
        с school.mos.ru, при отказе — со старого портала.
        Сохраняет все отметки за одну дату (через запятую в одной ячейке).
        Формат ячейки: "н,б,5(1),4(2К)".
        Возвращает None, если отметки не отдал ни один из порталов.
        """
        try:
            from final_results import fetch_marks
            first, last = self._year_bounds()

            # 1. ОТМЕТКИ
            marks = self.school.marks([group_id], class_level, first.year)
            if marks is None:
                marks = fetch_marks(self.auth, [group_id], first.year)
                if marks is None:
                    return None
                self._note("отметки взяты со старого портала")
            all_records = [dict(m, record_type='mark') for m in marks
                           if not m.get('deleted_by')]

            # 2. ПРОПУСКИ
            absences = None
            if class_level:
                absences = self.school.attendances(
                    group_id, class_level, first, last)
            if absences is None:
                absences = self._old_attendances(
                    group_id, class_level, first, last)
                if absences is None:
                    self._note(f"пропуски группы {group_id} не загружены — "
                               f"в файле их нет")
                else:
                    self._note("пропуски взяты со старого портала")
            for record in absences or []:
                student_id = (
                    record.get('student_profile_id')
                    or record.get('student_id')
                )
                if student_id and record.get('date'):
                    all_records.append(dict(
                        record, record_type='absence', name='н', weight=0,
                        student_profile_id=student_id))

            # 3. ГРУППИРУЕМ ПО УЧЕНИКУ И ДАТЕ
            grouped_by_student_date = defaultdict(list)

            for record in all_records:
                student_id = record.get('student_profile_id')
                date = record.get('date')

                if student_id is not None and date:
                    student_id_str = str(student_id)
                    key = f"{student_id_str}_{date}"
                    grouped_by_student_date[key].append(record)

            # 4. ФОРМИРУЕМ ИТОГОВЫЕ ЗАПИСИ
            final_marks = []

            for key, records in grouped_by_student_date.items():
                if not records:
                    continue

                parts = key.split('_', 1)
                if len(parts) != 2:
                    continue

                student_id_str, date = parts

                mark_values = []
                has_absence = False
                has_sickness = False
                is_control = False
                teacher_id = None
                absence_types = set()

                for record in records:
                    record_type = record.get('record_type', 'mark')
                    teacher_id = teacher_id or record.get('teacher_id')

                    if record_type == 'absence':
                        absence_type = record.get('name', 'н')
                        if absence_type == 'н':
                            absence_types.add('н')
                            has_absence = True
                        elif absence_type == 'б':
                            absence_types.add('б')
                            has_sickness = True
                            has_absence = True
                    else:
                        val = (
                            record.get('name')
                            or record.get('value')
                            or record.get('mark')
                        )
                        if val is not None:
                            mark_value = str(val)
                        else:
                            continue

                        weight = (
                            record.get('weight')
                            or record.get('coefficient')
                            or 1
                        )
                        try:
                            weight = int(weight)
                        except Exception:
                            weight = 1

                        mark_type = record.get('type', '')
                        work_type = record.get('work_type', '')
                        comment = record.get('comment', '')

                        is_control = is_control or (
                            'контрольн' in str(mark_type).lower()
                            or 'контрольн' in str(work_type).lower()
                            or 'контрольн' in str(comment).lower()
                        )

                        mark_values.append({
                            'value': mark_value,
                            'weight': weight,
                        })

                cell_text_parts = []

                if 'н' in absence_types:
                    cell_text_parts.append('н')
                if 'б' in absence_types:
                    cell_text_parts.append('б')

                for mv in mark_values:
                    if is_control:
                        cell_text_parts.append(
                            f"{mv['value']}({mv['weight']}К)"
                        )
                    else:
                        cell_text_parts.append(
                            f"{mv['value']}({mv['weight']})"
                        )

                cell_text = ','.join(cell_text_parts) if cell_text_parts else ''

                new_record = {
                    'student_profile_id': (
                        int(student_id_str)
                        if student_id_str.isdigit()
                        else student_id_str
                    ),
                    'date': date,
                    'cell_text': cell_text,
                    'has_absence': has_absence,
                    'has_sickness': has_sickness,
                    'teacher_id': teacher_id,
                }

                final_marks.append(new_record)

            return final_marks

        except Exception as e:
            print(f"Ошибка в get_marks_for_group: {e}")
            return []

    # ================================================================
    # УЧИТЕЛЯ
    # ================================================================
    def get_teacher_name(self, teacher_id=None, group_id=None):
        """
        Получение имени учителя по ID учителя или ID группы.
        Приоритет:
            1) кэш групп (group_id),
            2) кэш учителей (teacher_id),
            3) /core/api/teacher_profiles,
            4) /jersey/api/groups (fallback с with_teacher_loads=true).
        """
        # 1. По group_id
        if group_id:
            group_id_str = str(group_id)
            if group_id_str in self.group_teacher_cache:
                teacher_name = self.group_teacher_cache[group_id_str]
                if teacher_id and str(teacher_id) not in self.teacher_cache:
                    self.teacher_cache[str(teacher_id)] = teacher_name
                return teacher_name

        # 2. По teacher_id
        if teacher_id:
            teacher_id_str = str(teacher_id)
            if teacher_id_str in self.teacher_cache:
                return self.teacher_cache[teacher_id_str]

            # 3. Через /core/api/teacher_profiles
            try:
                params = {
                    'ids': teacher_id,
                    'pid': self.auth.pid,
                }
                if hasattr(self.auth, 'aid') and self.auth.aid:
                    params['academic_year_id'] = self.auth.aid

                data = self.auth.fetch("core/api/teacher_profiles", params)

                if data and len(data) > 0:
                    teacher_data = data[0]

                    name = (
                        teacher_data.get('short_name')
                        or teacher_data.get('name')
                        or teacher_data.get('full_name')
                        or teacher_data.get('display_name')
                    )

                    if not name:
                        last_name = teacher_data.get('last_name', '')
                        first_name = teacher_data.get('first_name', '')
                        middle_name = teacher_data.get('middle_name', '')
                        name_parts = [
                            p for p in (last_name, first_name, middle_name) if p
                        ]
                        name = ' '.join(name_parts).strip()

                    if name:
                        name = ' '.join(name.split())
                        self.teacher_cache[teacher_id_str] = name
                        return name

            except Exception:
                pass

        # 4. Fallback: /jersey/api/groups с with_teacher_loads=true
        if group_id:
            try:
                data = self.auth.fetch(
                    "https://dnevnik.mos.ru/jersey/api/groups",
                    {
                        'academic_year_id': self.auth.aid,
                        'group_ids': str(group_id),
                        'pid': self.auth.pid,
                        'with_teacher_loads': 'true',
                        'with_periods_schedule_id': 'true',
                    }
                ) or []

                if isinstance(data, list) and data:
                    group = data[0]
                    teachers = group.get('teachers') or []
                    if teachers:
                        t = teachers[0]
                        name = (t.get('full_name') or '').strip()
                        if not name:
                            last = t.get('last_name', '')
                            first = t.get('first_name', '')
                            middle = t.get('middle_name', '')
                            parts = [p for p in (last, first, middle) if p]
                            name = ' '.join(parts).strip()
                        if name:
                            name = ' '.join(name.split())
                            self.group_teacher_cache[str(group_id)] = name
                            tid = t.get('id')
                            if tid:
                                self.teacher_cache[str(tid)] = name
                            return name
            except Exception as e:
                print(f"[get_teacher_name fallback] {e}")

        return "Не указан"