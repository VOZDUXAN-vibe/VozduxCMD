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
BANNER = r"""
██╗   ██╗ ██████╗ ███████╗██████╗ ██╗   ██╗██╗  ██╗ ██████╗███╗   ███╗██████╗ 
██║   ██║██╔═══██╗╚══███╔╝██╔══██╗██║   ██║╚██╗██╔╝██╔════╝████╗ ████║██╔══██╗
██║   ██║██║   ██║  ███╔╝ ██║  ██║██║   ██║ ╚███╔╝ ██║     ██╔████╔██║██║  ██║
╚██╗ ██╔╝██║   ██║ ███╔╝  ██║  ██║██║   ██║ ██╔██╗ ██║     ██║╚██╔╝██║██║  ██║
 ╚████╔╝ ╚██████╔╝███████╗██████╔╝╚██████╔╝██╔╝ ██╗╚██████╗██║ ╚═╝ ██║██████╔╝
  ╚═══╝   ╚═════╝ ╚══════╝╚═════╝  ╚═════╝ ╚═╝  ╚═╝ ╚═════╝╚═╝     ╚═╝╚═════╝ """

def ensure_workspace(cwd: Path):
    agents = cwd / "AGENTS.md"
    if not agents.exists():
        agents.write_text("# Правила проекта (VozduxCMD)\n\n- Пиши чистый модульный код.\n- Фиксируй итоги в `perepiska.md`.\n", encoding="utf-8")
    chat = cwd / "perepiska.md"
    if not chat.exists():
        chat.write_text("# Переписка AI-воркеров\n\n## Записи\n\n", encoding="utf-8")

def log_perepiska(cwd: Path, author: str, status: str, text: str):
    ensure_workspace(cwd)
    chat = cwd / "perepiska.md"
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
            out_dir = cwd / "pending_fixes"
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
                out_dir = cwd / "pending_fixes"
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
    while True:
        console.clear()
        def _list(p: Path):
            res = [p.parent] if p.parent != p else []
            try: res += sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
            except Exception: pass
            return res[:18]
        l_items, r_items = _list(l_dir), _list(r_dir)
        l_idx, r_idx = min(l_idx, max(0, len(l_items)-1)), min(r_idx, max(0, len(r_items)-1))

        def _pane(title: Path, items: list[Path], idx: int, active: bool) -> Table:
            t = Table(title=str(title), title_style="bold bright_green" if active else "dim", box=box.ROUNDED, border_style="bright_cyan" if active else "dim", expand=True)
            t.add_column("Имя", ratio=3); t.add_column("Размер", justify="right", width=10)
            for r_i, it in enumerate(items):
                is_up = (r_i == 0 and it == title.parent and title.parent != title)
                lbl = "📁 .." if is_up else (f"📁 {it.name}" if it.is_dir() else f"📄 {it.name}")
                sz = "<DIR>" if (is_up or it.is_dir()) else f"{it.stat().st_size // 1024} КБ"
                if active and r_i == idx:
                    t.add_row(f"[black on bright_cyan] {lbl} [/black on bright_cyan]", f"[black on bright_cyan]{sz}[/black on bright_cyan]")
                else:
                    t.add_row(lbl, f"[dim]{sz}[/dim]")
            return t

        grid = Table.grid(expand=True); grid.add_column(ratio=1); grid.add_column(ratio=1)
        grid.add_row(_pane(l_dir, l_items, l_idx, side == 0), _pane(r_dir, r_items, r_idx, side == 1))
        console.print(Panel(grid, title="[bold bright_cyan]VOZDUX COMMANDER[/bold bright_cyan]", subtitle="[dim]Tab: панель | Enter: открыть | F5: копировать | F7: папка | Esc: выход[/dim]", border_style="cyan"))

        ch = msvcrt.getch()
        if ch == b"\x1b": console.clear(); break
        elif ch == b"\t": side = 1 - side
        elif ch == b"\r":
            cur = l_items[l_idx] if side == 0 else r_items[r_idx]
            if cur.is_dir():
                if side == 0: l_dir, l_idx = cur, 0
                else: r_dir, r_idx = cur, 0
            else: os.startfile(str(cur))
        elif ch in (b"\x00", b"\xe0"):
            k = msvcrt.getch()
            if k == b"H":
                if side == 0: l_idx = max(0, l_idx - 1)
                else: r_idx = max(0, r_idx - 1)
            elif k == b"P":
                if side == 0: l_idx = min(len(l_items) - 1, l_idx + 1)
                else: r_idx = min(len(r_items) - 1, r_idx + 1)
            elif k == b"?":
                src = l_items[l_idx] if side == 0 else r_items[r_idx]
                dst_dir = r_dir if side == 0 else l_dir
                if src.exists() and src != src.parent:
                    dst = dst_dir / src.name
                    shutil.copytree(src, dst, dirs_exist_ok=True) if src.is_dir() else shutil.copy2(src, dst)
            elif k == b"A":
                name = console.input("[bold cyan]Имя новой папки:[/bold cyan] ").strip()
                if name: ((l_dir if side == 0 else r_dir) / name).mkdir(parents=True, exist_ok=True)
COMMANDS = ['oc quest "', "mc", "chat", "stats", "gui", "help", "cd ", "cls", "exit"]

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

    s = re.sub(r"[\r\n\t]+", " ", text).strip()
    if not s:
        return ""

    # Сложные однострочные конвейеры PowerShell (с |, ;, $, =) чистим только от лишних пробелов по краям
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


def _wrap_words(prefix_len: int, text: str, width: int) -> list[str]:
    lines = [""]
    cur_len = prefix_len
    for para_i, para in enumerate(text.split("\n")):
        if para_i > 0:
            lines.append("")
            cur_len = 0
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
                lines[-1] += part
                cur_len += len(part)
                tok = tok[space:]
    return lines

def read_cmd_with_tab(prompt_str: str, cwd: Path, history: list[str]) -> str:
    if os.name != "nt":
        return _fix_command_syntax(console.input(prompt_str))
    import msvcrt
    prefix_txt = Text.from_markup(prompt_str)
    buf: list[str] = []
    hist_idx = len(history)
    matches: list[str] = []
    m_idx = 0
    prev_rows = 1

    def _redraw():
        nonlocal prev_rows
        w = max(40, shutil.get_terminal_size((100, 25)).columns - 1)
        if prev_rows > 1:
            sys.stdout.write(f"\033[{prev_rows - 1}A")
        sys.stdout.write("\r\033[J")
        lines = _wrap_words(len(prefix_txt.plain), "".join(buf), w)
        first = prefix_txt.copy()
        first.append(lines[0], style="white")
        console.print(first, end="")
        for extra in lines[1:]:
            sys.stdout.write("\n")
            console.print(Text(extra, style="white"), end="")
        sys.stdout.flush()
        prev_rows = len(lines)

    _redraw()
    while True:
        ch = msvcrt.getwch()
        if ch in ("\r", "\n"):
            if msvcrt.kbhit():
                buf.append("\n")
                matches.clear()
                continue
            import ctypes
            is_shift = bool(ctypes.windll.user32.GetKeyState(0x10) & 0x8000)
            if is_shift:
                buf.append("\n")
                matches.clear()
                _redraw()
                continue
            print()
            raw_entered = "".join(buf).strip()
            fixed = _fix_command_syntax(raw_entered)
            if fixed and fixed != raw_entered:
                console.print(f"[dim cyan][Автоисправление][/dim cyan] [white]{fixed}[/white]")
            return fixed
        elif ch == "\x03":
            raise KeyboardInterrupt
        elif ch == "\x16":
            clip = _get_clipboard_text()
            if clip:
                norm = clip.replace("\r\n", "\n").replace("\r", "\n")
                if "@'" not in norm and '@"' not in norm:
                    norm = re.sub(r"[\n\t]+", " ", norm)
                buf.extend(list(norm))
                matches.clear()
                _redraw()
        elif ch == "\x08":
            if buf:
                buf.pop(); matches.clear(); _redraw()
        elif ch == "\t":
            cur = "".join(buf)
            if not matches:
                if " " not in cur:
                    matches = [cmd for cmd in COMMANDS if cmd.startswith(cur.lower())]
                else:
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
                buf = list(matches[m_idx % len(matches)]); m_idx += 1; _redraw()
        elif ch in ("\x00", "\xe0"):
            k = msvcrt.getwch()
            if k == "R":
                import ctypes
                if ctypes.windll.user32.GetKeyState(0x10) & 0x8000:
                    clip = _get_clipboard_text()
                    if clip:
                        norm = clip.replace("\r\n", "\n").replace("\r", "\n")
                        if "@'" not in norm and '@"' not in norm:
                            norm = re.sub(r"[\n\t]+", " ", norm)
                        buf.extend(list(norm))
                        matches.clear()
                        _redraw()
                    continue
            if k == "H" and history:
                hist_idx = max(0, hist_idx - 1); buf = list(history[hist_idx]); matches.clear(); _redraw()
            elif k == "P" and history:
                hist_idx = min(len(history), hist_idx + 1); buf = list(history[hist_idx]) if hist_idx < len(history) else []; matches.clear(); _redraw()
        elif ch.isprintable():
            buf.append(ch); matches.clear()
            if not msvcrt.kbhit():
                _redraw()

def main():
    cwd = Path.cwd(); ensure_workspace(cwd); history: list[str] = []
    console.print(Panel(Text(BANNER, style="bold bright_cyan"), subtitle="[dim]help | oc quest \"задача\" 3 | mc | chat | stats | gui | cd <путь> | exit[/dim]", border_style="cyan"))

    while True:
        try:
            raw = read_cmd_with_tab(f"[bold bright_cyan]VozduxCMD[/bold bright_cyan] [dim]{cwd}>[/dim] ", cwd, history)
            if raw: history.append(raw)
        except (EOFError, KeyboardInterrupt):
            break
        if not raw: continue
        low = raw.lower()
        if low in ("exit", "quit"): break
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
            t.add_row("<любая команда>", "Выполняется напрямую в PowerShell")
            console.print(t); continue
        if low == "chat":
            if not (cwd / "perepiska.md").exists():
                console.print('[dim]Записей переписки пока нет. Запустите oc quest "задача" 2[/dim]')
                continue
            t = Table(title="Переписка нейронок (perepiska.md)", box=box.ROUNDED, border_style="cyan", expand=True)
            t.add_column("Запись", style="white")
            for ln in [l for l in (cwd / "perepiska.md").read_text(encoding="utf-8", errors="ignore").splitlines() if l.startswith("- [")][:10]:
                t.add_row(ln)
            console.print(t)
            continue
        if low == "stats":
            t = Table(title="Статистика VOZDUX", box=box.ROUNDED, border_style="green")
            t.add_column("Раздел", style="bold yellow"); t.add_column("Данные")
            for fn, label in (("tank_stats.json", "Полигон"), ("playtime.json", "Часы")):
                p = cwd / fn
                if p.exists(): t.add_row(label, p.read_text(encoding="utf-8").strip())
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

        subprocess.run(["powershell", "-NoProfile", "-Command", raw], cwd=str(cwd))
        _enforce_console_style()

if __name__ == "__main__":
    main()
