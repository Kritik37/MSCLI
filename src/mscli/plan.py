"""План карточки: разбор и проверка до того, как написана первая строка кода."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .util import git, match, norm, show

CODE, REFACTOR, DOCS, SMALL = "код", "рефакторинг", "документы", "мелочь"
KINDS = {CODE: CODE, REFACTOR: REFACTOR, DOCS: DOCS, SMALL: SMALL,
         "code": CODE, "refactor": REFACTOR, "docs": DOCS, "small": SMALL}
BLANK = "<заполнить"
NO = {"", "нет", "-", "no", "none", "нет."}


@dataclass
class Criterion:
    id: str
    text: str
    run: str  # пустая строка: проверяет человек глазами


@dataclass
class Plan:
    text: str
    title: str = ""
    kind: str = CODE
    area: str = ""
    estimate: int = 0
    high_risk: bool = False
    needs: list[str] = field(default_factory=list)
    scope: list[str] = field(default_factory=list)
    protected: list[str] = field(default_factory=list)
    old_tests: list[str] = field(default_factory=list)
    max_lines: int = 0
    max_files: int = 0
    max_code: int = 0
    sections: dict[str, str] = field(default_factory=dict)
    criteria: list[Criterion] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def section(self, name: str) -> str:
        for key, body in self.sections.items():
            if key.startswith(name.lower()):
                return body
        return ""


def _items(value: str) -> list[str]:
    value = value.strip().strip("`")
    if value.lower() in NO:
        return []
    return [v.strip().strip("`") for v in value.split(",") if v.strip()]


def _num(value: str) -> int:
    m = re.search(r"\d+", value)
    return int(m.group()) if m else 0


def parse(text: str) -> Plan:
    text = norm(text)
    p = Plan(text=text)
    head, *rest = re.split(r"^## +", re.sub(r"<!--.*?-->", "", text, flags=re.S), flags=re.M)
    m = re.search(r"^# +(.+)$", head, re.M)
    p.title = re.sub(r"^T-\d+\.?\s*", "", m.group(1)).strip() if m else ""
    for part in rest:
        name, _, body = part.partition("\n")
        p.sections[name.strip().lower().rstrip(":")] = body.strip()
    fields: dict[str, str] = {}
    lists: dict[str, list[str]] = {}
    key = ""
    for line in head.splitlines():
        m = re.match(r"^([А-Яа-яЁё][^:|`]{1,40}):\s*(.*)$", line)
        if m:
            key = m.group(1).strip().lower()
            fields[key] = m.group(2).strip()
        elif key and re.match(r"^\s*[-*] +\S", line):
            lists.setdefault(key, []).append(re.sub(r"^\s*[-*] +", "", line).strip().strip("`"))

    def many(name: str) -> list[str]:
        return [v for v in _items(fields.get(name, "")) + lists.get(name, []) if v.lower() not in NO]

    kind = fields.get("тип", "").strip().lower()
    if kind in KINDS:
        p.kind = KINDS[kind]
    else:
        p.problems.append(f"Тип: «{kind or 'пусто'}». Нужно одно из: код, рефакторинг, документы, мелочь")
    p.area = fields.get("модуль", "").strip()
    p.estimate = _num(fields.get("оценка, мин", fields.get("оценка", "")))
    p.high_risk = fields.get("риск", "").lower().startswith("высок")
    p.needs = [n.upper() for n in many("зависит от")]
    p.scope = [s.replace("\\", "/") for s in many("можно менять")]
    p.protected = [s.replace("\\", "/") for s in many("защищённые файлы") or many("защищенные файлы")]
    p.old_tests = [s.replace("\\", "/") for s in many("меняю старые тесты")]
    p.max_lines = _num(fields.get("предел строк", ""))
    p.max_files = _num(fields.get("предел файлов", ""))
    p.max_code = _num(fields.get("потолок кода", "").replace(" ", ""))
    for line in p.section("готово, когда").splitlines():
        m = re.match(r"^\s*[-*] +(?:\[[ xXхХ]?\] +)?[KК](\d+)[:.)]\s*(.+?)\s*\|\s*проверка:\s*(.+?)\s*$", line)
        if m:
            how = m.group(3).strip()
            run = "" if how.lower().startswith("глазами") else how.strip("`").strip()
            p.criteria.append(Criterion(f"K{m.group(1)}", m.group(2), run))
        elif re.match(r"^\s*[-*] +\S", line):
            p.problems.append(f"Готово, когда: строка не по форме «- K1: что | проверка: `команда`»: {line.strip()[:80]}")
    return p


_SRC = re.compile(r"\|\s*источник:\s*(.+?)\s*$")


def _fact_problem(line: str, repo, ref: str) -> str:
    m = _SRC.search(line)
    if not m:
        return f"факт без источника: {line.strip()[:80]}"
    src = m.group(1).strip().strip("`")
    low = src.lower()
    if low.startswith(("http://", "https://")) or re.match(r"(команда|со слов|замер|документ):\s*\S", low):
        return ""
    m = re.match(r"(.+?):(\d+)(?:-\d+)?\Z", src)
    if not m:
        return f"источник «{src[:60]}» не похож на файл:строка, ссылку, «команда: …» или «со слов: …»"
    body = show(repo, ref, m.group(1).replace("\\", "/"))
    if body is None:
        return f"файла {m.group(1)} в проекте нет"
    if int(m.group(2)) > len(body.splitlines()) or int(m.group(2)) < 1:
        return f"в {m.group(1)} нет строки {m.group(2)}"
    return ""


def check(p: Plan, policy, repo, ref: str) -> list[str]:
    """Чего не хватает плану. Пустой список: можно подписывать."""
    bad = list(p.problems)
    lim = policy.limits
    if BLANK in p.text:
        n = p.text.count(BLANK)
        bad.append(f"остались незаполненные места «{BLANK}…>»: {n}")

    def need(name: str, title: str):
        if not p.section(name) or p.section(name).startswith(BLANK):
            bad.append(f"пустой раздел «{title}»")

    need("цель", "Цель")
    if not p.criteria:
        bad.append("нет ни одного условия «- K1: … | проверка: `команда`»")
    ids = [c.id for c in p.criteria]
    if len(ids) != len(set(ids)):
        bad.append("номера условий K повторяются")
    if p.kind != DOCS:
        for c in p.criteria:
            if not c.run:
                bad.append(f"{c.id}: для кода нужна команда, а не «глазами»")
    if not p.scope:
        bad.append("пусто «Можно менять»: перечислите файлы или папки")
    for s in p.scope:
        if s.strip("/") in ("**", "*", ".", ""):
            bad.append(f"«Можно менять: {s}» разрешает весь проект, сузьте")
        if s.startswith("..") or re.match(r"^(/|[A-Za-z]:)", s):
            bad.append(f"«{s}» указывает за пределы проекта")
    for s in p.scope:
        if match(s, policy.protected) and not match(s, p.protected):
            bad.append(f"{s} защищён: перенесите в «Защищённые файлы», если правка правда нужна")
    if p.kind == SMALL:
        if p.protected or p.old_tests or p.high_risk:
            bad.append("мелочь не может трогать защищённые файлы, старые тесты и быть высокого риска: выберите тип «код»")
        return bad

    if not p.area:
        bad.append("не указан «Модуль»: по нему ставится замок")
    if not p.estimate:
        bad.append("нет «Оценка, мин»")
    elif p.estimate > lim["estimate_max"]:
        bad.append(f"оценка {p.estimate} мин больше {lim['estimate_max']}: разрежьте на несколько карточек")
    found = p.section("что уже есть")
    for word in ("искал", "нашёл") + (("готовое",) if p.kind == CODE else ()):
        m = re.search(rf"{word.replace('ё', '[её]')}:\s*(\S.*)", found, re.I)
        if not m or m.group(1).startswith("<"):
            bad.append(f"«Что уже есть»: нет строки «{word.capitalize()}: …»")
    facts = [x for x in p.section("факты").splitlines() if re.match(r"^\s*[-*] +\S", x)]
    if not facts:
        bad.append("нет ни одного факта с источником")
    bad += [x for x in (_fact_problem(f, repo, ref) for f in facts) if x]
    if p.kind != DOCS:
        links = p.section("карта связей")
        for word in ("Пишет", "Читает", "Может сломаться"):
            if not re.search(rf"{word}:\s*[^\s<]", links, re.I):
                bad.append(f"«Карта связей»: нет строки «{word}: …»")
        need("общий стык", "Общий стык")
    need("догадки", "Догадки")
    for line in p.section("догадки").splitlines():
        if re.match(r"^\s*[-*] +\S", line) and "как проверю:" not in line.lower() \
                and line.strip(" -*.").lower() not in NO:
            bad.append(f"догадка без «как проверю: …»: {line.strip()[:70]}")
    need("не делаю", "Не делаю")
    if p.section("вопросы к человеку").strip(" .-*\n").lower() not in NO:
        bad.append("есть открытые вопросы к человеку: сначала ответы, потом подпись")
    elif "вопросы к человеку" not in p.sections:
        bad.append("нет раздела «Вопросы к человеку» (напишите «нет», если вопросов нет)")
    return bad


def files_at(repo, ref: str) -> list[str]:
    return [f for f in git(repo, "ls-tree", "-r", "--name-only", "-z", ref).split("\0") if f]
