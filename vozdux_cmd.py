import json, os, re, shutil, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich import box

if os.name == "nt":
    os.system("")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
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
console = Console()
WORKSPACE_DIR = Path(r"C:\Users\lemonchik377\Documents\Проект по умолчанию")
if not WORKSPACE_DIR.exists():
    WORKSPACE_DIR = Path(__file__).resolve().parent

BANNER = r"""
██╗   ██╗ ██████╗ ███████╗██████╗ ██╗   ██╗██╗  ██╗ ██████╗███╗   ███╗██████╗ 
██║   ██║██╔═══██╗╚══███╔╝██╔══██╗██║   ██║╚██╗██╔╝██╔════╝████╗ ████║██╔══██╗
██║   ██║██║   ██║  ███╔╝ ██║  ██║██║   ██║ ╚███╔╝ ██║     ██╔████╔██║██║  ██║
╚██╗ ██╔╝██║   ██║ ███╔╝  ██║  ██║██║   ██║ ██╔██╗ ██║     ██║╚██╔╝██║██║  ██║
 ╚████╔╝ ╚██████╔╝███████╗██████╔╝╚██████╔╝██╔╝ ██╗╚██████╗██║ ╚═╝ ██║██████╔╝
  ╚═══╝   ╚═════╝ ╚══════╝╚═════╝  ╚═════╝ ╚═╝  ╚═╝ ╚═════╝╚═╝     ╚═╝╚═════╝ """

def ensure_workspace(cwd: Path = WORKSPACE_DIR):
    agents = WORKSPACE_DIR / "AGENTS.md"
    if not agents.exists():
        agents.write_text("# Правила проекта (VozduxCMD)\n\n- Пиши чистый модульный код.\n- Фиксируй итоги в `perepiska.md`.\n", encoding="utf-8")
    chat = WORKSPACE_DIR / "perepiska.md"
    if not chat.exists():
        chat.write_text("# Переписка AI-воркеров\n\n## Записи\n\n", encoding="utf-8")

def log_perepiska(cwd: Path, author: str, status: str, text: str):
    ensure_workspace(cwd)
    chat = WORKSPACE_DIR / "perepiska.md"
    dt = datetime.now().strftime("%Y-%m-%d %H:%M")
    entry = f"- [{dt}] **{author}** ({status}): {text}\n\n"
    txt = chat.read_text(encoding="utf-8", errors="ignore")
    if "## Записи" in txt:
        chat.write_text(txt.replace("## Записи\n\n", "## Записи\n\n" + entry, 1), encoding="utf-8")

def find_ai_cli() -> str | None:
    for name in ("opencode-cli", "opencode", "claude", "aider"):
        found = shutil.which(name)
        if found: return found
    if os.name == "nt":
        for root in (Path.home() / "AppData/Local", Path.home() / "AppData/Roaming"):
            if root.exists():
                hits = sorted(root.rglob("opencode-cli.exe"))
                if hits: return str(hits[-1])
    return None

def has_internet() -> bool:
    import socket
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=1.2).close()
        return True
    except Exception:
        return False

def run_oc_quest(task: str, n_workers: int, cwd: Path, model: str | None = None):
    n = max(1, min(6, n_workers))
    m_info = f", модель: {model}" if model else ""
    log_perepiska(cwd, "Admin (VozduxCMD)", "в работе", f"oc quest: {task} (воркеров: {n}{m_info})")
    parts = [s.strip() for s in re.split(r"[;\n]+|\d+\.\s+", task) if s.strip()]
    subtasks = parts[:n] if len(parts) >= n else [f"Часть {i+1}/{n} задачи ({cwd}): {task}" for i in range(n)]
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
        tbl.add_row(Text("[Admin]", style="bold cyan"), f'[bold]oc quest "{task}" {n}{m_lbl}[/bold]')
        tbl.add_row(Text("[orkestrator]", style="bold yellow"), f"[yellow]делю на {n}[/yellow]")
        with lock:
            for i, st in enumerate(statuses):
                style = "green" if "готово" in st else ("yellow" if "офлайн" in st or "работа" in st else "red")
                el = int(time.time() - start_times[i]) if not done_flags[i] else 0
                prefix = f"[{el}с] " if not done_flags[i] else ""
                tbl.add_row(Text(f"[worker {i+1}]", style="bold cyan"), Text(prefix + st, style=style))
        return tbl
    def _worker(idx: int, sub: str):
        time.sleep(idx * 1.2)
        t_start = time.time()
        with lock: statuses[idx] = "запуск CLI (0с)..."
        if not cli:
            time.sleep(0.35 * (idx + 1))
            out_dir = WORKSPACE_DIR / "pending_fixes"
            out_dir.mkdir(parents=True, exist_ok=True)
            f = out_dir / f"cmd_worker_{idx+1}_{datetime.now().strftime('%H%M%S')}.md"
            f.write_text(f"# Офлайн-задача Worker {idx+1}\n\n{sub}\n", encoding="utf-8")
            with lock: done_flags[idx] = True; statuses[idx] = f"офлайн-очередь -> {f.name}"
            return
        try:
            prompt = f"Прочитай AGENTS.md и perepiska.md. Рабочая папка: {cwd}. Выполни строго свою часть:\n{sub}\n\nВ конце допиши краткий отчёт в самый верх ## Записи файла perepiska.md."
            cmd_args = [cli, "run", prompt, "--format", "json"]
            if model:
                cmd_args.extend(["-m", model])
            proc = subprocess.Popen(
                cmd_args,
                cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="ignore", bufsize=1, creationflags=0x08000000
            )
            with lock: active_procs.append(proc)
            last_msg = ""
            for line in proc.stdout:
                sec = int(time.time() - t_start)
                line = line.strip()
                if not line: continue
                try:
                    ev = json.loads(line)
                    txt = ev.get("error") or ev.get("message") or ev.get("text") or ev.get("part", {}).get("text") or ev.get("tool") or ev.get("type") or ""
                    if txt:
                        last_msg = " ".join(str(txt).split())
                        with lock: statuses[idx] = f"[{sec}с] {last_msg[:68]}"
                except Exception:
                    with lock: statuses[idx] = f"[{sec}с] {line[:68]}"
            rc = proc.wait()
            sec = int(time.time() - t_start)
            low_msg = last_msg.lower()
            is_limit = rc != 0 and any(k in low_msg for k in ("free-limit", "limit reached", "rate_limit", "quota"))
            if is_limit:
                out_dir = WORKSPACE_DIR / "pending_fixes"
                out_dir.mkdir(parents=True, exist_ok=True)
                f = out_dir / f"cmd_worker_{idx+1}_{datetime.now().strftime('%H%M%S')}.md"
                f.write_text(f"# Офлайн-очередь (лимит API) Worker {idx+1}\n\n{sub}\n", encoding="utf-8")
                with lock:
                    done_flags[idx] = True
                    statuses[idx] = f"лимит API -> офлайн ({f.name})"
                log_perepiska(cwd, f"Worker {idx+1} (VozduxCMD)", "в очереди (лимит API)", f"{f.name}: {sub[:140]}")
            else:
                summary = last_msg[:85] if last_msg else sub[:70]
                with lock:
                    done_flags[idx] = True
                    statuses[idx] = f"готово ({sec}с): {summary}" if rc == 0 else f"код {rc} ({sec}с): {summary}"
                log_perepiska(cwd, f"Worker {idx+1} (VozduxCMD)", "сделано" if rc == 0 else "отменено", last_msg[:220] or sub[:120])
        except Exception as e:
            with lock: done_flags[idx] = True; statuses[idx] = f"ошибка ({type(e).__name__})"

    with Live(_make_table(), console=console, refresh_per_second=8) as live:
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
        t_ui.join(timeout=1)
        live.update(_make_table())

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
            if ch == b"\x1b":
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
                elif k == b"?":  # F5
                    if items:
                        src = items[min(l_idx if side == 0 else r_idx, len(items) - 1)]
                        dst_dir = r_dir if side == 0 else l_dir
                        if src.exists() and src != src.parent:
                            dst = dst_dir / src.name
                            shutil.copytree(src, dst, dirs_exist_ok=True) if src.is_dir() else shutil.copy2(src, dst)
                elif k == b"A":  # F7
                    live.stop()
                    name = console.input("[bold cyan]Имя новой папки:[/bold cyan] ").strip()
                    if name: ((l_dir if side == 0 else r_dir) / name).mkdir(parents=True, exist_ok=True)
                    live.start()
                elif k == b">":  # F4
                    if items:
                        cur = items[min(l_idx if side == 0 else r_idx, len(items) - 1)]
                        if cur.exists(): subprocess.Popen(["explorer", "/select,", str(cur)])
                elif k == b"@":  # F6
                    if items:
                        cur = items[min(l_idx if side == 0 else r_idx, len(items) - 1)]
                        if cur.exists() and cur.is_file():
                            live.stop()
                            raw_bytes = cur.read_bytes()[:8192]
                            if b"\x00" in raw_bytes:
                                console.clear()
                                sz_kb = round(cur.stat().st_size / 1024, 1)
                                strs = [m.decode("ascii", "ignore") for m in re.findall(b"[\x20-\x7e]{5,}", raw_bytes)][:18]
                                info = f"[bold yellow]Бинарный файл ({cur.suffix or 'bin'})[/bold yellow] • Размер: {sz_kb} КБ\n\n[dim]Найденные ASCII-строки в заголовке:[/dim]\n" + "\n".join(f"  • {s}" for s in strs)
                                console.print(Panel(info, title=f"[bold bright_cyan]{cur.name}[/bold bright_cyan]", subtitle="[dim]Любая клавиша: назад[/dim]", border_style="yellow"))
                                msvcrt.getch()
                            else:
                                from rich.syntax import Syntax
                                all_lines = cur.read_text(encoding="utf-8", errors="replace").splitlines()
                                ext = cur.suffix.lstrip(".") or "txt"
                                offset = 0
                                while True:
                                    page_h = max(12, shutil.get_terminal_size((100, 25)).lines - 6)
                                    sys.stdout.write("\033[H\033[J")
                                    sys.stdout.flush()
                                    chunk = "\n".join(all_lines[offset : offset + page_h])
                                    syn = Syntax(chunk, ext, theme="monokai", line_numbers=True, start_line=offset + 1, word_wrap=True)
                                    console.print(Panel(syn, title=f"[bold bright_cyan]{cur.name}[/bold bright_cyan] [dim](строки {offset+1}-{min(len(all_lines), offset+page_h)} из {len(all_lines)})[/dim]", subtitle="[dim]↑/↓: прокрутка | E: открыть в Блокноте | Esc/Enter: назад[/dim]", border_style="cyan"), end="")
                                    act = msvcrt.getch()
                                    if act in (b"e", b"E", b"\x93", b"\xe3"):
                                        subprocess.Popen(["notepad.exe", str(cur)])
                                        break
                                    elif act in (b"\x00", b"\xe0"):
                                        arrow = msvcrt.getch()
                                        if arrow == b"H": offset = max(0, offset - 5)
                                        elif arrow == b"P": offset = min(max(0, len(all_lines) - page_h), offset + 5)
                                    else:
                                        break
                            live.start()


COMMANDS = ['oc quest "', "mc", "chat", "stats", "gui", "help", "cd ", "cls", "restart", "exit"]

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

def _fix_command_syntax(text: str) -> str:
    if "\n" in text and any(k in text for k in ("@'", '@"', "$", "|", ";")):
        return text.strip()
    if "@'" in text or '@"' in text:
        return text.strip()
    if "\n" in text and any(k in text for k in ("@'", '@"', "$", "|", ";")): return text.strip()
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
    res = re.sub(r'^(oc\s+quest\s+"[^"]+")\s*(\d+)', lambda m: f'{m.group(1)} {max(1, int(m.group(2)))}', res, flags=re.I)
    m_no_quotes = re.match(r'^oc\s+quest\s+([^"\s].*?)(?:\s+(\d+))?(?:\s+(?:-m|--model)\s+(\S+))?$', res, flags=re.I)
    if m_no_quotes:
        body = m_no_quotes.group(1).strip()
        num = f" {max(1, int(m_no_quotes.group(2)))}" if m_no_quotes.group(2) else ""
        mod = f" -m {m_no_quotes.group(3)}" if m_no_quotes.group(3) else ""
        res = f'oc quest "{body}"{num}{mod}'
    return res

CMD_HINTS = [
    ("oc quest", 'oc quest "<\u0437\u0430\u0434\u0430\u0447\u0430>" [1..6] [-m \u043c\u043e\u0434\u0435\u043b\u044c]', "\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c AI-\u0432\u043e\u0440\u043a\u0435\u0440\u043e\u0432"),
    ("mc", "mc", "\u0414\u0432\u0443\u0445\u043f\u0430\u043d\u0435\u043b\u044c\u043d\u044b\u0439 \u0444\u0430\u0439\u043b\u043e\u0432\u044b\u0439 \u043c\u0435\u043d\u0435\u0434\u0436\u0435\u0440 (F4/F5/F6/F7)"),
    ("chat", "chat", "\u041f\u043e\u043a\u0430\u0437\u0430\u0442\u044c \u043f\u043e\u0441\u043b\u0435\u0434\u043d\u0438\u0435 \u0437\u0430\u043f\u0438\u0441\u0438 perepiska.md"),
    ("stats", "stats", "\u0421\u0442\u0430\u0442\u0438\u0441\u0442\u0438\u043a\u0430 \u0447\u0430\u0441\u043e\u0432 \u0438 \u043f\u043e\u043b\u0438\u0433\u043e\u043d\u0430 \u0438\u0437 VozduxGUI"),
    ("gui", "gui", "\u0417\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c \u0433\u0440\u0430\u0444\u0438\u0447\u0435\u0441\u043a\u0438\u0439 \u043b\u0430\u0443\u043d\u0447\u0435\u0440 VozduxGUI"),
    ("cd", "cd <\u043f\u0443\u0442\u044c>", "\u041f\u0435\u0440\u0435\u0439\u0442\u0438 \u0432 \u0443\u043a\u0430\u0437\u0430\u043d\u043d\u0443\u044e \u043f\u0430\u043f\u043a\u0443"),
    ("cls", "cls", "\u041e\u0447\u0438\u0441\u0442\u0438\u0442\u044c \u044d\u043a\u0440\u0430\u043d \u0442\u0435\u0440\u043c\u0438\u043d\u0430\u043b\u0430"),
    ("restart", "restart", "\u041f\u0435\u0440\u0435\u0437\u0430\u043f\u0443\u0441\u0442\u0438\u0442\u044c VozduxCMD \u0441 \u043d\u043e\u0432\u044b\u043c \u043a\u043e\u0434\u043e\u043c"),
    ("help", "help", "\u0421\u043f\u0438\u0441\u043e\u043a \u0432\u0441\u0435\u0445 \u0432\u0441\u0442\u0440\u043e\u0435\u043d\u043d\u044b\u0445 \u043a\u043e\u043c\u0430\u043d\u0434"),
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

    if low.startswith("cd ") and "\n" not in raw:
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

    if " " not in s:
        matched = [(sig, desc) for cmd, sig, desc in CMD_HINTS if cmd.startswith(low)]
        if matched:
            top_sig, top_desc = matched[0]
            rest = [c for c, _, _ in CMD_HINTS if c.startswith(low)][1:]
            others = f"  (\u0435\u0449\u0451: {', '.join(rest)})" if rest else ""
            return Text(f"  \u21b3 [Tab] {top_sig} \u2014 {top_desc}{others}", style="dim cyan")

    return None


def _highlight_input(full_text: str, line_text: str, line_start_idx: int) -> Text:
    t = Text(line_text, style="white")
    # 1. ????????? ?????????? ??????? ? ?????? ??? ???????? ocquest/oc qust ???????
    m_cmd = re.match(r"^\s*(oc\s+quest|mc|chat|stats|gui|help|cd|cls|clear|restart|reload|exit|quit)(?=\s|$)", full_text, re.I)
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

    # 2. ????????? ??????? (???????? ? ???????, ?????????? ? ???????)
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

    # 3. ????????? ?????? (-m, --model) ? ????? ??? ???????
    for m in re.finditer(r"(?<=\s)(--?[a-zA-Z0-9_-]+|\d+)(?=\s|$)", full_text):
        if t.spans:
            # ?? ????????????? ??, ??? ??? ? ???????/??????? ????????
            s_rel = m.start(1) - line_start_idx
            e_rel = m.end(1) - line_start_idx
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
    prefix_txt = Text.from_markup(prompt_str)
    buf: list[str] = []
    cur_pos = 0
    hist_idx = len(history)
    matches: list[str] = []
    m_idx = 0
    prev_rows = 1
    prev_c_row = 0

    def _redraw():
        nonlocal prev_rows, prev_c_row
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

    def _insert_str(s: str):
        nonlocal cur_pos
        s = s.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
        if not s:
            return
        buf[cur_pos:cur_pos] = list(s)
        cur_pos += len(s)
        matches.clear()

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
            for extra in lines[1:]:
                sys.stdout.write("\n")
                console.print(Text(extra, style="white"), end="")
            print()
            raw_entered = "".join(buf).strip()
            fixed = _fix_command_syntax(raw_entered)
            if fixed and fixed != raw_entered:
                console.print(f"[dim cyan][Автоисправление][/dim cyan] [white]{fixed}[/white]")
            return fixed
        elif ch == "\x03":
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


def main():
    cwd = Path.cwd(); ensure_workspace(cwd); history: list[str] = []
    console.print(Panel(Text(BANNER, style="bold bright_cyan"), subtitle="[dim]help | oc quest \"задача\" 3 | mc | chat | stats | gui | cd <путь> | restart | exit[/dim]", border_style="cyan"))

    while True:
        try:
            raw = read_cmd_with_tab(f"[bold bright_cyan]VozduxCMD[/bold bright_cyan] [dim]{cwd}>[/dim] ", cwd, history)
            if raw: history.append(raw)
        except (EOFError, KeyboardInterrupt):
            break
        if not raw: continue
        low = raw.lower()
        if low in ("exit", "quit"): break
        if low in ("restart", "reload"):
            os.chdir(str(cwd))
            console.clear()
            os.execv(sys.executable, [sys.executable, str(Path(__file__).resolve()), *sys.argv[1:]])
        if low in ("cls", "clear"): console.clear(); continue
        if low in ("mc", "far", "cmdr"):
            run_commander(cwd, cwd if cwd.exists() else cwd); continue
        if low == "gui":
            if (cwd / "vozdux_app.py").exists():
                subprocess.Popen([sys.executable, str(cwd / "vozdux_app.py")], cwd=str(cwd))
                console.print("[bold green][OK] Запускаю VozduxGUI...[/bold green]")
            continue
        if low == "help":
            t = Table(box=box.SIMPLE_HEAVY, border_style="cyan")
            t.add_column("Команда", style="bold bright_cyan"); t.add_column("Описание")
            t.add_row('oc quest "<задача>" [N]', "Разделить задачу на N воркеров (работает и в офлайне)")
            t.add_row("mc", "Двухпанельный Rich-командер (Tab, Enter, F5, F7, Esc)")
            t.add_row("chat", "Таблица последних записей из perepiska.md")
            t.add_row("stats", "Боевая сводка полигона и часов из VozduxGUI")
            t.add_row("gui", "Запустить графический лаунчер VozduxGUI")
            t.add_row("restart", "Перезапустить VozduxCMD с применением изменений")
            t.add_row("<любая команда>", "Выполняется напрямую в PowerShell")
            console.print(t); continue
        if low == "chat":
            if not (WORKSPACE_DIR / "perepiska.md").exists():
                console.print('[dim]Записей переписки пока нет. Запустите oc quest "задача" 2[/dim]')
                continue
            t = Table(title="Переписка нейронок (perepiska.md)", box=box.ROUNDED, border_style="cyan", expand=True)
            t.add_column("Запись", style="white")
            for ln in [l for l in (WORKSPACE_DIR / "perepiska.md").read_text(encoding="utf-8", errors="ignore").splitlines() if l.startswith("- [")][:10]:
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
        if low.startswith("cd "):
            target = Path(raw[3:].strip().strip('"'))
            nd = target if target.is_absolute() else (cwd / target).resolve()
            if nd.exists() and nd.is_dir(): cwd = nd
            else: console.print(f"[bold red]Папка не найдена: {nd}[/bold red]")
            continue
        m = re.match(r'^oc\s+quest\s+"([^"]+)"(?:\s+(\d+))?(?:\s+(?:-m|--model)\s+(\S+))?$', raw, flags=re.I)
        if m:
            run_oc_quest(m.group(1), int(m.group(2) or 3), cwd, m.group(3)); continue
        if re.match(r'^oc\s+quest\b', raw, flags=re.I):
            console.print('[yellow]Укажите задачу в кавычках:[/yellow] [bold cyan]oc quest "ваша задача" 3[/bold cyan]')
            continue

        import base64
        ps_script = f"[Console]::InputEncoding=[Console]::OutputEncoding=$OutputEncoding=[System.Text.UTF8Encoding]::new($false); {raw}"
        encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
        subprocess.run(["powershell", "-NoProfile", "-EncodedCommand", encoded], cwd=str(cwd))
        _enforce_console_style()

if __name__ == "__main__":
    main()
