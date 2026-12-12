"""VozduxCMD — локальный движок автолечения ошибок.

Модуль ничего не знает про rich и про UI: он только анализирует код возврата и
вывод упавшей команды и предлагает детерминированные (без ИИ) исправления.
Главный файл `vozdux_cmd.py` применяет их и, если не помогло, отправляет задачу
в AI-оркестратор.

Проверка без запуска терминала:
    python vozdux_heal.py --selftest
"""
from __future__ import annotations

import difflib
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Пакеты, у которых имя импорта не совпадает с именем в pip.
PIP_MAP = {
    "PIL": "pillow",
    "cv2": "opencv-python",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "sklearn": "scikit-learn",
    "skimage": "scikit-image",
    "win32api": "pywin32",
    "win32con": "pywin32",
    "win32gui": "pywin32",
    "win32com": "pywin32",
    "pythoncom": "pywin32",
    "serial": "pyserial",
    "dotenv": "python-dotenv",
    "Crypto": "pycryptodome",
    "OpenSSL": "pyopenssl",
    "dateutil": "python-dateutil",
    "pkg_resources": "setuptools",
    "customtkinter": "customtkinter",
    "fitz": "pymupdf",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "speech_recognition": "SpeechRecognition",
    "PyQt5": "PyQt5",
    "PySide6": "PySide6",
}

# Команды, среди которых ищем опечатку.
KNOWN_COMMANDS = [
    "git", "python", "py", "pip", "pip3", "npm", "npx", "node", "dotnet",
    "powershell", "pwsh", "cmd", "gradle", "gradlew", "java", "javac",
    "code", "notepad", "dir", "ls", "copy", "move", "del", "mkdir",
    "tasklist", "taskkill", "curl", "wget", "7z", "tar", "ffmpeg",
    "where", "cd", "cls", "echo", "ping", "ipconfig", "explorer", "start",
]

_ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")
# Русские тексты ошибок PowerShell могут прийти в UTF-8, но иногда консоль
# отдаёт их в cp866 — учитываем оба варианта в ключевых словах.
_ERR_MARKERS = (
    "error", "exception", "traceback", "fatal", "cannot", "can't", "unable",
    "not found", "not recognized", "failed", "denied", "refused", "syntaxerror",
    "ошиб", "исключ", "не найден", "не является", "не удается", "не удаётся",
    "отказано", "неверн", "сбой", "не распознано", "маркер",
)


def clean(text: str | None) -> str:
    """Убрать ANSI-последовательности и \r."""
    return _ANSI.sub("", text or "").replace("\r", "")

def decode_ps_clixml(text: str) -> str:
    """PowerShell при перенаправленном stderr отдаёт ошибки в CLIXML — раскодировать.

    Без этого в диагностику попадают XML-теги, а `&&` приходит как `&amp;&amp;`.
    """
    import html

    if "CLIXML" not in text and "<Objs" not in text and "<S S=" not in text:
        return text
    parts = re.findall(r'<S S="(?:Error|Warning|Verbose|Output)">(.*?)</S>', text, re.S)
    if not parts:
        return text
    out = []
    for part in parts:
        s = html.unescape(part)
        s = (s.replace("_x000D__x000A_", "\n")
               .replace("_x000D_", "\r")
               .replace("_x000A_", "\n")
               .replace("_x0009_", "\t"))
        out.append(s)
    return "".join(out)


def tail(text: str | None, limit: int = 40) -> str:
    """Последние непустые строки вывода."""
    lines = [ln for ln in clean(text).splitlines() if ln.strip()]
    return "\n".join(lines[-limit:])


def first_error_line(text: str | None) -> str:
    """Первая «похожая на ошибку» строка, иначе последняя непустая."""
    for ln in clean(text).splitlines():
        low = ln.lower()
        if any(m in low for m in _ERR_MARKERS):
            return ln.strip()
    lines = [ln.strip() for ln in clean(text).splitlines() if ln.strip()]
    return lines[-1] if lines else "неизвестная ошибка"


def _first(pattern: str, text: str, flags: int = re.I) -> str | None:
    m = re.search(pattern, text, flags)
    if not m:
        return None
    for g in m.groups():
        if g:
            return g.strip()
    return m.group(0).strip()


@dataclass
class Fix:
    """Одно конкретное исправление.

    kind:
      * ``prep``  — сначала выполнить ``command`` (например pip install), потом повторить;
      * ``rerun`` — повторить команду с изменениями (new_text/shell/env).
    """

    key: str
    title: str
    kind: str = "rerun"
    new_text: str | None = None
    shell: str | None = None
    env: dict[str, str] = field(default_factory=dict)
    command: list[str] | None = None
    note: str = ""


@dataclass
class Diagnosis:
    summary: str
    kind: str
    fixes: list[Fix] = field(default_factory=list)
    confidence: float = 0.4
    details: str = ""
    escalate: bool = True

    @property
    def can_auto_fix(self) -> bool:
        return bool(self.fixes)


def _path_suggestion(missing: str, cwd: Path) -> str | None:
    raw = missing.strip().strip('"').strip("'")
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = (cwd / p)
    parent = p.parent
    try:
        if not parent.exists():
            return None
        names = [x.name for x in parent.iterdir()]
    except OSError:
        return None
    close = difflib.get_close_matches(p.name, names, n=1, cutoff=0.6)
    if not close:
        return None
    found = parent / close[0]
    if str(missing).startswith('"'):
        return f'"{found}"'
    return str(found)


def _replace_first_token(text: str, old: str, new: str) -> str:
    """Заменить первое вхождение команды в начале строки (с учётом кавычек)."""
    pat = re.compile(r"^(\s*)(?:\"([^\"]+)\"|'([^']+)'|(\S+))", re.I)
    m = pat.match(text)
    if not m:
        return text
    token = m.group(2) or m.group(3) or m.group(4) or ""
    if token.lower() != old.lower() and Path(token).name.lower() not in (
        old.lower(),
        old.lower() + ".exe",
    ):
        return text
    if m.group(2) or m.group(3):
        start, end = m.start(1) + len(m.group(1)), m.end(0)
    else:
        start, end = m.start(4), m.end(4)
    return text[:start] + new + text[end:]


def _unknown_command(text: str, err: str, cwd: Path) -> tuple[str | None, list[Fix]]:
    name = None
    for pat in (
        r"The term '([^']+)' is not recognized",
        r"'([^']+)' is not recognized as (?:the name of a cmdlet|an internal|a recognized)",
        r"Имя \"([^\"]+)\" не распознано",
        r"\"([^\"]+)\" не распознано как имя командлета",
        r"'([^']+)' не является внутренней или внешней командой",
        r"([\w.\-]+)\s*:\s*(?:The term|Имя \"[^\"]+\" не распознано)",
        r"([\w.\-]+): command not found",
        r"(?:^|\n)\s*([\w.\-]+)\s*:\s*The term",
    ):
        name = _first(pat, err)
        if name:
            break
    if not name:
        m = re.match(r"^\s*\"?([^\s\"]+)\"?", text)
        cand = m.group(1) if m else ""
        low = err.lower()
        if cand and ("не является" in low or "not recognized" in low or "не распознано" in low):
            name = Path(cand).name
    if not name:
        return None, []
    name = Path(str(name)).name
    base = re.sub(r"\.(exe|cmd|bat|ps1)$", "", name, flags=re.I)

    fixes: list[Fix] = []
    suggestions = difflib.get_close_matches(base.lower(), KNOWN_COMMANDS, n=2, cutoff=0.55)

    # pip отсутствует, но python есть -> python -m pip
    if base.lower() in ("pip", "pip3") and shutil.which("python") and not shutil.which(base):
        fixes.append(
            Fix(
                key="pip-as-module",
                title=f"Заменяю `{base}` на `python -m pip` (pip не в PATH)",
                new_text=_replace_first_token(text, base, f'"{shutil.which("python")}" -m pip'),
            )
        )

    # python в PATH нет, но есть launcher py
    if base.lower() in ("python", "python3", "python.exe") and not shutil.which(base):
        py = shutil.which("py") or shutil.which("py.exe")
        if py:
            fixes.append(
                Fix(
                    key="python-as-py",
                    title="Python не в PATH, запускаю через `py`",
                    new_text=_replace_first_token(text, base, f'"{py}"'),
                )
            )

    # обычная опечатка
    if suggestions and suggestions[0] != base.lower():
        replacement = suggestions[0]
        if shutil.which(replacement):
            fixes.append(
                Fix(
                    key=f"typo-{replacement}",
                    title=f"Похоже на опечатку: `{base}` -> `{replacement}`",
                    new_text=_replace_first_token(text, base, replacement),
                )
            )
        else:
            fixes.append(
                Fix(
                    key="typo-hint",
                    title=f"Возможно, вы имели в виду `{replacement}`",
                    kind="hint",
                    note=f"Замените `{base}` на `{replacement}`.",
                )
            )

    # локальный файл-скрипт без ./ или с неверным путём
    local = cwd / base
    if not fixes and (local.exists() or (cwd / f"{base}.py").exists()):
        fixes.append(
            Fix(
                key="local-script",
                title=f"Запускаю локальный файл `{base}`",
                new_text=_replace_first_token(text, base, f'"{local}"'),
            )
        )
    return base, fixes


def diagnose(text: str, rc: int | None, out: str, err: str, cwd: Path | str = ".") -> Diagnosis:
    """Разобрать упавшую команду и вернуть диагноз со списком автофиксов."""
    cwd = Path(cwd)
    blob = clean((err or "") + "\n" + (out or ""))
    low = blob.lower()
    summary = first_error_line(blob)

    # 1. Нет Python-модуля -> pip install
    mod = _first(r"No module named ['\"]?([\w.\-]+)", blob)
    if mod:
        pkg = PIP_MAP.get(mod, PIP_MAP.get(mod.split(".")[0], mod))
        fix = Fix(
            key=f"pip-{pkg}",
            title=f"Ставлю отсутствующий пакет `{pkg}` (модуль `{mod}`)",
            kind="prep",
            command=[sys.executable, "-m", "pip", "install", "--disable-pip-version-check", pkg],
            note=f"python -m pip install {pkg}",
        )
        return Diagnosis(f"Нет модуля '{mod}'", "missing_module", [fix], 0.95, tail(blob))

    # 2. Запрещено выполнение скриптов
    if "running scripts is disabled" in low or "выполнение сценариев отключено" in low:
        return Diagnosis(
            summary,
            "execution_policy",
            [Fix("policy-bypass", "Повторяю с -ExecutionPolicy Bypass", shell="powershell-bypass")],
            0.9,
            tail(blob),
        )

    # 3. && / || в Windows PowerShell 5.1 (в т.ч. локализованная ошибка парсера)
    if rc and re.search(r"&&|\|\|", text) and (
        "&&" in blob or "||" in blob or "invalidendoffline" in low
        or "parsererror" in low or "\ufffd" in blob
    ):
        return Diagnosis(
            "PowerShell 5.1 не понимает &&/||",
            "ps_andand",
            [Fix("cmd-shell", "Выполняю через cmd.exe (там `&&` работает)", shell="cmd")],
            0.9,
            tail(blob),
        )
    if ("token '&&'" in low or 'маркер "&&"' in low or "не является допустимым разделителем" in low):
        return Diagnosis(
            summary,
            "ps_andand",
            [Fix("cmd-shell", "Выполняю через cmd.exe (там `&&` работает)", shell="cmd")],
            0.9,
            tail(blob),
        )

    # 4. Кодировка консоли
    if (
        "unicodeencodeerror" in low
        or "unicodedecodeerror" in low
        or "charmap" in low
        or "codec can't encode" in low
        or "codec can't decode" in low
    ):
        return Diagnosis(
            summary,
            "encoding",
            [
                Fix(
                    "utf8-env",
                    "Повторяю с PYTHONUTF8=1 и UTF-8 выводом",
                    env={"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
                )
            ],
            0.85,
            tail(blob),
        )

    # 5. Права администратора
    if "access is denied" in low or "отказано в доступе" in low or "permission denied" in low:
        fixes = [Fix("admin-hint", "Нужны права администратора", kind="hint",
                     note="Запустите VozduxCMD от имени администратора или измените ACL.")]
        return Diagnosis(summary, "access_denied", fixes, 0.7, tail(blob))

    # 6. Не найдена команда (в том числе pip/python/опечатки)
    name, fixes = _unknown_command(text, blob, cwd)
    if name:
        if not fixes:
            fixes = [
                Fix(
                    key="install-hint",
                    title=f"Команда `{name}` не найдена",
                    kind="hint",
                    note="Установите её (winget/choco/pip) или проверьте PATH.",
                )
            ]
        return Diagnosis(f"Команда не найдена: {name}", "unknown_command", fixes, 0.9, tail(blob))

    # 7. Файл/путь не найден (включая `python: can't open file`)
    miss = _first(r"can't open file ['\"]?([^'\"\n]+)", blob) or _first(r"cannot open file ['\"]?([^'\"\n]+)", blob)
    if not miss:
        miss = _first(r"No such file or directory[:\s]+['\"]?([^'\"\n]+)", blob)
    if not miss:
        miss = _first(r"(?:cannot find|не удается найти)\s+(?:the )?(?:path|file|путь|файл)\s*['\"]?([^'\"\n]+)", blob)
    if not miss:
        m = re.search(r"([A-Za-z]:\\[^'\"\n]+|\.{1,2}\\[^'\"\n]+|[\w.\-]+\.(?:py|ps1|bat|cmd|json|txt|md))", blob)
        if m and ("not found" in low or "не найден" in low or "не удается" in low):
            miss = m.group(1)
    if miss:
        miss_clean = miss.strip().strip('"').strip("'")
        # Python печатает имя файла через repr — в выводе бывают удвоенные слэши.
        raw_miss = miss_clean.replace("\\\\", "\\")
        better = _path_suggestion(raw_miss, cwd)
        if better:
            new_text = text.replace(miss_clean, better, 1)
            if new_text == text:
                new_text = text.replace(raw_miss, better, 1)
            if new_text == text:
                # В команде путь мог быть относительным, а в ошибке — абсолютным.
                old_name, new_name = Path(raw_miss).name, Path(better.strip('"')).name
                if old_name and old_name != new_name:
                    new_text = text.replace(old_name, new_name, 1)
            return Diagnosis(
                f"Путь не найден: {raw_miss}",
                "bad_path",
                [Fix("path-suggest", f"Похожий путь: `{better}`", new_text=new_text)],
                0.8,
                tail(blob),
            )
        return Diagnosis(
            f"Путь не найден: {raw_miss}",
            "bad_path",
            [Fix("path-hint", "Проверьте путь вручную", kind="hint", note=f"Не существует: {raw_miss}")],
            0.6,
            tail(blob),
        )

    # 8. Python traceback / SyntaxError — локально не чиним, отдаём ИИ
    if "traceback (most recent call last)" in low or "syntaxerror" in low or "indentationerror" in low:
        kind = "python_syntax" if ("syntaxerror" in low or "indentationerror" in low) else "python_exception"
        return Diagnosis(summary, kind, [], 0.9 if kind == "python_syntax" else 0.7, tail(blob, 60))

    # 9. git
    if "not a git repository" in low or "не является репозиторием" in low:
        return Diagnosis(
            summary,
            "git_repo",
            [Fix("git-init-hint", "Текущая папка не git-репозиторий", kind="hint",
                 note="Выполните `git init` или перейдите в папку проекта.")],
            0.9,
            tail(blob),
        )
    if "is not a git command" in low:
        bad = _first(r"git: '([^']+)' is not a git command", blob)
        if bad:
            git_subs = [
                "add", "am", "apply", "archive", "bisect", "blame", "branch", "bundle", "checkout",
                "cherry-pick", "clean", "clone", "commit", "config", "describe", "diff", "fetch",
                "format-patch", "fsck", "gc", "grep", "init", "log", "ls-files", "merge", "mv",
                "pull", "push", "rebase", "reflog", "remote", "reset", "restore", "revert", "rm",
                "shortlog", "show", "stash", "status", "submodule", "switch", "tag", "worktree",
                "version",
            ]
            close = difflib.get_close_matches(bad, git_subs, n=1, cutoff=0.6)
            if close:
                new_text = re.sub(rf"(?<=\s){re.escape(bad)}(?=\s|$)", close[0], text, count=1)
                return Diagnosis(
                    f"Неизвестная подкоманда git: {bad}",
                    "git_subcommand",
                    [Fix("git-sub", f"Похоже на опечатку: `{bad}` -> `{close[0]}`", new_text=new_text)],
                    0.9,
                    tail(blob),
                )
        return Diagnosis(summary, "git_subcommand", [], 0.6, tail(blob))

    # 10. npm
    if "npm err!" in low:
        return Diagnosis(summary, "npm", [], 0.6, tail(blob))

    # 11. Диск/длинный путь
    if "no space left" in low or "недостаточно места" in low:
        return Diagnosis(
            summary,
            "disk_full",
            [Fix("disk-hint", "На диске нет места", kind="hint", note="Освободите место и повторите.")],
            0.9,
            tail(blob),
        )
    if "too long" in low or "слишком длинн" in low:
        return Diagnosis(
            summary,
            "long_path",
            [Fix("longpath-hint", "Слишком длинный путь", kind="hint",
                 note="Включите LongPathsEnabled или сократите путь.")],
            0.8,
            tail(blob),
        )

    # 12. Общая ошибка Windows (например, кириллица в пути у старого exe)
    if "mojibake" in low or "?" in summary and "\\" in summary and "windows" in low:
        return Diagnosis(summary, "windows_error", [], 0.5, tail(blob))

    return Diagnosis(summary or "Команда завершилась с ошибкой", "unknown", [], 0.3, tail(blob))


def build_ai_task(raw: str, rc: int | None, diag: Diagnosis, cwd: Path | str) -> str:
    """Сформулировать задачу для AI-оркестратора по реальной ошибке."""
    cwd = Path(cwd)
    return (
        f"Автоматическое автолечение VozduxCMD.\n"
        f"Рабочая папка: {cwd}\n"
        f"Команда упала (код {rc}): {raw}\n"
        f"Тип ошибки: {diag.kind}\n"
        f"Краткая причина: {diag.summary}\n\n"
        f"Последние строки вывода:\n```\n{diag.details[:2500]}\n```\n\n"
        f"Что сделать:\n"
        f"1. Найди настоящую причину (код, конфиг, зависимости, путь, права).\n"
        f"2. Исправь её в рабочей папке, не переписывая чужие файлы без необходимости.\n"
        f"3. Проверь исправление: снова запусти `{raw[:300]}` и убедись, что код возврата 0.\n"
        f"4. В конце добавь краткий отчёт в самый верх раздела `## Записи` файла perepiska.md."
    )


def render(console, diag: Diagnosis) -> None:
    """Показать диагноз в консоли (rich)."""
    from rich.panel import Panel
    from rich.text import Text

    body = [Text(f"Причина: {diag.summary[:300]}", style="bold yellow")]
    if diag.fixes:
        for i, f in enumerate(diag.fixes, 1):
            body.append(Text(f"  {i}. {f.title}", style="cyan"))
            if f.note:
                body.append(Text(f"     {f.note}", style="dim"))
    else:
        body.append(Text("  Локального автофикса нет — передаю в AI-оркестратор.", style="dim yellow"))
    console.print(
        Panel(
            Text("\n").join(body),
            title=f"[bold bright_yellow][Автолечение][/bold bright_yellow] [dim]{diag.kind}[/dim]",
            border_style="yellow",
        )
    )


def _selftest() -> int:
    cwd = Path.cwd()
    samples = [
        ("python app.py", 1, "", "Traceback (most recent call last):\n  File \"app.py\", line 3\nModuleNotFoundError: No module named 'requests'"),
        ("pip list", 1, "", "'pip' is not recognized as an internal or external command"),
        ("gti status", 1, "", "'gti' is not recognized as the name of a cmdlet, function, script file"),
        ("copy a b && dir", 1, "", "The token '&&' is not a valid statement separator in this version."),
        ("python tool.py", 1, "", "UnicodeEncodeError: 'charmap' codec can't encode character '\\u2116'"),
        ("C:\\nope\\run.ps1", 1, "", "cannot find path 'C:\\nope\\run.ps1' because it does not exist"),
        ("python bad.py", 1, "", '  File "bad.py", line 1\nSyntaxError: invalid syntax'),
        ("git status", 128, "", "fatal: not a git repository (or any of the parent directories): .git"),
        ("python", 0, "interactive", ""),
    ]
    for raw, rc, out, err in samples:
        d = diagnose(raw, rc, out, err, cwd)
        print(f"[{d.kind}] rc={rc} :: {d.summary[:80]}")
        for f in d.fixes:
            print(f"   - {f.kind}: {f.title} | new_text={f.new_text!r} | shell={f.shell} | env={f.env}")
        print()
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        raise SystemExit(_selftest())
    print(__doc__)
