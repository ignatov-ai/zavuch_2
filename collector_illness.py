# -*- coding: utf-8 -*-
"""
Сбор данных для отчёта по болезням. Модуль не зависит от Qt.

Источники (сначала school.mos.ru/api/ej, при отказе — dnevnik.mos.ru):
  • ученики — весь контингент класса (все учебные группы сразу);
  • ЕМИАС   — emias_medical_recommendations;
  • уроки   — schedule_items (расписание — столбцы электронного журнала);
  • «н»     — attendances (пропуски из журнала).

Неполные данные не выдаются за полные: без ЕМИАС отчёт не формируется, а всё,
что не удалось получить, перечисляется в result["errors"].
"""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime

import final_results as fr
from school_api import SchoolApi
from students_filter import active_students

SICK_SIMPLE = "SICK"                 # простое заболевание (синий градусник)
SICK_SERIOUS = "SICK_WITH_INFECTION"  # серьёзное, напр. инфекция (красный)
SICK_TYPES = {SICK_SIMPLE, SICK_SERIOUS}
EXEMPT_TYPE = "EXEMPT"
ABSENT_TYPE = "ABSENT"          # «н» из журнала (наш условный тип)
SKIP_SUBJECT_MATH = "Математика"
SKIP_MATH_LEVELS = {7, 8, 9, 10, 11}
EMIAS_BATCH = 50
WORKERS = 6          # параллельных запросов к API

OLD = "https://dnevnik.mos.ru/"
# absence_reason_id уважительного пропуска; nonattendance_reason_id «болезнь»
VALID_ABSENCE_ID = 1
SICK_REASON_DEFAULT = {6}

STOPPED = "Остановлено пользователем."


def class_summary(result):
    """
    Сводка по классам: [{class, students, sick_people, simple_people,
    serious_people, exempt_people, b, bi, ex, n}].

    Человек считается болевшим, если у него есть уроки периода, попавшие в
    болезнь (как в матрице); «простое» и «серьёзное» считаются отдельно, тот,
    у кого были оба вида, входит в оба столбца, но в «болели всего» — один раз.
    """
    rows = []
    totals = result.get("student_totals") or {}
    for class_name, info in (result.get("classes") or {}).items():
        row = {"class": class_name, "students": 0, "sick_people": 0,
               "simple_people": 0, "serious_people": 0, "exempt_people": 0,
               "b": 0, "bi": 0, "ex": 0, "n": 0}
        for student in info.get("students") or []:
            t = totals.get(int(student["id"])) or {}
            b, bi = t.get("b", 0), t.get("bi", 0)
            ex, n = t.get("ex", 0), t.get("n_journal", 0)
            row["students"] += 1
            row["sick_people"] += 1 if (b or bi) else 0
            row["simple_people"] += 1 if b else 0
            row["serious_people"] += 1 if bi else 0
            row["exempt_people"] += 1 if ex else 0
            row["b"] += b
            row["bi"] += bi
            row["ex"] += ex
            row["n"] += n
        rows.append(row)
    return rows


class IllnessError(Exception):
    """Отчёт построить нельзя; текст ошибки показывается пользователю."""


def _norm_date(value):
    """Дата из [год, месяц, день], «ГГГГ-ММ-ДД[…]» или «ДД.ММ.ГГГГ»."""
    if isinstance(value, (list, tuple)):
        try:
            return date(int(value[0]), int(value[1]), int(value[2]))
        except (IndexError, TypeError, ValueError):
            return None
    s = str(value or "").strip()[:10]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _clean(text):
    return " ".join(str(text or "").split())


def _time_text(value):
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return f"{int(value[0]):02d}:{int(value[1]):02d}"
    return str(value or "")[:5]


def _membership(group):
    """Ключ записи о членстве в группе: одна группа может повторяться."""
    return (group.get("id"), str(group.get("begin_date")),
            str(group.get("end_date")))


def lesson_of(item, teacher=""):
    """Урок из записи расписания или None (отменён, без даты)."""
    if not isinstance(item, dict) or item.get("cancelled"):
        return None
    day = _norm_date(item.get("date") or item.get("iso_date_time"))
    if day is None:
        return None
    time_text = _time_text(item.get("time"))
    number = item.get("lesson_number")
    # по этому признаку один и тот же урок не считается дважды
    slot = time_text or (f"№{number}" if number is not None
                         else f"id{item.get('id')}")
    label = ", ".join(x for x in (
        f"{number} урок" if number is not None else "", time_text) if x)
    return {
        "id": item.get("id"),
        "date": day,
        "slot": slot,
        "label": label,
        "topic": _clean(item.get("lesson_name")
                        or item.get("course_lesson_name")
                        or item.get("topic_name")),
        "teacher": _clean(item.get("teacher_name")) or teacher,
    }


class IllnessCollector:
    def __init__(self, auth, log=None, api=None):
        from collector import MarksDataCollector
        self.auth = auth
        self.collector = MarksDataCollector(auth)
        self.api = api or SchoolApi(auth)
        self.log = log or (lambda *a: None)

    # ------------------------------------------------------------------
    # Старый портал
    # ------------------------------------------------------------------
    def _old_pages(self, path, params, per_page=1000):
        """Все страницы ответа dnevnik.mos.ru; None, если какая-то не дана."""
        result, seen = [], set()
        for page in range(1, 500):
            data = self.auth.fetch(OLD + path, params={
                **params, "page": page, "per_page": per_page,
                "pid": self.auth.pid})
            if isinstance(data, dict):
                data = data.get("items")
            if not isinstance(data, list):
                return None
            new = []
            for item in data:
                key = item.get("id") if isinstance(item, dict) else None
                key = repr(item) if key is None else key
                if key not in seen:
                    seen.add(key)
                    new.append(item)
            if not new:           # сервер может отдавать меньше per_page
                break
            result.extend(new)
        return result

    # ------------------------------------------------------------------
    # Ученики класса
    # ------------------------------------------------------------------
    def class_students(self, class_id, groups):
        """
        Весь контингент класса со списками учебных групп каждого ученика.
        Объединяются два запроса: по всем группам класса сразу и без фильтра
        по группам — чтобы никто не выпал из-за подгруппы.
        """
        answers = []
        ids = ",".join(str(g["id"]) for g in groups)
        if ids:
            answers.append(self.api.class_students(class_id, ids))
        answers.append(self.api.class_students(class_id))
        if not any(answers):
            answers = [self._old_pages("core/api/student_profiles", {
                "academic_year_id": self.auth.aid,
                "class_unit_ids": class_id,
                "with_groups": "true",
                "with_home_based": "true",
                "with_archived_groups": "true",
            })]
            if answers[0] is None:
                raise IllnessError("список учеников не получен")

        students = {}
        for answer in answers:
            for profile in active_students(answer or []):
                sid = profile.get("id")
                if sid is None:
                    continue
                if sid not in students:
                    students[sid] = dict(profile, groups=[])
                known = {_membership(g) for g in students[sid]["groups"]}
                for group in profile.get("groups") or []:
                    if (isinstance(group, dict) and group.get("id")
                            and _membership(group) not in known):
                        known.add(_membership(group))
                        students[sid]["groups"].append(group)
        return sorted(students.values(), key=fr.student_name)

    # ------------------------------------------------------------------
    # Уроки и пропуски группы
    # ------------------------------------------------------------------
    def lessons(self, group_id, start_date, end_date, teacher=""):
        """Уроки группы за период; None, если расписание не получено."""
        items = self.api.schedule(group_id, start_date, end_date)
        if not items:
            old = self._old_pages("jersey/api/schedule_items", {
                "academic_year_id": self.auth.aid,
                "group_id": group_id,
                "from": start_date.strftime("%Y-%m-%d"),
                "to": end_date.strftime("%Y-%m-%d"),
                "expose": "true",
                "with_course_calendar_info": "true",
                "with_group_class_subject_info": "true",
                "with_lesson_info": "true",
            })
            if old is None:
                if items is None:
                    return None
            else:
                items = old
        result = []
        for item in items:
            other = item.get("group_id") if isinstance(item, dict) else None
            if other is not None and str(other) != str(group_id):
                continue
            lesson = lesson_of(item, teacher)
            if lesson and start_date <= lesson["date"] <= end_date:
                result.append(lesson)
        return sorted(result, key=lambda x: (x["date"], x["slot"]))

    def absences(self, group_id, level, start_date, end_date):
        """Записи о пропусках группы; None, если не получены."""
        data = self.api.attendances(group_id, level, start_date, end_date)
        if data is None:
            data = self._old_pages("core/api/attendances", {
                "academic_year_id": self.auth.aid,
                "class_level_id": level,
                "group_ids": group_id,
                "start_at": start_date.strftime("%d.%m.%Y"),
                "stop_at": end_date.strftime("%d.%m.%Y"),
            }, per_page=50)
        return data

    def sick_reason_ids(self):
        """ID причины неявки «болезнь» из справочника портала."""
        data = self.auth.fetch(OLD + "core/api/nonattendance_reasons",
                               params={"pid": self.auth.pid})
        if isinstance(data, dict):
            data = data.get("items")
        found = {r.get("id") for r in data or [] if isinstance(r, dict)
                 and "болез" in str(r.get("name") or "").lower()}
        return found or set(SICK_REASON_DEFAULT)

    # ------------------------------------------------------------------
    # ЕМИАС
    # ------------------------------------------------------------------
    def fetch_emias(self, student_ids, start_date, end_date, errors=None):
        """{ID ученика: записи ЕМИАС за период}."""
        result = defaultdict(list)
        ids = list(dict.fromkeys(int(x) for x in student_ids if x is not None))
        wanted, unknown = set(ids), set()
        for i in range(0, len(ids), EMIAS_BATCH):
            batch = ids[i:i + EMIAS_BATCH]
            data = self.api.emias(batch, start_date, end_date)
            if data is None:
                data = self._old_pages(
                    "core/api/emias_medical_recommendations", {
                        "start_date": start_date.strftime("%Y-%m-%d"),
                        "end_date": end_date.strftime("%Y-%m-%d"),
                        "student_profile_ids": ",".join(map(str, batch)),
                    })
            if data is None:
                raise IllnessError(
                    "Не удалось получить данные ЕМИАС. Отчёт не сформирован, "
                    "чтобы больные ученики не выглядели присутствующими. "
                    "Проверьте вход и повторите загрузку.")
            for record in data:
                sid = record.get("student_profile_id")
                day = _norm_date(record.get("date"))
                if sid is None or day is None or int(sid) not in wanted:
                    continue
                if not start_date <= day <= end_date:
                    continue
                kind = str(record.get("type") or "").upper()
                if kind not in SICK_TYPES and kind != EXEMPT_TYPE:
                    unknown.add(kind or "без типа")
                    continue
                result[int(sid)].append({
                    "date": day,
                    "type": kind,
                    "subject_ids": list(record.get("subject_ids") or []),
                })
        if unknown and errors is not None:
            errors.append("ЕМИАС: записи неизвестного типа не учтены: "
                          + ", ".join(sorted(unknown)))
        return result

    # ------------------------------------------------------------------
    # Главный метод
    # ------------------------------------------------------------------
    def build_report(self, classes, start_date, end_date,
                     include_ndo=False, progress_cb=None,
                     stop_flag=None, skip_math=True, only_student_ids=None,
                     journal_all=False):
        errors = []
        result = {
            "classes": {},
            "subjects": [],
            "cells": {},
            "student_totals": {},
            "errors": errors,
            "stopped": False,
            "period": (
                start_date.strftime("%d.%m.%Y"),
                end_date.strftime("%d.%m.%Y"),
            ),
        }
        classes = [c for c in (classes or [])
                   if not c.get("is_ndo") or include_ndo]
        if not classes:
            errors.append("Нет классов для проверки.")
            return result

        def stopped():
            if stop_flag and stop_flag():
                result["stopped"] = True
                if STOPPED not in errors:
                    errors.append(STOPPED)
                return True
            return False

        def progress(percent, text):
            if progress_cb:
                progress_cb(int(percent), 100, text)

        all_students = []                  # [(class_name, ID, профиль)]
        # (класс, ID, предмет) -> [(ID группы, с какого, по какое число)]
        member_of = defaultdict(list)
        subjects = set()
        groups = {}                        # ID группы -> сведения о ней

        # === Шаг 1: ученики и их группы по всем классам ===
        for number, info in enumerate(classes):
            if stopped():
                return result
            class_name = info.get("name") or "?"
            level = int(info.get("level") or 0)
            progress(25 * number / len(classes), f"{class_name}: ученики")
            try:
                class_groups = [
                    g for g in self.collector.get_groups_for_class(
                        info["id"]) or [] if g.get("id") is not None]
                students = self.class_students(info["id"], class_groups)
            except Exception as e:
                errors.append(f"{class_name}: класс не вошёл в отчёт — {e}")
                continue
            if only_student_ids is not None:
                wanted = {int(i) for i in only_student_ids}
                students = [s for s in students if int(s["id"]) in wanted]
            if not students:
                errors.append(f"{class_name}: в классе не найдено учеников")
                continue
            by_id = {g["id"]: g for g in class_groups}
            result["classes"][class_name] = {
                "level": level,
                "students": [{"id": s["id"], "name": fr.student_name(s)}
                             for s in students],
            }
            without = []
            for student in students:
                sid = int(student["id"])
                all_students.append((class_name, sid, student))
                found = False
                for group in student["groups"]:
                    # сроки, когда ученик состоял в группе: уроки прежней
                    # группы (архивная запись) считаются до дня перехода
                    first = _norm_date(group.get("begin_date"))
                    last = _norm_date(group.get("end_date"))
                    if group.get("archived") and last is None:
                        continue
                    first = max(first or start_date, start_date)
                    last = min(last or end_date, end_date)
                    found = True
                    if first > last:
                        continue
                    known = by_id.get(group["id"]) or {}
                    subject = (fr.subject_of(known) if known else
                               _clean(group.get("subject_name")))
                    if not subject:
                        continue
                    if (skip_math and level in SKIP_MATH_LEVELS
                            and subject == SKIP_SUBJECT_MATH):
                        continue
                    gid = int(group["id"])
                    subjects.add(subject)
                    member_of[class_name, sid, subject].append(
                        (gid, first, last))
                    teachers = fr.teachers_of(known) if known else ""
                    entry = groups.setdefault(gid, {
                        "level": level,
                        "name": known.get("name") or group.get("name") or gid,
                        "subject_id": (known.get("subject_id")
                                       or group.get("subject_id")),
                        "teacher": (teachers or self.collector
                                    .group_teacher_cache.get(str(gid), "")),
                        "classes": set(),
                    })
                    entry["classes"].add(class_name)
                if not found:
                    without.append(fr.student_name(student))
            if without:
                errors.append(
                    f"{class_name}: нет учебных групп у учеников — "
                    + ", ".join(without))
            self.log(f"✅ {class_name}: учеников {len(students)}")

        if not all_students:
            return result

        # === Шаг 2: ЕМИАС ===
        if stopped():
            return result
        progress(26, f"ЕМИАС: {len(all_students)} уч.")
        emias = self.fetch_emias([sid for _, sid, _ in all_students],
                                 start_date, end_date, errors)

        # === Шаг 3: расписание и пропуски групп ===
        sick_ids = self.sick_reason_ids()
        lesson_cache, absence_cache = {}, {}

        def load(gid):
            info = groups[gid]
            return (gid,
                    self.lessons(gid, start_date, end_date, info["teacher"]),
                    self.absences(gid, info["level"], start_date, end_date))

        total = len(groups)
        pool = ThreadPoolExecutor(max_workers=WORKERS)
        try:
            futures = {pool.submit(load, gid): gid for gid in groups}
            for number, future in enumerate(as_completed(futures), 1):
                if stopped():
                    for other in futures:
                        other.cancel()
                    return result
                try:
                    gid, lessons, absences = future.result()
                except Exception as e:
                    gid, lessons, absences = futures[future], None, None
                    self.log(f"⚠️ Ошибка загрузки группы {gid}: {e}")
                lesson_cache[gid], absence_cache[gid] = lessons, absences
                progress(28 + 70 * number / total,
                         f"расписание и пропуски: {number}/{total} групп")
        finally:
            pool.shutdown(wait=True)

        def names(ids):
            return ", ".join(sorted(str(groups[g]["name"]) for g in ids))

        lost = [g for g in groups if lesson_cache.get(g) is None]
        if lost and len(lost) == total:
            raise IllnessError(
                "Не удалось получить расписание ни по одной группе. "
                "Проверьте вход и повторите загрузку.")
        if lost:
            errors.append("Расписание не получено, уроки этих групп НЕ "
                          "посчитаны: " + names(lost))
        lost_marks = [g for g in groups if absence_cache.get(g) is None]
        if lost_marks:
            errors.append("Пропуски из журнала («н») не получены по группам: "
                          + names(lost_marks))
        empty = [g for g in groups if lesson_cache.get(g) == []]
        if empty and (end_date - start_date).days >= 13:
            errors.append("В расписании нет уроков за период у групп: "
                          + names(empty))

        # === Шаг 4: матрица ===
        progress(99, "составляю таблицу")
        result["subjects"] = sorted(subjects, key=str.lower)
        for class_name, sid, student in all_students:
            sname = fr.student_name(student)
            sick, exempt_all, exempt = {}, set(), defaultdict(set)
            for record in emias.get(sid, []):
                if record["type"] in SICK_TYPES:
                    # инфекционная болезнь важнее обычной записи того же дня
                    if sick.get(record["date"]) != "SICK_WITH_INFECTION":
                        sick[record["date"]] = record["type"]
                elif record["subject_ids"]:
                    exempt[record["date"]].update(
                        int(x) for x in record["subject_ids"])
                else:
                    exempt_all.add(record["date"])
            totals = {"b": 0, "bi": 0, "ex": 0, "n_journal": 0, "name": sname}
            result["student_totals"][sid] = totals

            for subject in result["subjects"]:
                memberships = member_of.get((class_name, sid, subject))
                if not memberships:
                    continue
                gids = [gid for gid, _, _ in memberships]
                cell = {"student_name": sname, "b": 0, "bi": 0, "ex": 0,
                        "n_journal": 0, "records": []}
                slots = {}           # (дата, время) -> (урок, ID группы)
                by_id = {}           # ID урока -> урок
                absent = {}          # ID урока -> последняя запись
                for gid, first, last in memberships:
                    for lesson in lesson_cache.get(gid) or []:
                        if not first <= lesson["date"] <= last:
                            continue
                        slots.setdefault((lesson["date"], lesson["slot"]),
                                         (lesson, gid))
                        by_id[lesson["id"]] = lesson
                    for record in absence_cache.get(gid) or []:
                        if record.get("student_profile_id") != sid:
                            continue
                        day = _norm_date(record.get("date"))
                        if day is None or not first <= day <= last:
                            continue
                        key = (record.get("schedule_lesson_id")
                               or record.get("id"))
                        previous = absent.get(key)
                        # причину меняли — действует запись с большим ID
                        if previous is None or ((record.get("id") or 0)
                                                > (previous.get("id") or 0)):
                            absent[key] = record

                entries = []                  # (дата, время, запись)
                for (day, slot), (lesson, gid) in slots.items():
                    subject_id = groups[gid]["subject_id"]
                    if day in sick:
                        kind = sick[day]
                        field = "bi" if kind == SICK_SERIOUS else "b"
                    elif day in exempt_all or (
                            subject_id is not None
                            and int(subject_id) in exempt.get(day, ())):
                        kind, field = EXEMPT_TYPE, "ex"
                    else:
                        continue
                    cell[field] += 1
                    entries.append((day, slot, {
                        "type": kind, "lesson": lesson["label"],
                        "topic": lesson["topic"],
                        "teacher": lesson["teacher"]}))

                # урок, уже учтённый как болезнь/освобождение, и тот же урок
                # в соседней группе (метагруппа и подгруппа) вторым «н» не
                # считаются: один урок — одна запись
                taken = {(day, slot) for day, slot, _ in entries}
                for key, record in absent.items():
                    reason = record.get("nonattendance_reason_id")
                    sick_note = reason in sick_ids
                    valid = (record.get("absence_reason_id")
                             == VALID_ABSENCE_ID)
                    if (sick_note or valid) and not journal_all:
                        continue          # пропуск с уважительной причиной
                    lesson = by_id.get(key) or {}
                    spot = (_norm_date(record.get("date")),
                            lesson.get("slot"))
                    if lesson.get("slot") is not None:
                        if spot in taken:
                            continue
                        taken.add(spot)
                    if sick_note:       # болезнь, отмеченная учителем (без ЕМИАС)
                        cell["b"] += 1
                    else:
                        cell["n_journal"] += 1
                    entries.append((
                        _norm_date(record.get("date")),
                        lesson.get("slot", ""), {
                            "type": SICK_SIMPLE if sick_note else ABSENT_TYPE,
                            "source": "journal", "valid": valid,
                            "lesson": lesson.get("label", ""),
                            "topic": lesson.get("topic", ""),
                            "teacher": lesson.get("teacher")
                            or groups[gids[0]]["teacher"]}))

                for day, _, entry in sorted(entries, key=lambda x: x[:2]):
                    cell["records"].append(dict(
                        entry, date=day.strftime("%d.%m.%Y"), subject=subject))

                if cell["records"]:
                    result["cells"][class_name, sid, subject] = cell
                    for field in ("b", "bi", "ex", "n_journal"):
                        totals[field] += cell[field]

        result["class_summary"] = class_summary(result)
        progress(100, "готово")
        return result
