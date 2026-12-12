import base64, json, os, re, shutil, subprocess, sys, threading, time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from rich.console import Console
from rich.live import Live
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich import box

VERSION = "2.2.0"

if os.name == "nt":
    os.system("")  # включает ANSI-последовательности в старом conhost
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
_HEAL_IMPORT_ERROR = None
try:
    import vozdux_heal as heal
except Exception as _heal_err:  # движок автолечения не должен ломать запуск терминала
    heal = None
    _HEAL_IMPORT_ERROR = _heal_err

def _enforce_console_style():
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.windll.kernel32
    k32.SetConsoleCP(65001)
    k32.SetConsoleOutputCP(65001)
    class CONSOLE_FONT_INFOEX(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.ULONG),
            ("nFont", wintypes.DWORD),
            ("dwFontSize", wintypes._COORD),
            ("FontFamily", wintypes.UINT),
            ("FontWeight", wintypes.UINT),
            ("FaceName", wintypes.WCHAR * 32),
        ]
    font = CONSOLE_FONT_INFOEX()
    font.cbSize = ctypes.sizeof(CONSOLE_FONT_INFOEX)
    font.dwFontSize.X = 0
    font.dwFontSize.Y = 16
    font.FontFamily = 54
    font.FontWeight = 400
    font.FaceName = "Consolas"
    hOut = k32.GetStdHandle(-11)
    k32.SetCurrentConsoleFontEx(hOut, False, ctypes.byref(font))

_enforce_console_style()
console = Console(force_terminal=True, color_system="truecolor")

# ─── Живой мессенджер: фон воркеров, очередь дополнений, защита строки ввода ───
_UI_LOCK = threading.RLock()
_ACTIVE_REDRAW = None      # функция перерисовки строки ввода (пока пользователь печатает)
_ACTIVE_CLEAR = None       # функция стирания строки ввода перед печатью сообщения
_WORKERS: dict[int, dict] = {}
_WORKERS_LOCK = threading.RLock()

def _messenger_post(sender: str, text: str, style: str = "bright_cyan",
                    badge: str = "💬", markup: bool = False) -> None:
    """Напечатать сообщение в ленту терминала, не ломая набираемую команду."""
    ts = datetime.now().strftime("%H:%M:%S")
    body = text if markup else escape(str(text))
    who = escape(str(sender))
    with _UI_LOCK:
        clear, redraw = _ACTIVE_CLEAR, _ACTIVE_REDRAW
        try:
            if callable(clear):
                clear()
            console.print(f"[dim]{ts}[/dim] {badge} [bold {style}]\\[{who}][/bold {style}] [white]{body}[/white]")
        except Exception:
            try:
                sys.stdout.write(f"{ts} {sender}: {text}\n")
                sys.stdout.flush()
            except Exception:
                pass
        if callable(redraw):
            try:
                redraw(reset_cursor=True)
            except Exception:
                pass

def _new_worker(idx: int, task: str, cwd: Path, model: str | None) -> dict:
    """Создать запись воркера (общая шина сообщений терминала)."""
    rec = {
        "idx": idx,
        "name": f"Worker {idx}",
        "task": task,
        "cwd": cwd,
        "model": model,
        "queue": deque(),
        "history": [],
        "alive": False,
        "done_once": False,
        "limit_hit": False,
        "stop": threading.Event(),
        "proc": None,
    }
    with _WORKERS_LOCK:
        _WORKERS[idx] = rec
    return rec

def _worker_free_slots(n: int) -> list[int]:
    """Свободные номера агентов: мёртвые записи выкидываются, живые сохраняют номер."""
    with _WORKERS_LOCK:
        for idx in [i for i, r in _WORKERS.items() if not r["alive"]]:
            _WORKERS.pop(idx, None)
        used = set(_WORKERS)
    slots = [i for i in range(1, max(6, n) + 1) if i not in used][:n]
    nxt = max([*used, 0]) + 1
    while len(slots) < n:
        if nxt not in slots:
            slots.append(nxt)
        nxt += 1
    return slots

def _worker_prompt(rec: dict) -> str:
    """Собрать промпт: исходная задача + все дополнения пользователя."""
    cwd: Path = rec["cwd"]
    rules = ""
    try:
        agents = cwd / "AGENTS.md"
        if not agents.exists():
            agents = WORKSPACE_DIR / "AGENTS.md"
        if agents.exists():
            rules = agents.read_text(encoding="utf-8", errors="ignore")[:3500]
    except Exception:
        rules = ""
    extra = ""
    if rec["history"]:
        extra = "\n\nДополнения пользователя (учитывай все, последнее важнее):\n" + "\n".join(
            f"- {m}" for m in rec["history"])
    task = rec["task"] or "Задача не задана — выполни запрос из дополнений."
    return (
        f"Ты {rec['name']} в терминале VozduxCMD. Рабочая папка: {cwd}.\n"
        f"Правила проекта (AGENTS.md):\n{rules}\n\n"
        f"Исходная задача: {task}{extra}\n\n"
        f"Сделай работу, проверь результат запуском/чтением файлов, кратко отчитайся по-русски "
        f"и допиши отчёт в самый верх ## Записи файла perepiska.md."
    )

def _worker_log(rec: dict, blob: str) -> None:
    try:
        logs = _pending_dir() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        (logs / f"worker_{rec['idx']}_{stamp}.log").write_text(blob, encoding="utf-8", errors="replace")
    except Exception:
        pass

def _queue_offline(rec: dict, reason: str, blob: str = "") -> str:
    try:
        d = _pending_dir()
        d.mkdir(parents=True, exist_ok=True)
        f = d / f"cmd_worker_{rec['idx']}_{datetime.now().strftime('%H%M%S')}.md"
        body = rec["task"] + ("\n\n" + "\n".join(f"- {m}" for m in rec["history"]) if rec["history"] else "")
        f.write_text(f"# Офлайн-задача {rec['name']} ({reason})\n\n{body}\n\n## Вывод CLI\n\n```\n{blob[:4000]}\n```\n",
                     encoding="utf-8")
        return f.name
    except Exception as e:
        return f"ошибка записи: {e}"

def _run_once(rec: dict) -> tuple[int, str]:
    """Один прогон AI CLI для воркера с потоком событий в мессенджер."""
    name = rec["name"]
    cli = find_ai_cli() if has_internet() else None
    if not cli:
        fname = _queue_offline(rec, "нет AI CLI / офлайн")
        rec["limit_hit"] = True
        _messenger_post(name, f"CLI не найден → задача сохранена в очередь ({fname})", style="yellow", badge="📥")
        return 0, ""

    if rec["history"]:
        _messenger_post(name, "Принял дополнение, продолжаю работу…", style="bright_cyan", badge="🤖")
    else:
        preview = rec["task"].replace("\n", " ")[:90]
        _messenger_post(name, f"Принял задачу: {preview}", style="bright_cyan", badge="🤖")

    try:
        proc = subprocess.Popen(
            _cli_args(cli, _worker_prompt(rec), rec["model"]),
            cwd=str(rec["cwd"]), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="ignore", bufsize=1,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
    except Exception as e:
        rec["limit_hit"] = True
        _messenger_post(name, f"Сбой запуска CLI: {e}", style="red", badge="❌")
        return 1, str(e)

    rec["proc"] = proc
    t0 = time.time()
    last_msg = ""
    last_tool = ""
    last_ping = 0.0
    stream: deque[str] = deque(maxlen=900)
    try:
        for line in (proc.stdout or []):
            if rec["stop"].is_set():
                break
            line = line.strip()
            if not line:
                continue
            stream.append(line)
            try:
                ev = json.loads(line)
                part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
                txt = (ev.get("error") or ev.get("message") or ev.get("text")
                       or part.get("text") or ev.get("tool") or "")
                if txt:
                    last_msg = " ".join(str(txt).split())
                tool = ev.get("tool") or part.get("tool") or part.get("type")
                if tool and str(tool) != last_tool and time.time() - last_ping > 3.0:
                    last_tool, last_ping = str(tool), time.time()
                    _messenger_post(name, f"инструмент: [cyan]{escape(last_tool)}[/cyan]", style="cyan",
                                    badge="⚙", markup=True)
            except Exception:
                last_msg = line
        rc = proc.wait()
    except KeyboardInterrupt:
        rec["stop"].set()
        try:
            if proc.poll() is None and os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                               capture_output=True, creationflags=0x08000000)
            elif proc.poll() is None:
                proc.kill()
        except Exception:
            pass
        rc = -2
    finally:
        rec["proc"] = None

    sec = int(time.time() - t0)
    blob = "\n".join(stream)
    low = (blob + " " + last_msg).lower()
    is_limit = rc != 0 and any(k in low for k in
                               ("free-limit", "limit reached", "rate_limit", "rate limit", "quota", "429"))
    _worker_log(rec, blob)

    if rec["stop"].is_set() or rc == -2:
        _messenger_post(name, "Остановлен.", style="yellow", badge="⏹")
    elif is_limit:
        fname = _queue_offline(rec, "лимит API", blob)
        rec["limit_hit"] = True
        _messenger_post(name, f"Лимит API → задача сохранена в {fname}", style="yellow", badge="⏳")
        log_perepiska(rec["cwd"], f"{name} (VozduxCMD)", "в очереди (лимит API)", f"{fname}: {rec['task'][:140]}")
    else:
        summary = (last_msg or rec["task"] or "готово")[:150]
        ok = rc == 0
        _messenger_post(name, f"({sec}с): {summary}", style="bright_green" if ok else "red",
                        badge="✔" if ok else "❌")
        log_perepiska(rec["cwd"], f"{name} (VozduxCMD)", "сделано" if ok else "отменено",
                      (last_msg or rec["task"])[:220])
    return rc, last_msg

def _worker_thread(rec: dict) -> None:
    with _WORKERS_LOCK:
        rec["alive"] = True
    try:
        while not rec["stop"].is_set():
            with _WORKERS_LOCK:
                addon = rec["queue"].popleft() if rec["queue"] else None
                if addon is not None:
                    rec["history"].append(addon)
            if addon is None and rec["done_once"]:
                break
            _run_once(rec)
            rec["done_once"] = True
            if rec["stop"].is_set() or rec["limit_hit"]:
                break
    except Exception as e:
        _messenger_post(rec["name"], f"Сбой воркера: {type(e).__name__}: {e}", style="red", badge="❌")
    finally:
        restart = False
        with _WORKERS_LOCK:
            rec["alive"] = False
            rec["proc"] = None
            if rec["queue"] and not rec["stop"].is_set():
                rec["alive"] = True
                restart = True
        if not restart:
            _messenger_post(rec["name"], f"Свободен — жду oc dop \"…\" {rec['idx']}", style="dim", badge="💤")
        else:
            threading.Thread(target=_worker_thread, args=(rec,), daemon=True,
                             name=f"vozdux-worker-{rec['idx']}").start()

def start_quest_bg(task: str, n_workers: int, cwd: Path, model: str | None = None) -> int:
    """Запустить `oc quest` в фоне: терминал остаётся живым, воркеры пишут в ленту."""
    cfg = load_config()
    n = max(1, min(6, int(n_workers or cfg.get("ai_workers", 3))))
    model = model or (cfg.get("ai_model") or None)
    m_info = f", модель: {model}" if model else ""
    log_perepiska(cwd, "Admin (VozduxCMD)", "в работе", f"oc quest: {task} (воркеров: {n}{m_info})")
    _messenger_post("Вы → Квест", f'"{task}" — воркеров: {n}{m_info}', style="bold bright_green", badge="📨")
    subtasks = _split_task(task, n, cwd)
    for idx, sub in zip(_worker_free_slots(n), subtasks):
        rec = _new_worker(idx, sub, cwd, model)
        threading.Thread(target=_worker_thread, args=(rec,), daemon=True,
                         name=f"vozdux-worker-{idx}").start()
    return n

def _enqueue_message(rec: dict, text: str) -> None:
    """Положить дополнение в очередь воркера; при простое — поднять его заново."""
    start = False
    with _WORKERS_LOCK:
        rec["queue"].append(text)
        if not rec["alive"]:
            rec["alive"] = True
            start = True
    if start:
        threading.Thread(target=_worker_thread, args=(rec,), daemon=True,
                         name=f"vozdux-worker-{rec['idx']}").start()

def send_to_workers(text: str, target: int | None, cwd: Path) -> int:
    """`oc dop "текст" [N]`: дополнение всем агентам или конкретному по номеру."""
    text = (text or "").strip()
    if not text:
        _messenger_post("Система", 'Пустое сообщение — формат: oc dop "текст" [номер агента]',
                        style="yellow", badge="⚠")
        return 0
    cfg = load_config()
    model = cfg.get("ai_model") or None
    with _WORKERS_LOCK:
        known = sorted(_WORKERS)
    if not known:
        rec = _new_worker(1, "", cwd, model)
        _messenger_post("Система", "Активных агентов нет — поднимаю Worker 1 под это сообщение",
                        style="yellow", badge="⚠")
        _enqueue_message(rec, text)
        _messenger_post("Вы → Worker 1", text, style="bold bright_green", badge="📨")
        return 1
    if target is not None:
        if target not in _WORKERS:
            _messenger_post("Система", f"Нет агента {target}. Есть: {', '.join(map(str, known))}",
                            style="yellow", badge="⚠")
            return 0
        targets = [target]
    else:
        targets = known

    label = "всем" if target is None else f"Worker {target}"
    _messenger_post(f"Вы → {label}", text, style="bold bright_green", badge="📨")
    for idx in targets:
        _enqueue_message(_WORKERS[idx], text)
    return len(targets)

WORKSPACE_DIR = Path(r"C:\Users\lemonchik377\Documents\Проект по умолчанию")
SCRIPT_DIR = Path(__file__).resolve().parent
if not WORKSPACE_DIR.exists():
    WORKSPACE_DIR = Path.cwd() if (Path.cwd() / "AGENTS.md").exists() else SCRIPT_DIR

CONFIG_FILE = SCRIPT_DIR / "vozdux_config.json"
DEFAULT_CONFIG = {"auto_ai": True, "ai_workers": 3, "max_local_fixes": 3, "ai_model": ""}

def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
    except Exception:
        pass
    return cfg

def save_config(cfg: dict) -> None:
    try:
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        console.print(f"[red]Не удалось сохранить конфиг: {e}[/red]")

def _pending_dir() -> Path:
    d = WORKSPACE_DIR / "pending_fixes"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        d = SCRIPT_DIR / "pending_fixes"
        d.mkdir(parents=True, exist_ok=True)
    return d

BANNER = r"""
██╗   ██╗ ██████╗ ███████╗██████╗ ██╗   ██╗██╗  ██╗ ██████╗███╗   ███╗██████╗ 
██║   ██║██╔═══██╗╚══███╔╝██╔══██╗██║   ██║╚██╗██╔╝██╔════╝████╗ ████║██╔══██╗
██║   ██║██║   ██║  ███╔╝ ██║  ██║██║   ██║ ╚███╔╝ ██║     ██╔████╔██║██║  ██║
╚██╗ ██╔╝██║   ██║ ███╔╝  ██║  ██║██║   ██║ ██╔██╗ ██║     ██║╚██╔╝██║██║  ██║
 ╚████╔╝ ╚██████╔╝███████╗██████╔╝╚██████╔╝██╔╝ ██╗╚██████╗██║ ╚═╝ ██║██████╔╝
  ╚═══╝   ╚═════╝ ╚══════╝╚═════╝  ╚═════╝ ╚═╝  ╚═╝ ╚═════╝╚═╝     ╚═╝╚═════╝ """

def ensure_workspace(cwd: Path = WORKSPACE_DIR):
    try:
        WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    agents = WORKSPACE_DIR / "AGENTS.md"
    if not agents.exists():
        agents.write_text("# Правила проекта (VozduxCMD)\n\n- Пиши чистый модульный код.\n- Фиксируй итоги в `perepiska.md`.\n", encoding="utf-8")
    chat = WORKSPACE_DIR / "perepiska.md"
    if not chat.exists():
        chat.write_text("# Переписка AI-воркеров\n\n## Записи\n\n", encoding="utf-8")

def log_perepiska(cwd: Path, author: str, status: str, text: str) -> Path | None:
    """Добавить запись сверху раздела «## Записи». Возвращает путь или None."""
    ensure_workspace(cwd)
    chat = WORKSPACE_DIR / "perepiska.md"
    dt = datetime.now().strftime("%Y-%m-%d %H:%M")
    text = " ".join(str(text).split())
    entry = f"- [{dt}] **{author}** ({status}): {text}\n\n"
    try:
        txt = chat.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    if "## Записи" in txt:
        head, _, rest = txt.partition("## Записи")
        rest = rest.lstrip("\n")
        new_txt = f"{head}## Записи\n\n{entry}{rest}"
    else:
        new_txt = txt.rstrip() + f"\n\n## Записи\n\n{entry}"
    try:
        chat.write_text(new_txt, encoding="utf-8")
        return chat
    except Exception:
        return None

_CLI_CACHE: dict[str, str | None] = {}

def find_ai_cli() -> str | None:
    """Найти AI CLI. Результат кэшируется, чтобы не сканировать AppData каждый раз."""
    if "cli" in _CLI_CACHE:
        return _CLI_CACHE["cli"]
    found = None
    for name in ("opencode-cli", "opencode", "claude", "aider"):
        hit = shutil.which(name)
        if hit:
            found = hit
            break
    if not found and os.name == "nt":
        home = Path.home()
        roots = [
            home / "AppData/Roaming/ai.opencode.desktop/cli",
            home / "AppData/Local/ai.opencode.desktop/cli",
            home / "AppData/Local/Programs/opencode",
            home / ".opencode/bin",
        ]
        hits: list[Path] = []
        for root in roots:
            try:
                if root.exists():
                    hits.extend(root.rglob("opencode-cli.exe"))
            except Exception:
                continue
        if hits:
            found = str(max(hits, key=lambda p: p.stat().st_mtime))
    _CLI_CACHE["cli"] = found
    return found

def _cli_args(cli: str, prompt: str, model: str | None) -> list[str]:
    """Собрать аргументы запуска для конкретного AI CLI."""
    name = Path(cli).name.lower()
    if "opencode" in name:
        args = [cli, "run", "--format", "json", "--auto"]
        if model:
            args.extend(["-m", model])
        args.append(prompt)
        return args
    if "claude" in name:
        args = [cli, "-p", prompt]
        if model:
            args.extend(["--model", model])
        return args
    if "aider" in name:
        args = [cli, "--message", prompt, "--yes"]
        if model:
            args.extend(["--model", model])
        return args
    args = [cli, "run", prompt]
    if model:
        args.extend(["-m", model])
    return args

def has_internet() -> bool:
    import socket
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=1.2).close()
        return True
    except Exception:
        return False

def _split_task(task: str, n: int, cwd: Path) -> list[str]:
    """Разбить задачу на подзадачи без поломки чисел вроде «0.5» и «1.2.3»."""
    parts = [s.strip(" -\t") for s in re.split(r"[;\n]+", task) if s.strip(" -\t")]
    if len(parts) < n:
        numbered = [s.strip() for s in re.split(r"(?:^|\n)\s*\d{1,2}[).]\s+", task) if s.strip()]
        if len(numbered) >= n:
            parts = numbered
    if len(parts) >= n:
        return parts[:n]
    return [f"Часть {i+1}/{n} задачи ({cwd}): {task}" for i in range(n)]

def run_oc_quest(task: str, n_workers: int, cwd: Path, model: str | None = None) -> bool:
    cfg = load_config()
    n = max(1, min(6, int(n_workers or cfg.get("ai_workers", 3))))
    model = model or (cfg.get("ai_model") or None)
    m_info = f", модель: {model}" if model else ""
    log_perepiska(cwd, "Admin (VozduxCMD)", "в работе", f"oc quest: {task} (воркеров: {n}{m_info})")
    subtasks = _split_task(task, n, cwd)
    cli = find_ai_cli() if has_internet() else None
    statuses = ["ожидание..." for _ in range(n)]; start_times = [time.time() for _ in range(n)]; done_flags = [False for _ in range(n)]
    active_procs: list[subprocess.Popen] = []
    cancel_event = threading.Event()
    lock = threading.Lock()

    def _kill_all_workers():
        cancel_event.set()
        with lock:
            procs_copy = list(active_procs)
            for i in range(n):
                if not done_flags[i]:
                    done_flags[i] = True
                    statuses[i] = "остановлено (Ctrl+C)"
        for pr in procs_copy:
            try:
                if pr.poll() is None:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pr.pid)], capture_output=True, creationflags=0x08000000)
                    else:
                        pr.kill()
            except Exception:
                pass

    def _make_table() -> Table:
        tbl = Table(box=box.ROUNDED, border_style="bright_cyan", expand=True)
        tbl.add_column("Узел", style="bold cyan", width=16)
        tbl.add_column("Состояние / Задача", style="white")
        m_lbl = f" -m {model}" if model else ""
        tbl.add_row(Text("[Admin]", style="bold cyan"), Text(f'oc quest "{task}" {n}{m_lbl}', style="bold"))
        tbl.add_row(Text("[orkestrator]", style="bold yellow"), f"[yellow]делю на {n}[/yellow]")
        with lock:
            for i, st in enumerate(statuses):
                style = "green" if "готово" in st else ("yellow" if "офлайн" in st or "работа" in st or "ожидание" in st else "red")
                el = int(time.time() - start_times[i]) if not done_flags[i] else 0
                prefix = f"[{el}с] " if not done_flags[i] else ""
                tbl.add_row(Text(f"[worker {i+1}]", style="bold cyan"), Text(prefix + st, style=style))
        return tbl

    def _queue_offline(idx: int, sub: str, reason: str, log_text: str = "") -> str:
        d = _pending_dir()
        stamp = datetime.now().strftime("%H%M%S")
        f = d / f"cmd_worker_{idx+1}_{stamp}.md"
        f.write_text(
            f"# Офлайн-задача Worker {idx+1} ({reason})\n\n{sub}\n\n## Вывод CLI\n\n```\n{log_text[:4000]}\n```\n",
            encoding="utf-8",
        )
        return f.name

    def _worker(idx: int, sub: str):
        if cancel_event.wait(idx * 1.2):
            with lock: done_flags[idx] = True; statuses[idx] = "остановлено (Ctrl+C)"
            return
        if cancel_event.is_set():
            with lock: done_flags[idx] = True; statuses[idx] = "остановлено (Ctrl+C)"
            return
        t_start = time.time()
        with lock: statuses[idx] = "запуск CLI (0с)..."
        if not cli:
            if cancel_event.wait(0.35 * (idx + 1)):
                with lock: done_flags[idx] = True; statuses[idx] = "остановлено (Ctrl+C)"
                return
            name = _queue_offline(idx, sub, "нет AI CLI / офлайн")
            with lock: done_flags[idx] = True; statuses[idx] = f"офлайн-очередь -> {name}"
            return
        try:
            prompt = (
                f"Прочитай AGENTS.md и perepiska.md. Рабочая папка: {cwd}. Выполни строго свою часть:\n{sub}\n\n"
                f"Ничего не выдумывай: проверь результат запуском/чтением файлов. "
                f"В конце допиши краткий отчёт в самый верх ## Записи файла perepiska.md."
            )
            cmd_args = _cli_args(cli, prompt, model)
            proc = subprocess.Popen(
                cmd_args,
                cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="ignore", bufsize=1, creationflags=0x08000000
            )
            with lock: active_procs.append(proc)
            last_msg = ""
            stream_buf: deque[str] = deque(maxlen=400)
            for line in (proc.stdout or []):
                if cancel_event.is_set():
                    break
                sec = int(time.time() - t_start)
                line = line.strip()
                if not line: continue
                stream_buf.append(line)
                try:
                    ev = json.loads(line)
                    part = ev.get("part") if isinstance(ev.get("part"), dict) else {}
                    txt = ev.get("error") or ev.get("message") or ev.get("text") or part.get("text") or ev.get("tool") or ev.get("type") or ""
                    if txt:
                        last_msg = " ".join(str(txt).split())
                        with lock: statuses[idx] = f"[{sec}с] {last_msg[:68]}"
                except Exception:
                    with lock: statuses[idx] = f"[{sec}с] {line[:68]}"
            rc = proc.wait()
            sec = int(time.time() - t_start)
            blob = "\n".join(stream_buf).lower()
            is_limit = rc != 0 and any(k in blob for k in ("free-limit", "limit reached", "rate_limit", "rate limit", "quota", "429"))
            logs_dir = _pending_dir() / "logs"
            try:
                logs_dir.mkdir(parents=True, exist_ok=True)
                (logs_dir / f"worker_{idx+1}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log").write_text("\n".join(stream_buf), encoding="utf-8", errors="replace")
            except Exception:
                pass
            if cancel_event.is_set():
                with lock:
                    done_flags[idx] = True
                    statuses[idx] = "остановлено (Ctrl+C)"
            elif is_limit:
                name = _queue_offline(idx, sub, "лимит API", "\n".join(stream_buf))
                with lock:
                    done_flags[idx] = True
                    statuses[idx] = f"лимит API -> офлайн ({name})"
                log_perepiska(cwd, f"Worker {idx+1} (VozduxCMD)", "в очереди (лимит API)", f"{name}: {sub[:140]}")
            else:
                summary = last_msg[:85] if last_msg else sub[:70]
                with lock:
                    done_flags[idx] = True
                    statuses[idx] = f"готово ({sec}с): {summary}" if rc == 0 else f"код {rc} ({sec}с): {summary}"
                log_perepiska(cwd, f"Worker {idx+1} (VozduxCMD)", "сделано" if rc == 0 else "отменено", last_msg[:220] or sub[:120])
        except Exception as e:
            with lock: done_flags[idx] = True; statuses[idx] = f"ошибка ({type(e).__name__}: {str(e)[:50]})"

    with Live(_make_table(), console=console, refresh_per_second=8, transient=False) as live:
        def _ticker():
            while not all(done_flags):
                live.update(_make_table()); time.sleep(0.12)
            live.update(_make_table())
        t_ui = threading.Thread(target=_ticker, daemon=True)
        t_ui.start()
        try:
            with ThreadPoolExecutor(max_workers=n) as pool:
                futs = [pool.submit(_worker, i, subtasks[i]) for i in range(n)]
                for f in futs: f.result()
        except KeyboardInterrupt:
            _kill_all_workers()
        finally:
            t_ui.join(timeout=1)
            live.update(_make_table())
    if cancel_event.is_set():
        return False
    return all(("готово" in st) or ("офлайн" in st) for st in statuses)

def _view_file(cur: Path, msvcrt):
    """Просмотр файла из командера: текст с прокруткой или дамп строк бинарника."""
    raw_bytes = cur.read_bytes()[:8192]
    if b"\x00" in raw_bytes:
        console.clear()
        sz_kb = round(cur.stat().st_size / 1024, 1)
        strs = [m.decode("ascii", "ignore") for m in re.findall(b"[\x20-\x7e]{5,}", raw_bytes)][:18]
        info = (f"[bold yellow]Бинарный файл ({cur.suffix or 'bin'})[/bold yellow] • Размер: {sz_kb} КБ\n\n"
                f"[dim]Найденные ASCII-строки в заголовке:[/dim]\n" + "\n".join(f"  • {s}" for s in strs))
        console.print(Panel(info, title=f"[bold bright_cyan]{cur.name}[/bold bright_cyan]",
                            subtitle="[dim]Любая клавиша: назад[/dim]", border_style="yellow"))
        msvcrt.getch()
        return
    from rich.syntax import Syntax
    all_lines = cur.read_text(encoding="utf-8", errors="replace").splitlines() or [""]
    ext = cur.suffix.lstrip(".") or "txt"
    offset = 0
    while True:
        page_h = max(12, shutil.get_terminal_size((100, 25)).lines - 6)
        sys.stdout.write("\033[H\033[J")
        sys.stdout.flush()
        chunk = "\n".join(all_lines[offset : offset + page_h])
        syn = Syntax(chunk, ext, theme="monokai", line_numbers=True, start_line=offset + 1, word_wrap=True)
        console.print(Panel(syn,
                            title=f"[bold bright_cyan]{cur.name}[/bold bright_cyan] [dim](строки {offset+1}-{min(len(all_lines), offset+page_h)} из {len(all_lines)})[/dim]",
                            subtitle="[dim]↑/↓: прокрутка | E: открыть в Блокноте | Esc/Enter: назад[/dim]", border_style="cyan"), end="")
        act = msvcrt.getch()
        if act in (b"e", b"E", b"\x93", b"\xe3"):
            subprocess.Popen(["notepad.exe", str(cur)])
            break
        elif act in (b"\x00", b"\xe0"):
            arrow = msvcrt.getch()
            if arrow == b"H":
                offset = max(0, offset - 5)
            elif arrow == b"P":
                offset = min(max(0, len(all_lines) - page_h), offset + 5)
        else:
            break

def run_commander(left_start: Path, right_start: Path):
    import msvcrt
    l_dir, r_dir = left_start.resolve(), right_start.resolve()
    side, l_idx, r_idx = 0, 0, 0

    def _build_ui() -> Panel:
        nonlocal l_idx, r_idx
        term_sz = shutil.get_terminal_size((100, 25))
        def _list(p: Path):
            res = [p.parent] if p.parent != p else []
            try: res += sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
            except Exception: pass
            return res
        l_items, r_items = _list(l_dir), _list(r_dir)
        l_idx = min(l_idx, max(0, len(l_items) - 1))
        r_idx = min(r_idx, max(0, len(r_items) - 1))

        def _pane(title: Path, items: list[Path], idx: int, active: bool) -> Table:
            page_sz = max(8, term_sz.lines - 9)
            start = max(0, idx - page_sz + 1) if idx >= page_sz else 0
            visible = items[start : start + page_sz]
            max_t = max(18, (term_sz.columns // 2) - 16)
            t_str = str(title)
            if len(t_str) > max_t:
                t_str = "..." + t_str[-(max_t - 3):]
            t = Table(title=f"{t_str} [{idx+1}/{len(items)}]", title_style="bold bright_green" if active else "dim", box=box.ROUNDED, border_style="bright_cyan" if active else "dim", expand=True)
            t.add_column("Имя", ratio=3); t.add_column("Размер", justify="right", width=10)
            for offset, it in enumerate(visible):
                r_i = start + offset
                is_up = (r_i == 0 and it == title.parent and title.parent != title)
                lbl = "📁 .." if is_up else (f"📁 {it.name}" if it.is_dir() else f"📄 {it.name}")
                try:
                    sz = "<DIR>" if (is_up or it.is_dir()) else f"{it.stat().st_size // 1024} КБ"
                except Exception:
                    sz = "?"
                if active and r_i == idx:
                    t.add_row(f"[black on bright_cyan] {lbl} [/black on bright_cyan]", f"[black on bright_cyan]{sz}[/black on bright_cyan]")
                else:
                    t.add_row(lbl, f"[dim]{sz}[/dim]")
            return t

        grid = Table.grid(expand=True); grid.add_column(ratio=1); grid.add_column(ratio=1)
        grid.add_row(_pane(l_dir, l_items, l_idx, side == 0), _pane(r_dir, r_items, r_idx, side == 1))
        return Panel(grid, title="[bold bright_cyan]VOZDUX COMMANDER[/bold bright_cyan]", subtitle="[dim]Tab: панель | Enter: открыть | F4: в проводнике | F5: копировать | F6: код | F7: папка | Esc: выход[/dim]", border_style="cyan")

    with Live(_build_ui(), console=console, screen=True, auto_refresh=False) as live:
        while True:
            live.update(_build_ui(), refresh=True)
            def _cur_items():
                p = l_dir if side == 0 else r_dir
                res = [p.parent] if p.parent != p else []
                try: res += sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
                except Exception: pass
                return res

            ch = msvcrt.getch()
            if ch in (b"\x1b", b"\x03"):
                break
            elif ch == b"\t":
                side = 1 - side
            elif ch == b"\r":
                items = _cur_items()
                idx = l_idx if side == 0 else r_idx
                if items:
                    cur = items[min(idx, len(items) - 1)]
                    if cur.is_dir():
                        if side == 0: l_dir, l_idx = cur, 0
                        else: r_dir, r_idx = cur, 0
                    else:
                        os.startfile(str(cur))
            elif ch in (b"\x00", b"\xe0"):
                k = msvcrt.getch()
                items = _cur_items()
                if k == b"H":
                    if side == 0: l_idx = max(0, l_idx - 1)
                    else: r_idx = max(0, r_idx - 1)
                elif k == b"P":
                    if side == 0: l_idx = min(max(0, len(items) - 1), l_idx + 1)
                    else: r_idx = min(max(0, len(items) - 1), r_idx + 1)
                elif k == b"?":  # F5 — копировать
                    if items:
                        src = items[min(l_idx if side == 0 else r_idx, len(items) - 1)]
                        dst_dir = r_dir if side == 0 else l_dir
                        if src.exists() and src != src.parent:
                            dst = dst_dir / src.name
                            try:
                                if src.is_dir():
                                    shutil.copytree(src, dst, dirs_exist_ok=True)
                                else:
                                    shutil.copy2(src, dst)
                            except Exception as e:
                                console.print(f"[red]Копирование не удалось: {e}[/red]")
                elif k == b"A":  # F7 — новая папка
                    live.stop()
                    try:
                        name = console.input("[bold cyan]Имя новой папки:[/bold cyan] ").strip()
                        if name:
                            ((l_dir if side == 0 else r_dir) / name).mkdir(parents=True, exist_ok=True)
                    except (KeyboardInterrupt, EOFError):
                        pass
                    finally:
                        live.start()
                elif k == b">":  # F4 — показать в проводнике
                    if items:
                        cur = items[min(l_idx if side == 0 else r_idx, len(items) - 1)]
                        if cur.exists():
                            try:
                                subprocess.Popen(["explorer", "/select,", str(cur)])
                            except Exception as e:
                                console.print(f"[red]Проводник не открылся: {e}[/red]")
                elif k == b"@":  # F6 — просмотр
                    if items:
                        cur = items[min(l_idx if side == 0 else r_idx, len(items) - 1)]
                        if cur.exists() and cur.is_file():
                            live.stop()
                            try:
                                _view_file(cur, msvcrt)
                            except Exception as e:
                                console.print(f"[red]Не удалось открыть {cur.name}: {e}[/red]")
                                time.sleep(1)
                            finally:
                                live.start()


COMMANDS = ['oc quest "', 'oc dop "', "mc", "chat", "stats", "gui", "help", "cd ", "cls", "restart",
            "exit", "fix", "autofix", "errors", "version"]

def _get_clipboard_text() -> str:
    if os.name != "nt":
        return ""
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.OpenClipboard.restype = wintypes.BOOL
    u32.GetClipboardData.argtypes = [wintypes.UINT]
    u32.GetClipboardData.restype = wintypes.HANDLE
    u32.CloseClipboard.restype = wintypes.BOOL
    k32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    k32.GlobalUnlock.restype = wintypes.BOOL
    if not u32.OpenClipboard(None):
        return ""
    try:
        handle = u32.GetClipboardData(13)
        if not handle:
            return ""
        ptr = k32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            k32.GlobalUnlock(handle)
    finally:
        u32.CloseClipboard()

def parse_oc_quest(raw: str) -> tuple[str, int | None, str | None] | None:
    """Разобрать `oc quest "текст" [N] [-m модель]` в любом порядке.

    Возвращает (текст, воркеры, модель) или None, если это не oc quest.
    """
    m = re.match(r"^\s*(?:oc|ос)\s*(?:quest|квест)(?=\s|\"|$)", raw, re.I)
    if not m:
        return None
    rest = raw[m.end():].strip()
    model = None
    mm = re.search(r"(?:^|\s)(?:-m|--model)\s+(\S+)", rest)
    if mm:
        model = mm.group(1).strip('"\'')
        rest = (rest[:mm.start()] + " " + rest[mm.end():]).strip()
    workers = None
    mn = re.search(r"(?:^|\s)(\d{1,2})\s*$", rest)
    if mn:
        workers = max(1, min(6, int(mn.group(1))))
        rest = rest[:mn.start()].strip()
    body = rest.strip()
    if len(body) >= 2 and body.startswith('"') and body.endswith('"'):
        body = body[1:-1]
    elif body.startswith('"'):
        body = body[1:]
    elif body.endswith('"'):
        body = body[:-1]
    return body.strip(), workers, model

def parse_oc_dop(raw: str) -> tuple[str, int | None] | None:
    """Разобрать `oc dop "текст" [N]`: дополнение всем или агенту номер N."""
    m = re.match(r"^\s*(?:oc|ос)\s*(?:dop|доп)(?=\s|\"|$)", raw, re.I)
    if not m:
        return None
    rest = raw[m.end():].strip()
    target = None
    mn = re.search(r"(?:^|\s)(\d{1,2})\s*$", rest)
    if mn:
        target = max(1, min(12, int(mn.group(1))))
        rest = rest[:mn.start()].strip()
    body = rest.strip()
    if len(body) >= 2 and body.startswith('"') and body.endswith('"'):
        body = body[1:-1]
    elif body.startswith('"'):
        body = body[1:]
    elif body.endswith('"'):
        body = body[:-1]
    return body.strip(), target

def _fix_command_syntax(text: str) -> str:
    if "\n" in text and any(k in text for k in ("@'", '@"', "$", "|", ";")):
        return text.strip()
    if "@'" in text or '@"' in text:
        return text.strip()
    if "\n" in text and not text.lstrip().lower().startswith(("oc ", "oc\n", "ос ")): return text.strip()
    s = re.sub(r"[\r\n\t]+", " ", text).strip()
    if not s:
        return ""
    if any(sym in s for sym in ("|", ";", "$", "=")):
        return s

    out: list[str] = []
    in_quote: str | None = None
    escaped = False
    stack: list[str] = []
    pairs = {"(": ")", "[": "]", "{": "}"}
    closing = {")": "(", "]": "[", "}": "{"}

    for ch in s:
        if in_quote:
            if ch == " " and out and out[-1] == " ":
                continue
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue

        if ch in ('"', "'"):
            in_quote = ch
            escaped = False
            out.append(ch)
        elif ch == " ":
            if out and out[-1] != " ":
                out.append(" ")
        elif ch in pairs:
            out.append(ch)
            stack.append(pairs[ch])
        elif ch in closing:
            if out and out[-1] == " ":
                out.pop()
            if stack and stack[-1] == ch:
                stack.pop()
                out.append(ch)
            elif not stack:
                continue
            else:
                out.append(ch)
        else:
            out.append(ch)

    res = "".join(out).strip()
    if in_quote:
        res += in_quote
    while stack:
        res += stack.pop()

    res = re.sub(
        r'^(?:oc|ос)\s*(?:q[a-z]{2,5}|квест)(?=\s|"|$)',
        'oc quest',
        res,
        count=1,
        flags=re.I
    )
    if re.match(r'^(?:oc|ос)\s*(?:quest|квест)\b', res, re.I):
        parsed = parse_oc_quest(res)
        if parsed and parsed[0]:
            body, num, mod = parsed
            res = f'oc quest "{body.replace(chr(34), chr(39))}"'
            if num:
                res += f" {num}"
            if mod:
                res += f" -m {mod}"
    res = re.sub(
        r'^(?:oc|ос)\s*(?:dop|доп)(?=\s|"|$)',
        'oc dop',
        res,
        count=1,
        flags=re.I
    )
    if re.match(r'^oc\s+dop\b', res, re.I):
        parsed_dop = parse_oc_dop(res)
        if parsed_dop and parsed_dop[0]:
            body, tgt = parsed_dop
            res = f'oc dop "{body.replace(chr(34), chr(39))}"' + (f" {tgt}" if tgt else "")
    return res

CMD_HINTS = [
    ("oc quest", 'oc quest "<\u0437\u0430\u0434\u0430\u0447\u0430>" [1..6] [-m \u043c\u043e\u0434\u0435\u043b\u044c]', "\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c AI-\u0432\u043e\u0440\u043a\u0435\u0440\u043e\u0432 \u0432 \u0444\u043e\u043d\u0435 (\u043b\u0435\u043d\u0442\u0430 \u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0439)"),
    ("oc dop", 'oc dop "\u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435" [\u043d\u043e\u043c\u0435\u0440]', "\u0414\u043e\u043f\u043e\u043b\u043d\u0438\u0442\u044c \u0432\u0441\u0435\u0445 \u0430\u0433\u0435\u043d\u0442\u043e\u0432 \u0438\u043b\u0438 \u043e\u0434\u043d\u043e\u0433\u043e \u043f\u043e \u043d\u043e\u043c\u0435\u0440\u0443"),
    ("mc", "mc", "\u0414\u0432\u0443\u0445\u043f\u0430\u043d\u0435\u043b\u044c\u043d\u044b\u0439 \u0444\u0430\u0439\u043b\u043e\u0432\u044b\u0439 \u043c\u0435\u043d\u0435\u0434\u0436\u0435\u0440 (F4/F5/F6/F7)"),
    ("chat", "chat", "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u043f\u043e\u0441\u043b\u0435\u0434\u043d\u0438\u0435 \u0437\u0430\u043f\u0438\u0441\u0438 perepiska.md"),
    ("stats", "stats", "\u0421\u0442\u0430\u0442\u0438\u0441\u0442\u0438\u043a\u0430 \u0447\u0430\u0441\u043e\u0432 \u0438 \u043f\u043e\u043b\u0438\u0433\u043e\u043d\u0430 \u0438\u0437 VozduxGUI"),
    ("gui", "gui", "\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c \u0433\u0440\u0430\u0444\u0438\u0447\u0435\u0441\u043a\u0438\u0439 \u043b\u0430\u0443\u043d\u0447\u0435\u0440 VozduxGUI"),
    ("cd", "cd <\u043f\u0443\u0442\u044c>", "\u041f\u0435\u0440\u0435\u0439\u0442\u0438 \u0432 \u0443\u043a\u0430\u0437\u0430\u043d\u043d\u0443\u044e \u043f\u0430\u043f\u043a\u0443"),
    ("cls", "cls", "\u041e\u0447\u0438\u0441\u0442\u0438\u0442\u044c \u044d\u043a\u0440\u0430\u043d \u0442\u0435\u0440\u043c\u0438\u043d\u0430\u043b\u0430"),
    ("restart", "restart", "\u041f\u0435\u0440\u0435\u0437\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c VozduxCMD \u0441 \u043d\u043e\u0432\u044b\u043c \u043a\u043e\u0434\u043e\u043c"),
    ("help", "help", "\u0421\u043f\u0438\u0441\u043e\u043a \u0432\u0441\u0435\u0445 \u0432\u0441\u0442\u0440\u043e\u0435\u043d\u043d\u044b\u0445 \u043a\u043e\u043c\u0430\u043d\u0434"),
    ("fix", "fix [\u0442\u0435\u043a\u0441\u0442]", "\u041e\u0442\u043f\u0440\u0430\u0432\u0438\u0442\u044c \u043f\u043e\u0441\u043b\u0435\u0434\u043d\u044e\u044e/\u0441\u0432\u043e\u044e \u043e\u0448\u0438\u0431\u043a\u0443 \u0432 \u0430\u0432\u0442\u043e\u043b\u0435\u0447\u0435\u043d\u0438\u0435"),
    ("autofix", "autofix", "\u0412\u043a\u043b/\u0432\u044b\u043a\u043b \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0443\u044e \u043e\u0442\u043f\u0440\u0430\u0432\u043a\u0443 \u043e\u0448\u0438\u0431\u043e\u043a \u0432 AI"),
    ("errors", "errors", "\u041f\u043e\u0441\u043b\u0435\u0434\u043d\u044f\u044f \u043f\u0435\u0440\u0435\u0445\u0432\u0430\u0447\u0435\u043d\u043d\u0430\u044f \u043e\u0448\u0438\u0431\u043a\u0430 \u0438 \u0435\u0451 \u0434\u0438\u0430\u0433\u043d\u043e\u0437"),
    ("version", "version", "\u0412\u0435\u0440\u0441\u0438\u044f VozduxCMD"),
    ("exit", "exit", "\u0417\u0430\u043a\u0440\u044b\u0442\u044c \u0442\u0435\u0440\u043c\u0438\u043d\u0430\u043b"),
]

def _get_live_hint(full_text: str, cwd: Path) -> Text | None:
    s = full_text.lstrip()
    if not s or "\n" in s:
        return None
    low = s.lower()

    if re.match(r"^(?:oc|\u043e\u0441)\s*(?:q[a-z]{2,5}|\u043a\u0432\u0435\u0441\u0442)(?=\s|\x22|$)", s, re.I) and not low.startswith("oc quest"):
        return Text("  \u21b3 \u26a0 \u041e\u043f\u0435\u0447\u0430\u0442\u043a\u0430 \u0432 \u043a\u043e\u043c\u0430\u043d\u0434\u0435 \u2014 Enter \u0438\u0441\u043f\u0440\u0430\u0432\u0438\u0442 \u043d\u0430 oc quest", style="bold red")
    if s.count('"') % 2 != 0:
        return Text('  \u21b3 \u26a0 \u041d\u0435\u0437\u0430\u043a\u0440\u044b\u0442\u0430\u044f \u043a\u0430\u0432\u044b\u0447\u043a\u0430 " (Enter \u0437\u0430\u043a\u0440\u043e\u0435\u0442 \u0430\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0438)', style="yellow")

    if low.startswith("cd ") and "\n" not in full_text:
        raw_p = s[3:].strip().strip('"')
        base_p = Path(raw_p) if os.path.isabs(raw_p) else (cwd / raw_p)
        parent = base_p if raw_p.endswith(("\\", "/")) or not raw_p else base_p.parent
        pref = "" if (raw_p.endswith(("\\", "/")) or not raw_p) else base_p.name.lower()
        if parent.exists() and parent.is_dir():
            dirs = [d.name for d in sorted(parent.iterdir(), key=lambda x: x.name.lower()) if d.is_dir() and d.name.lower().startswith(pref)][:4]
            if dirs:
                return Text(f"  \u21b3 \u041f\u0430\u043f\u043a\u0438 [Tab]: {' | '.join(dirs)}", style="dim cyan")
        return None

    if low.startswith("oc quest"):
        if re.search(r"(?:^|\s)(?:-m|--model)\s*$", low):
            return Text("  \u21b3 \u041c\u043e\u0434\u0435\u043b\u044c: \u0443\u043a\u0430\u0436\u0438\u0442\u0435 ID \u043c\u043e\u0434\u0435\u043b\u0438 (\u043d\u0430\u043f\u0440\u0438\u043c\u0435\u0440: openrouter/google/gemini-2.0-flash-exp:free)", style="dim yellow")
        if '"' not in s:
            return Text('  \u21b3 \u0424\u043e\u0440\u043c\u0430\u0442: oc quest "\u0442\u0435\u043a\u0441\u0442 \u0437\u0430\u0434\u0430\u0447\u0438" [\u0432\u043e\u0440\u043a\u0435\u0440\u044b 1..6] [-m \u043c\u043e\u0434\u0435\u043b\u044c]', style="dim cyan")
        return Text("  \u21b3 [Tab] \u0430\u0432\u0442\u043e\u0434\u043e\u043f\u043e\u043b\u043d\u0435\u043d\u0438\u0435 | [Shift+Enter] \u043d\u043e\u0432\u0430\u044f \u0441\u0442\u0440\u043e\u043a\u0430 | [Enter] \u0437\u0430\u043f\u0443\u0441\u043a", style="dim")

    if low.startswith("oc dop"):
        if '"' not in s:
            return Text('  \u21b3 \u0424\u043e\u0440\u043c\u0430\u0442: oc dop "\u0441\u043e\u043e\u0431\u0449\u0435\u043d\u0438\u0435" [\u043d\u043e\u043c\u0435\u0440 \u0430\u0433\u0435\u043d\u0442\u0430] \u2014 \u0431\u0435\u0437 \u043d\u043e\u043c\u0435\u0440\u0430 \u0443\u0439\u0434\u0451\u0442 \u0432\u0441\u0435\u043c', style="dim cyan")
        return Text("  \u21b3 [Enter] \u043e\u0442\u043f\u0440\u0430\u0432\u0438\u0442\u044c \u0434\u043e\u043f\u043e\u043b\u043d\u0435\u043d\u0438\u0435 \u0430\u0433\u0435\u043d\u0442\u0430\u043c", style="dim cyan")

    if " " not in s:
        matched = [(sig, desc) for cmd, sig, desc in CMD_HINTS if cmd.startswith(low)]
        if matched:
            top_sig, top_desc = matched[0]
            rest = [c for c, _, _ in CMD_HINTS if c.startswith(low)][1:]
            others = f"  (\u0435\u0449\u0451: {', '.join(rest)})" if rest else ""
            return Text(f"  \u21b3 [Tab] {top_sig} \u2014 {top_desc}{others}", style="dim cyan")

    # Неизвестная команда: Enter всё равно отправит её в автолечение.
    first = s.split(None, 1)[0].strip('"').strip("'")
    if first and not low.startswith(("oc quest", "oc dop", "cd ", "fix ")):
        base = Path(first).name.lower()
        known = set(heal.KNOWN_COMMANDS) if heal else set()
        known |= {c.strip(' "').lower() for c in COMMANDS}
        if (base and base not in known and not Path(first).exists()
                and not shutil.which(first) and not shutil.which(base)):
            return Text("  \u21b3 \u26a0 \u041a\u043e\u043c\u0430\u043d\u0434\u0430 \u043d\u0435 \u043d\u0430\u0439\u0434\u0435\u043d\u0430 \u2014 Enter \u0437\u0430\u043f\u0443\u0441\u0442\u0438\u0442 \u0430\u0432\u0442\u043e\u043b\u0435\u0447\u0435\u043d\u0438\u0435", style="bold yellow")

    return None


def _highlight_input(full_text: str, line_text: str, line_start_idx: int) -> Text:
    t = Text(line_text, style="white")
    # 1. Подсветка известной команды в начале строки (и опечаток ocquest/oc qust).
    m_cmd = re.match(r"^\s*(oc\s+quest|oc\s+dop|mc|chat|stats|gui|help|cd|cls|clear|restart|reload|exit|quit|fix|autofix|errors|version)(?=\s|$)", full_text, re.I)
    m_typo = re.match(r"^\s*((?:oc|\u043e\u0441)\s*(?:q[a-z]{2,5}|\u043a\u0432\u0435\u0441\u0442))(?=\s|\x22|$)", full_text, re.I) if not m_cmd else None

    def _apply_span(start: int, end: int, style: str):
        s = max(0, start - line_start_idx)
        e = min(len(line_text), end - line_start_idx)
        if s < e:
            t.stylize(style, s, e)

    if m_cmd:
        _apply_span(m_cmd.start(1), m_cmd.end(1), "bold bright_cyan")
    elif m_typo:
        _apply_span(m_typo.start(1), m_typo.end(1), "bold red underline")

    # 2. Кавычки и парные скобки: открывающие — жёлтым, незакрытые — красным.
    in_q = None
    q_start = 0
    esc = False
    stack = []
    pairs = {"(": ")", "[": "]", "{": "}"}
    closing = {")": "(", "]": "[", "}": "{"}

    for i, ch in enumerate(full_text):
        if in_q:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_q:
                _apply_span(q_start, i + 1, "bright_green")
                in_q = None
            continue

        if ch in ('"', "'"):
            in_q = ch
            q_start = i
            esc = False
        elif ch in pairs:
            stack.append((pairs[ch], i))
        elif ch in closing:
            if stack and stack[-1][0] == ch:
                _, open_i = stack.pop()
                _apply_span(open_i, open_i + 1, "bold yellow")
                _apply_span(i, i + 1, "bold yellow")
            else:
                _apply_span(i, i + 1, "bold red")

    if in_q:
        _apply_span(q_start, len(full_text), "bold red")
    for _, open_i in stack:
        _apply_span(open_i, open_i + 1, "bold red")

    # 3. Флаги (-m, --model) и числа-аргументы в конце команды.
    for m in re.finditer(r"(?<=\s)(--?[a-zA-Z0-9_-]+|\d+)(?=\s|$)", full_text):
        if t.spans:
            # Не перекрашиваем то, что уже внутри кавычек/скобок.
            s_rel = m.start(1) - line_start_idx
            if 0 <= s_rel < len(line_text) and not any(sp.start <= s_rel < sp.end for sp in t.spans):
                _apply_span(m.start(1), m.end(1), "bold yellow")
        else:
            _apply_span(m.start(1), m.end(1), "bold yellow")

    return t

def _wrap_words(prefix_len: int, text: str, width: int, cursor_pos: int | None = None) -> tuple[list[str], tuple[int, int]]:
    lines = [""]
    cur_len = prefix_len
    c_row, c_col = 0, prefix_len
    idx = 0

    for para_i, para in enumerate(text.split("\n")):
        if para_i > 0:
            if cursor_pos is not None and idx == cursor_pos:
                c_row, c_col = len(lines) - 1, cur_len
            lines.append("")
            cur_len = 0
            idx += 1
        for tok in re.findall(r"\S+\s*|\s+", para):
            word_only = tok.rstrip(" ")
            if cur_len + len(word_only) > width and ((len(lines) == 1 and cur_len > prefix_len) or (len(lines) > 1 and cur_len > 0)):
                lines.append("")
                cur_len = 0
            while tok:
                space = width - cur_len
                if space <= 0:
                    lines.append("")
                    cur_len = 0
                    space = width
                part = tok[:space]
                for ch in part:
                    if cursor_pos is not None and idx == cursor_pos:
                        c_row, c_col = len(lines) - 1, cur_len
                    lines[-1] += ch
                    cur_len += 1
                    idx += 1
                tok = tok[space:]
    if cursor_pos is not None and idx <= cursor_pos:
        c_row, c_col = len(lines) - 1, cur_len
    return lines, (c_row, c_col)

def read_cmd_with_tab(prompt_str: str, cwd: Path, history: list[str]) -> str:
    if os.name != "nt":
        return _fix_command_syntax(console.input(prompt_str))
    import msvcrt
    global _ACTIVE_REDRAW, _ACTIVE_CLEAR
    prefix_txt = Text.from_markup(prompt_str)
    buf: list[str] = []
    cur_pos = 0
    hist_idx = len(history)
    matches: list[str] = []
    m_idx = 0
    prev_rows = 1
    prev_c_row = 0

    def _redraw(reset_cursor: bool = False):
        with _UI_LOCK:
            _paint(reset_cursor)

    def _paint(reset_cursor: bool = False):
        nonlocal prev_rows, prev_c_row
        if reset_cursor:
            prev_rows, prev_c_row = 1, 0
        w = max(40, shutil.get_terminal_size((100, 25)).columns - 1)
        if prev_c_row > 0:
            sys.stdout.write(f"\033[{prev_c_row}A")
        sys.stdout.write("\r\033[J")
        full_str = "".join(buf)
        lines, (c_row, c_col) = _wrap_words(len(prefix_txt.plain), full_str, w, cur_pos)
        first = prefix_txt.copy()
        first.append_text(_highlight_input(full_str, lines[0], 0))
        console.print(first, end="")
        pos_acc = len(lines[0]) + (1 if len(lines) > 1 and len(full_str) > len(lines[0]) and full_str[len(lines[0])] == "\n" else 0)
        for li, extra in enumerate(lines[1:], 1):
            sys.stdout.write("\n")
            console.print(_highlight_input(full_str, extra, pos_acc), end="")
            pos_acc += len(extra)
            if pos_acc < len(full_str) and full_str[pos_acc] == "\n":
                pos_acc += 1
        hint = _get_live_hint(full_str, cwd)
        if hint is not None:
            sys.stdout.write("\n")
            console.print(hint, end="")
        total_drawn = len(lines) + (1 if hint is not None else 0)
        up = (total_drawn - 1) - c_row
        if up > 0:
            sys.stdout.write(f"\033[{up}A")
        sys.stdout.write(f"\r\033[{c_col}C" if c_col > 0 else "\r")
        sys.stdout.flush()
        prev_rows = total_drawn
        prev_c_row = c_row

    def _clear_input():
        nonlocal prev_c_row
        with _UI_LOCK:
            if prev_c_row > 0:
                sys.stdout.write(f"\033[{prev_c_row}A")
            sys.stdout.write("\r\033[J")
            sys.stdout.flush()
            prev_c_row = 0

    def _insert_str(s: str):
        nonlocal cur_pos
        s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
        if not s:
            return
        buf[cur_pos:cur_pos] = list(s)
        cur_pos += len(s)
        matches.clear()

    _ACTIVE_REDRAW = _redraw
    _ACTIVE_CLEAR = _clear_input
    _redraw()
    while True:
        ch = msvcrt.getwch()
        if ch in ("\r", "\n"):
            if msvcrt.kbhit():
                _insert_str("\n")
                continue
            import ctypes
            is_shift = bool(ctypes.windll.user32.GetKeyState(0x10) & 0x8000)
            if is_shift:
                _insert_str("\n")
                _redraw()
                continue
            # Переводим курсор в самый конец перед новой строкой вывода
            w = max(40, shutil.get_terminal_size((100, 25)).columns - 1)
            lines, (c_row, _) = _wrap_words(len(prefix_txt.plain), "".join(buf), w, cur_pos)
            if prev_c_row > 0:
                sys.stdout.write(f"\033[{prev_c_row}A")
            sys.stdout.write("\r\033[J")
            first = prefix_txt.copy()
            first.append_text(_highlight_input("".join(buf), lines[0], 0))
            console.print(first, end="")
            pos_e = len(lines[0]) + (1 if len(lines) > 1 and len("".join(buf)) > len(lines[0]) and "".join(buf)[len(lines[0])] == "\n" else 0)
            for extra in lines[1:]:
                sys.stdout.write("\n")
                console.print(_highlight_input("".join(buf), extra, pos_e), end="")
                pos_e += len(extra) + (1 if pos_e + len(extra) < len("".join(buf)) and "".join(buf)[pos_e + len(extra)] == "\n" else 0)
            print()
            raw_entered = "".join(buf).strip()
            fixed = _fix_command_syntax(raw_entered)
            if fixed and fixed != raw_entered:
                console.print(f"[dim cyan][Автоисправление][/dim cyan] [white]{fixed}[/white]")
            _ACTIVE_REDRAW = None
            _ACTIVE_CLEAR = None
            return fixed
        elif ch == "\x03":
            _ACTIVE_REDRAW = None
            _ACTIVE_CLEAR = None
            raise KeyboardInterrupt
        elif ch == "\x16":  # Ctrl+V
            clip = _get_clipboard_text()
            if clip:
                _insert_str(clip)
                _redraw()
        elif ch == "\x08":  # Backspace
            if cur_pos > 0:
                del buf[cur_pos - 1]
                cur_pos -= 1
                matches.clear()
                _redraw()
        elif ch == "\t":
            cur = "".join(buf)
            if not matches:
                if " " not in cur and "\n" not in cur:
                    matches = [cmd for cmd in COMMANDS if cmd.startswith(cur.lower())]
                elif "\n" not in cur:
                    head, tail = cur.rsplit(" ", 1)
                    raw_p = tail.strip('"')
                    base_p = Path(raw_p) if os.path.isabs(raw_p) else (cwd / raw_p)
                    parent = base_p if raw_p.endswith(("\\", "/")) else base_p.parent
                    prefix = "" if raw_p.endswith(("\\", "/")) else base_p.name.lower()
                    if parent.exists() and parent.is_dir():
                        for it in sorted(parent.iterdir(), key=lambda x: x.name.lower()):
                            if it.name.lower().startswith(prefix):
                                rel_dir = raw_p[:len(raw_p)-len(prefix)] if prefix else raw_p
                                matches.append(f"{head} {rel_dir}{it.name}{'\\' if it.is_dir() else ''}")
                m_idx = 0
            if matches:
                buf = list(matches[m_idx % len(matches)])
                cur_pos = len(buf)
                m_idx += 1
                _redraw()
        elif ch in ("\x00", "\xe0"):
            k = msvcrt.getwch()
            if k == "R":  # Shift+Insert
                import ctypes
                if ctypes.windll.user32.GetKeyState(0x10) & 0x8000:
                    clip = _get_clipboard_text()
                    if clip:
                        _insert_str(clip)
                        _redraw()
                    continue
            elif k == "K":  # Стрелка влево
                if cur_pos > 0:
                    cur_pos -= 1
                    _redraw()
            elif k == "M":  # Стрелка вправо
                if cur_pos < len(buf):
                    cur_pos += 1
                    _redraw()
            elif k == "G":  # Home
                cur_pos = 0
                _redraw()
            elif k == "O":  # End
                cur_pos = len(buf)
                _redraw()
            elif k == "S":  # Delete
                if cur_pos < len(buf):
                    del buf[cur_pos]
                    matches.clear()
                    _redraw()
            elif k == "H" and history:  # Стрелка вверх
                hist_idx = max(0, hist_idx - 1)
                buf = list(history[hist_idx])
                cur_pos = len(buf)
                matches.clear()
                _redraw()
            elif k == "P" and history:  # Стрелка вниз
                hist_idx = min(len(history), hist_idx + 1)
                buf = list(history[hist_idx]) if hist_idx < len(history) else []
                cur_pos = len(buf)
                matches.clear()
                _redraw()
        elif ch.isprintable():
            _insert_str(ch)
            if not msvcrt.kbhit():
                _redraw()


def _last_error_file() -> Path:
    return _pending_dir() / "vozdux_last_error.json"

def _save_last_error(data: dict) -> None:
    try:
        _last_error_file().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass

def _load_last_error() -> dict:
    try:
        data = json.loads(_last_error_file().read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}

def _shell_command(text: str, shell: str) -> list[str]:
    """Собрать команду запуска для выбранной оболочки."""
    if shell == "cmd":
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", text]
    flags = ["-NoProfile"]
    if shell == "powershell-bypass":
        flags += ["-ExecutionPolicy", "Bypass"]
    ps_script = (
        "[Console]::InputEncoding=[Console]::OutputEncoding=$OutputEncoding="
        f"[System.Text.UTF8Encoding]::new($false); {text}"
    )
    enc = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
    return ["powershell", *flags, "-EncodedCommand", enc]

def run_shell_stream(text: str, cwd: Path, shell: str = "powershell",
                     env_extra: dict | None = None) -> tuple[int, str]:
    """Выполнить команду, показывая вывод вживую и запоминая хвост для диагностики."""
    env = os.environ.copy()
    env.update(env_extra or {})
    cmd = _shell_command(text, shell)
    try:
        proc = subprocess.Popen(
            cmd, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            bufsize=0, env=env,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
    except FileNotFoundError:
        console.print("[red]Не найдена оболочка powershell/cmd — проверьте PATH.[/red]")
        return 127, "powershell: command not found"

    def _decode(raw_line: bytes) -> str:
        # Обычный вывод PowerShell — UTF-8, но ошибки парсера летят в OEM (cp866).
        try:
            return raw_line.decode("utf-8")
        except UnicodeDecodeError:
            try:
                return raw_line.decode("cp866", "replace")
            except Exception:
                return raw_line.decode("utf-8", "replace")

    tail_buf: deque[str] = deque(maxlen=500)
    clix: list[str] = []
    clix_mode = False
    try:
        for raw_line in (proc.stdout or []):
            line = _decode(raw_line)
            if not clix_mode and ("CLIXML" in line or "<Objs" in line):
                clix_mode = True  # PowerShell сериализовал ошибки в XML
            if clix_mode:
                clix.append(line)
                continue
            tail_buf.append(line.rstrip("\n"))
            try:
                sys.stdout.write(line)
                sys.stdout.flush()
            except Exception:
                pass
        rc = proc.wait()
    except KeyboardInterrupt:
        console.print("\n[bold yellow][Автолечение][/bold yellow] Прерываю команду...")
        try:
            if proc.poll() is None:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                                   capture_output=True, creationflags=0x08000000)
                else:
                    proc.kill()
        except Exception:
            pass
        return -2, "\n".join(tail_buf)
    if clix_mode:
        decoded = _decode_ps_output("".join(clix))
        if decoded.strip():
            try:
                sys.stdout.write(decoded if decoded.endswith("\n") else decoded + "\n")
                sys.stdout.flush()
            except Exception:
                pass
            tail_buf.extend(decoded.splitlines())
    return rc, "\n".join(tail_buf)

def _decode_ps_output(text: str) -> str:
    """Расшифровать CLIXML от PowerShell (или вернуть текст как есть)."""
    if heal is not None:
        return heal.decode_ps_clixml(text)
    import html
    parts = re.findall(r'<S S="(?:Error|Warning|Verbose|Output)">(.*?)</S>', text, re.S)
    if not parts:
        return text
    out = []
    for part in parts:
        s = html.unescape(part).replace("_x000D__x000A_", "\n").replace("_x000A_", "\n")
        out.append(s)
    return "".join(out)

def escalate_error(raw: str, rc: int | None, diag, cwd: Path, cfg: dict) -> bool:
    """Отдать ошибку AI-оркестратору и дождаться правки (один воркер — без дублей)."""
    if heal is None:
        return False
    task = heal.build_ai_task(raw, rc, diag, cwd)
    console.print("[bold yellow][Автолечение][/bold yellow] Локальные фиксы не помогли — отправляю ошибку в AI-оркестратор...")
    return run_oc_quest(task, 1, cwd, cfg.get("ai_model") or None)

def execute_smart(raw: str, cwd: Path) -> bool:
    """Выполнить команду и починить её при ошибке (локально, затем через AI)."""
    cfg = load_config()
    text, shell, env_extra = raw, "powershell", {}
    tried: set[str] = set()
    diag = None
    rc: int | None = None
    out = ""
    attempts = max(1, int(cfg.get("max_local_fixes") or 3))

    for _ in range(attempts + 1):
        rc, out = run_shell_stream(text, cwd, shell, env_extra)
        if rc == 0:
            return True
        if heal is None:
            break
        diag = heal.diagnose(text, rc, out, "", cwd)
        heal.render(console, diag)
        fix = next((f for f in diag.fixes if f.key not in tried), None)
        if fix is None:
            break
        tried.add(fix.key)
        if fix.kind == "hint":
            if fix.note:
                console.print(f"[dim]{fix.note}[/dim]")
            continue
        if fix.command:
            console.print(f"[cyan]$ {' '.join(fix.command)}[/cyan]")
            try:
                r = subprocess.run(fix.command, cwd=str(cwd))
            except Exception as e:
                console.print(f"[red]Подготовительная команда упала: {e}[/red]")
                continue
            if r.returncode != 0:
                console.print("[red]Подготовительная команда завершилась с ошибкой.[/red]")
            continue
        if fix.new_text:
            text = fix.new_text
            console.print(f"[dim]→ {text}[/dim]")
        if fix.shell:
            shell = fix.shell
        if fix.env:
            env_extra.update(fix.env)

    if cfg.get("auto_ai", True) and heal is not None and diag is not None:
        escalate_error(raw, rc, diag, cwd, cfg)
        console.print("[dim]Повторяю команду после правки ИИ...[/dim]")
        rc2, out2 = run_shell_stream(text, cwd, shell, env_extra)
        if rc2 == 0:
            console.print("[bold green][Автолечение] Готово: команда теперь проходит.[/bold green]")
            return True
        rc, out = rc2, out
        console.print(f"[bold red][Автолечение] Команда всё ещё падает (код {rc2}).[/bold red]")

    _save_last_error({
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "command": raw,
        "cwd": str(cwd),
        "returncode": rc,
        "kind": getattr(diag, "kind", "unknown"),
        "summary": getattr(diag, "summary", ""),
        "output": out[-8000:],
    })
    console.print("[dim]Ошибка сохранена. Команды: [bold]errors[/bold] — показать, "
                  "[bold]fix[/bold] — ещё раз отправить в ИИ.[/dim]")
    return False

def show_last_error() -> None:
    data = _load_last_error()
    if not data:
        console.print("[dim]Ошибок пока не было.[/dim]")
        return
    from rich.markup import escape
    body = (
        f"[bold]{escape(str(data.get('command', '')))}[/bold]\n"
        f"[dim]{escape(str(data.get('time', '')))} • {escape(str(data.get('cwd', '')))} • "
        f"код {escape(str(data.get('returncode')))}[/dim]\n\n"
        f"[yellow]{escape(str(data.get('kind', '')))}: {escape(str(data.get('summary', '')))}[/yellow]\n\n"
        f"[dim]{escape((data.get('output') or '')[-1800:])}[/dim]"
    )
    console.print(Panel(body, title="[bold bright_cyan]Последняя ошибка[/bold bright_cyan]",
                        subtitle="[dim]fix — отправить в автолечение[/dim]", border_style="red"))

def manual_fix(argument: str, cwd: Path) -> None:
    """Команда `fix [текст]`: починить последнюю ошибку или заданный текст."""
    cfg = load_config()
    data = _load_last_error()
    if argument.strip():
        problem = argument.strip()
        raw = data.get("command", "")
    elif data:
        problem = f"{data.get('kind', '')}: {data.get('summary', '')}\n{data.get('output', '')[-2000:]}"
        raw = data.get("command", "")
    else:
        console.print("[yellow]Нет сохранённой ошибки. Используйте: fix \"описание проблемы\"[/yellow]")
        return
    if heal is not None:
        diag = heal.diagnose(raw, data.get("returncode", 1), problem, "", cwd)
    else:
        diag = None
    if diag is not None and diag.fixes:
        heal.render(console, diag)
    ok = escalate_error(raw or problem, data.get("returncode", 1), diag, cwd, cfg) if heal else False
    if raw:
        console.print("[dim]Повторяю исходную команду...[/dim]")
        rc, _ = run_shell_stream(raw, cwd)
        if rc == 0:
            console.print("[bold green]Команда теперь проходит.[/bold green]")
            return
    console.print("[dim]Если ИИ не справился, задача осталась в pending_fixes для ручной проверки.[/dim]"
                  if not ok else "[dim]ИИ отчитался — проверьте вывод выше.[/dim]")

def _find_gui_script() -> Path | None:
    candidates = [Path.cwd(), SCRIPT_DIR, WORKSPACE_DIR, Path(r"D:\VozduxGUI")]
    for base in candidates:
        try:
            f = base / "vozdux_app.py"
            if f.exists():
                return f
        except Exception:
            continue
    return None

def main():
    cwd = Path.cwd(); ensure_workspace(cwd); history: list[str] = []
    cfg = load_config()
    heal_state = "[green]вкл[/green]" if cfg.get("auto_ai", True) else "[yellow]выкл[/yellow]"
    console.print(Panel(Text(BANNER, style="bold bright_cyan"),
                        subtitle=f"[dim]v{VERSION} | help | oc quest \"задача\" 3 | oc dop \"текст\" 1 | mc | chat | "
                                 f"gui | fix | errors | autofix ({heal_state}) | exit[/dim]",
                        border_style="cyan"))
    if heal is None:
        console.print(f"[bold yellow]Движок автолечения не загрузился: {_HEAL_IMPORT_ERROR}[/bold yellow]")

    while True:
        try:
            raw = read_cmd_with_tab(f"[bold bright_cyan]VozduxCMD[/bold bright_cyan] [dim]{cwd}>[/dim] ", cwd, history)
            if raw: history.append(raw)
        except (EOFError, KeyboardInterrupt):
            break
        if not raw: continue
        low = raw.strip().lower()
        if low in ("exit", "quit", "выход"): break
        if low in ("restart", "reload"):
            os.chdir(str(cwd))
            console.clear()
            os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
        if low in ("cls", "clear"): console.clear(); continue
        if low == "version":
            console.print(f"[bold bright_cyan]VozduxCMD {VERSION}[/bold bright_cyan] • Python {sys.version.split()[0]} • "
                          f"автолечение: {'да' if heal else 'нет'}")
            with _WORKERS_LOCK:
                rows = [(r["name"], "работает" if r["alive"] else "свободен", len(r["queue"]))
                        for r in sorted(_WORKERS.values(), key=lambda x: x["idx"])]
            if rows:
                console.print("[dim]Агенты:[/dim] " + " | ".join(
                    f"[bold]{n}[/bold]: {s}" + (f", в очереди {q}" if q else "") for n, s, q in rows))
            continue
        if low in ("autofix", "autoheal"):
            cfg["auto_ai"] = not bool(cfg.get("auto_ai", True))
            save_config(cfg)
            console.print(f"[bold cyan]Автоотправка ошибок в AI: "
                          f"{'ВКЛ' if cfg['auto_ai'] else 'ВЫКЛ'}[/bold cyan] [dim]({CONFIG_FILE})[/dim]")
            continue
        if low == "errors":
            show_last_error(); continue
        if re.match(r"^fix\b", low):
            manual_fix(raw[3:].strip(), cwd); continue
        if low in ("mc", "far", "cmdr"):
            run_commander(cwd, cwd); continue
        if low == "gui":
            script = _find_gui_script()
            if script:
                try:
                    subprocess.Popen([sys.executable, str(script)], cwd=str(script.parent))
                    console.print(f"[bold green][OK] Запускаю VozduxGUI ({script})...[/bold green]")
                except Exception as e:
                    console.print(f"[red]Не удалось запустить VozduxGUI: {e}[/red]")
            else:
                console.print("[yellow]vozdux_app.py не найден ни в текущей папке, ни в D:\\VozduxGUI.[/yellow]")
            continue
        if low == "help":
            t = Table(box=box.SIMPLE_HEAVY, border_style="cyan")
            t.add_column("Команда", style="bold bright_cyan"); t.add_column("Описание")
            t.add_row('oc quest "<задача>" [N] [-m модель]', "Запустить N AI-воркеров в фоне; терминал остаётся живым")
            t.add_row('oc dop "сообщение" [N]', "Дополнить всех агентов или конкретного по номеру (1..6)")
            t.add_row("mc", "Двухпанельный Rich-командер (Tab, Enter, F5 копировать, F7 папка, F6 просмотр)")
            t.add_row("chat", "Таблица последних записей из perepiska.md")
            t.add_row("stats", "Боевая сводка полигона и часов из VozduxGUI")
            t.add_row("gui", "Запустить графический лаунчер VozduxGUI")
            t.add_row("fix [текст]", "Отправить последнюю (или свою) ошибку в автолечение")
            t.add_row("errors", "Показать последнюю перехваченную ошибку")
            t.add_row("autofix", "Вкл/выкл автоматическую отправку ошибок в AI")
            t.add_row("version", "Версия VozduxCMD")
            t.add_row("restart", "Перезапустить VozduxCMD с применением изменений")
            t.add_row("<любая команда>", "Выполняется в PowerShell; при ошибке включается автолечение")
            console.print(t); continue
        if low == "chat":
            chat_file = WORKSPACE_DIR / "perepiska.md"
            if not chat_file.exists():
                console.print('[dim]Записей переписки пока нет. Запустите oc quest "задача" 2[/dim]')
                continue
            try:
                lines = [ln for ln in chat_file.read_text(encoding="utf-8", errors="ignore").splitlines() if ln.startswith("- [")]
            except Exception as e:
                console.print(f"[red]Не удалось прочитать perepiska.md: {e}[/red]")
                continue
            if not lines:
                console.print("[dim]Записей пока нет.[/dim]")
                continue
            t = Table(title="Переписка нейронок (perepiska.md)", box=box.ROUNDED, border_style="cyan", expand=True)
            t.add_column("Запись", style="white")
            for ln in lines[:10]:
                t.add_row(ln)
            console.print(t)
            continue
        if low == "stats":
            gui_dir = Path(r"D:\VozduxGUI")
            base_s = cwd if (cwd / "playtime.json").exists() or (cwd / "tank_stats.json").exists() else gui_dir
            t = Table(title="Статистика VOZDUX", box=box.ROUNDED, border_style="green", expand=True)
            t.add_column("Игра / Раздел", style="bold bright_cyan", width=26)
            t.add_column("Показатели", style="white")
            has_any = False

            pt_file = base_s / "playtime.json"
            if pt_file.exists():
                try:
                    pt = json.loads(pt_file.read_text(encoding="utf-8-sig"))
                    for g_name, val in pt.items():
                        sec = float(val.get("seconds", 0)) if isinstance(val, dict) else float(val)
                        hrs = int(sec // 3600)
                        mins = int((sec % 3600) // 60)
                        t.add_row(f"🎮 {g_name}", f"[bold green]{hrs} ч {mins} мин[/bold green] [dim]({int(sec)} сек)[/dim]")
                        has_any = True
                except Exception as e:
                    t.add_row("Часы (playtime.json)", f"[red]Ошибка чтения: {e}[/red]")

            ts_file = base_s / "tank_stats.json"
            if ts_file.exists():
                try:
                    ts = json.loads(ts_file.read_text(encoding="utf-8-sig"))
                    if isinstance(ts, dict):
                        parts = [f"{k}: [bold yellow]{v}[/bold yellow]" for k, v in ts.items()]
                        t.add_row("🛡️ Полигон (War Thunder)", " | ".join(parts) if parts else "нет данных")
                    else:
                        t.add_row("🛡️ Полигон", str(ts))
                    has_any = True
                except Exception as e:
                    t.add_row("Полигон (tank_stats.json)", f"[red]Ошибка чтения: {e}[/red]")

            if not has_any:
                t.add_row("[dim]Нет данных[/dim]", f"[dim]Файлы статистики не найдены в {base_s}[/dim]")
            console.print(t); continue
        if low == "cd":
            cwd = Path.home(); console.print(f"[dim]{cwd}[/dim]"); continue
        if low.startswith("cd "):
            target = Path(raw[3:].strip().strip('"'))
            nd = target if target.is_absolute() else (cwd / target).resolve()
            if nd.exists() and nd.is_dir():
                cwd = nd
            else:
                console.print(f"[bold red]Папка не найдена: {nd}[/bold red]")
                if heal is not None:
                    d = heal.diagnose(raw, 1, "", f"cannot find path '{nd}'", cwd)
                    heal.render(console, d)
            continue
        parsed_dop = parse_oc_dop(raw)
        if parsed_dop is not None:
            text, target = parsed_dop
            if not text:
                console.print('[yellow]Формат:[/yellow] [bold cyan]oc dop "сообщение" [номер агента][/bold cyan]')
                continue
            send_to_workers(text, target, cwd)
            continue
        parsed = parse_oc_quest(raw)
        if parsed is not None:
            task, workers, model = parsed
            if not task:
                console.print('[yellow]Укажите задачу:[/yellow] [bold cyan]oc quest "ваша задача" 3[/bold cyan]')
                continue
            start_quest_bg(task, workers or cfg.get("ai_workers", 3), cwd, model)
            console.print("[dim]Воркеры работают в фоне. Дополнить: oc dop \"текст\" [номер]. Лента — прямо здесь.[/dim]")
            continue

        # Любая другая команда: PowerShell + автоисправление ошибок.
        try:
            execute_smart(raw, cwd)
        except KeyboardInterrupt:
            console.print("[yellow]Прервано.[/yellow]")
        finally:
            _enforce_console_style()

if __name__ == "__main__":
    main()
