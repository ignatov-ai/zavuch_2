# -*- coding: utf-8 -*-
"""
Коллектор для проверки КТП в основном расписании (ОЧ+ФЧ).
Использует API dnevnik.mos.ru.

Загрузка групп:
  1) /jersey/api/groups по параллелям 1-11;
  2) если так ничего не получили — по каждому классу
     (/core/api/class_units → /jersey/api/groups?class_unit_id=…),
     как в проверке журналов.

Проверка КТП группы:
  1) /jersey/api/schedule_items — считаем уроки с названием темы;
  2) если в расписании названий нет — смотрим календарный план группы
     (/jersey/api/lesson_plans: модули → темы → уроки).
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

from group_info import attach_teachers
from school_api import SchoolApi


class KTPMainCollector:
    """Сбор данных о КТП основного расписания (ОЧ+ФЧ)."""

    # Поля schedule_item, где может лежать название урока из КТП
    LESSON_NAME_KEYS = (
        "course_lesson_name", "lesson_name", "course_calendar_lesson_name",
        "topic_name", "lesson_topic", "course_lesson_topic", "topic",
    )
    LESSON_DICT_KEYS = (
        "course_lesson", "lesson", "course_calendar_lesson", "lesson_info",
        "course_calendar_info", "course_calendar",
    )

    def __init__(self, auth):
        self.auth = auth
        self.groups_cache = None
        self.ktp_cache = {}   # {key: (has_ktp, lessons_with_names, total)}
        self.log_callback = None
        self._diag_done = False
        self._school = None
        self.old_portal = set()     # что пришлось взять со старого портала

    @property
    def school(self):
        if self._school is None:
            self._school = SchoolApi(self.auth)
        return self._school

    def _log(self, text):
        if self.log_callback:
            self.log_callback(text)
        else:
            print(text)

    @staticmethod
    def _extract_list(result):
        """Список из разных форматов ответа."""
        if isinstance(result, list):
            return result
        if isinstance(result, dict):
            for key in ("data", "results", "items", "groups"):
                if key in result and isinstance(result[key], list):
                    return result[key]
        return []

    def _fetch_list(self, url, params, per_page=1000, max_pages=200):
        """
        Все страницы списка. Сервер может отдавать меньше per_page записей
        на страницу (например, не больше 50), поэтому конец определяем по
        короткой (<50) или пустой странице либо по отсутствию новых записей.
        """
        out, seen = [], set()
        for page in range(1, max_pages + 1):
            p = dict(params)
            p["page"] = page
            p["per_page"] = per_page
            data = self.auth.fetch(url, params=p)
            items = self._extract_list(data) if data is not None else []
            if not items:
                break
            new = []
            for it in items:
                key = it.get("id") if isinstance(it, dict) else None
                if key is None:
                    key = repr(it)
                if key in seen:
                    continue
                seen.add(key)
                new.append(it)
            if not new:
                break
            out.extend(new)
            if len(items) < 50:
                break
        return out

    # ------------------------------------------------------------
    # Группы
    # ------------------------------------------------------------
    def _decorate(self, group, level):
        subject_name = group.get("subject_name", "") or ""
        group["_class_level"] = level
        group["activity_name"] = subject_name
        group["activity_short_name"] = group.get("short_name", "")
        cu_name = group.get("class_unit_name")
        group["class_unit_names"] = [cu_name] if cu_name else []
        return group

    def _skip(self, group, level):
        """Для 7-11 «Математика» в ЭЖД заменена алгеброй/геометрией."""
        subject = (group.get("subject_name", "") or "").strip().lower()
        if 7 <= level <= 11 and subject == "математика":
            self._log(f"[KTP-MAIN]   ⏭️ Пропуск: {group.get('name', '')} "
                      f"(Математика {level} кл.)")
            return True
        return False

    def _groups_by_level(self):
        """Группы по параллелям: school.mos.ru, а для параллели, которую он
        не отдал, — старый портал (только для неё)."""
        units = self.school.class_units()
        by_level = {}
        for unit in units or []:
            level = unit.get("class_level_id")
            if isinstance(level, int) and 1 <= level <= 11:
                by_level.setdefault(level, []).append(unit.get("id"))
        if not by_level:
            self.old_portal.add("группы")
            self._log("[KTP-MAIN] ⚠️ school.mos.ru классы не отдал — "
                      "группы берём со старого портала")
        groups = []
        for level in range(1, 12):
            self._log(f"[KTP-MAIN] Загрузка групп для параллели {level}...")
            items = None
            if level in by_level:
                items = self.school.level_groups(level, by_level[level])
                if items is None:
                    self._log(
                        f"[KTP-MAIN] ⚠️ Параллель {level}: school.mos.ru не "
                        f"отдал группы ({self.school.errors.get('группы', '?')})"
                        " — берём со старого портала")
            elif by_level:
                continue                      # в этой параллели нет классов
            if items is None:
                self.old_portal.add(f"группы {level} кл.")
                items = self._fetch_list(
                    "https://dnevnik.mos.ru/jersey/api/groups",
                    {
                        "academic_year_id": self.auth.aid,
                        "class_level_id": level,
                        "pid": self.auth.pid,
                        "with_lessons_only": "false",
                    },
                )
            self._log(f"[KTP-MAIN] Параллель {level}: {len(items)} групп")
            for g in items:
                if isinstance(g, dict) and not self._skip(g, level):
                    groups.append(self._decorate(g, level))
        return groups

    def _groups_by_class(self):
        self._log("[KTP-MAIN] Пробую загрузку по классам...")
        units = self._fetch_list(
            "core/api/class_units",
            {"academic_year_id": self.auth.aid, "pid": self.auth.pid},
            per_page=500,
        )
        groups = []
        for cu in units:
            if not isinstance(cu, dict):
                continue
            level = cu.get("class_level_id") or 0
            if not (1 <= level <= 11):
                continue
            items = self._fetch_list(
                "jersey/api/groups",
                {
                    "academic_year_id": self.auth.aid,
                    "class_unit_id": cu.get("id"),
                    "with_lessons_only": "false",
                    "pid": self.auth.pid,
                },
            )
            for g in items:
                if not isinstance(g, dict) or self._skip(g, level):
                    continue
                g.setdefault("class_unit_id", cu.get("id"))
                g.setdefault("class_unit_name",
                             (cu.get("name") or "").upper())
                groups.append(self._decorate(g, level))
        return groups

    def get_all_groups(self):
        """Все группы основного расписания (без дублей по id)."""
        if self.groups_cache is not None:
            return self.groups_cache

        groups = self._groups_by_level()
        if not groups:
            groups = self._groups_by_class()

        seen, unique = set(), []
        for g in groups:
            gid = g.get("id")
            if gid in seen:
                continue
            seen.add(gid)
            unique.append(g)
        self._log(f"[KTP-MAIN] ✅ Всего групп: {len(unique)}")
        self._load_teachers(unique)
        self.groups_cache = unique
        return unique

    # ------------------------------------------------------------
    # Учителя
    # ------------------------------------------------------------
    def _load_teachers(self, groups):
        """
        Заполняет group['teacher_name']. Если в списке групп учителей нет,
        запрашивает их порциями через /jersey/api/groups с нагрузкой.
        """
        try:
            by_id = {g.get("id"): g for g in groups}
            missing = [g for g in groups
                       if g.get("id") and not g.get("teachers")]
            if missing:
                self._log(f"[KTP-MAIN] Учителя с school.mos.ru: "
                          f"{len(missing)} групп...")
                for start in range(0, len(missing), 50):
                    chunk = missing[start:start + 50]
                    items = self.school.groups_by_ids(
                        [g["id"] for g in chunk]) or []
                    for item in items:
                        g = by_id.get(item.get("id")) if isinstance(
                            item, dict) else None
                        if g is not None and item.get("teachers"):
                            g["teachers"] = item["teachers"]
                missing = [g for g in missing if not g.get("teachers")]
            if 0 < len(missing) <= 300:     # по одной группе — недолго
                with ThreadPoolExecutor(max_workers=6) as pool:
                    fresh = list(pool.map(
                        lambda g: self.school.group(g["id"]), missing))
                for g, item in zip(missing, fresh):
                    if isinstance(item, dict) and item.get("teachers"):
                        g["teachers"] = item["teachers"]
            ids = [str(g["id"]) for g in groups
                   if g.get("id") and not g.get("teachers")]
            if ids:
                self.old_portal.add("учителя")
            for start in range(0, len(ids), 50):
                self._log(f"[KTP-MAIN] Учителя: {start}/{len(ids)}...")
                items = self._fetch_list(
                    "https://dnevnik.mos.ru/jersey/api/groups",
                    {
                        "academic_year_id": self.auth.aid,
                        "group_ids": ",".join(ids[start:start + 50]),
                        "pid": self.auth.pid,
                        "with_periods_schedule_id": "true",
                        "with_teacher_loads": "true",
                    },
                )
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    group = by_id.get(item.get("id"))
                    if group is not None and item.get("teachers"):
                        group["teachers"] = item["teachers"]
            found = attach_teachers(groups, self._fetch_list, self.auth)
            self._log(f"[KTP-MAIN] Учитель найден: {found} из {len(groups)}")
        except Exception as e:
            self._log(f"[KTP-MAIN] ⚠️ Не удалось загрузить учителей: {e}")

    # ------------------------------------------------------------
    # КТП
    # ------------------------------------------------------------
    @classmethod
    def _lesson_name(cls, item):
        """Название урока из КТП в элементе расписания ('' — нет)."""
        for k in cls.LESSON_NAME_KEYS:
            v = item.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
        for k in cls.LESSON_DICT_KEYS:
            v = item.get(k)
            if isinstance(v, dict):
                for kk in ("name", "lesson_name", "topic", "title"):
                    vv = v.get(kk)
                    if isinstance(vv, str) and vv.strip():
                        return vv.strip()
        # запасной вариант: любое поле вида *lesson*name* / *topic*
        for k, v in item.items():
            kl = str(k).lower()
            if isinstance(v, str) and v.strip() and (
                    ("lesson" in kl and "name" in kl) or "topic" in kl):
                return v.strip()
        return ""

    def _year_range(self):
        now = datetime.now()
        if now.month >= 9:
            return f"{now.year}-09-01", f"{now.year + 1}-08-31"
        return f"{now.year - 1}-09-01", f"{now.year}-08-31"

    def _plan_lessons(self, group_id):
        """Число уроков с названиями в календарном плане группы."""
        plans = self._fetch_list(
            "jersey/api/lesson_plans",
            {
                "group_ids": group_id,
                "ignore_owner": "true",
                "pid": self.auth.pid,
                "status": "for_calendar_plan",
                "with_lessons": "true",
                "with_module_dates": "true",
                "with_modules": "true",
                "with_topics": "true",
            },
        )
        n = 0
        for plan in plans:
            if not isinstance(plan, dict):
                continue
            for module in (plan.get("modules") or []):
                for topic in (module.get("topics") or []):
                    for lesson in (topic.get("lessons") or []):
                        if str(lesson.get("name") or "").strip():
                            n += 1
        return n

    def has_ktp(self, group_id, academic_year_id=14):
        """
        (есть ли КТП, число уроков с названием, всего уроков в расписании).
        """
        cache_key = f"{group_id}_{academic_year_id}"
        if cache_key in self.ktp_cache:
            return self.ktp_cache[cache_key]

        try:
            start_date, end_date = self._year_range()
            items = self.school.schedule(
                group_id, date.fromisoformat(start_date),
                date.fromisoformat(end_date))
            if items is None:
                self.old_portal.add("расписание")
                items = self._fetch_list(
                    "https://dnevnik.mos.ru/jersey/api/schedule_items",
                    {
                        "academic_year_id": academic_year_id,
                        "expose": "true",
                        "from": start_date,
                        "group_id": group_id,
                        "pid": self.auth.pid,
                        "to": end_date,
                        "with_course_calendar_info": "true",
                        "with_group_class_subject_info": "true",
                        "with_lesson_info": "true",
                    },
                )
            items = [i for i in items if isinstance(i, dict)]
            total = len(items)

            if items and not self._diag_done:
                self._diag_done = True
                self._log("[KTP-MAIN] ℹ️ Поля урока в расписании: "
                          + ", ".join(sorted(items[0].keys())[:40]))

            named = sum(1 for i in items if self._lesson_name(i))

            if named == 0:
                # в расписании названий нет — смотрим календарный план
                planned = self._plan_lessons(group_id)
                if planned > 0:
                    result = (True, planned, total)
                    self.ktp_cache[cache_key] = result
                    return result

            result = (named > 0, named, total)
            self.ktp_cache[cache_key] = result
            return result

        except Exception as e:
            self._log(f"[KTP-MAIN] ❌ Ошибка проверки группы {group_id}: {e}")
            return False, 0, 0
