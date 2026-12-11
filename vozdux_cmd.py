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

if os.name == "nt": os.system("")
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

def has_internet() -> bool:
    import socket
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=1.2).close()
        return True
    except Exception:
        return False

def run_oc_quest(task: str, n_workers: int, cwd: Path):
    n = max(1, min(6, n_workers))
    log_perepiska(cwd, "Admin (VozduxCMD)", "в работе", f"oc quest: {task} (воркеров: {n})")
    parts = [s.strip() for s in re.split(r"[;\n]+|\d+\.\s+", task) if s.strip()]
    subtasks = parts[:n] if len(parts) >= n else [f"Часть {i+1}/{n} задачи ({cwd}): {task}" for i in range(n)]
    cli = find_ai_cli() if has_internet() else None if has_internet() else None
    statuses = ["ожидание..." for _ in range(n)]; start_times = [time.time() for _ in range(n)]; done_flags = [False for _ in range(n)]
    active_procs: list[subprocess.Popen] = []
    cancel_event = threading.Event()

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
    lock = threading.Lock()

    def _make_table() -> Table:
        tbl = Table(box=box.ROUNDED, border_style="bright_cyan", expand=True)
        tbl.add_column("Узел", style="bold cyan", width=16)
        tbl.add_column("Состояние / Задача", style="white")
        tbl.add_row(Text("[Admin]", style="bold cyan"), f'[bold]oc quest "{task}" {n}[/bold]')
        tbl.add_row(Text("[orkestrator]", style="bold yellow"), f"[yellow]делю на {n}[/yellow]")
        with lock:
            for i, st in enumerate(statuses):
                style = "green" if "готово" in st else ("yellow" if "офлайн" in st or "работа" in st else "red")
                el = int(time.time() - start_times[i]) if not done_flags[i] else 0; prefix = f"[{el}с] " if not done_flags[i] else ""; tbl.add_row(Text(f"[worker {i+1}]", style="bold cyan"), Text(prefix + st, style=style))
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
            proc = subprocess.Popen(
                [cli, "run", prompt, "--format", "json"],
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
                    txt = ev.get("text") or ev.get("part", {}).get("text") or ev.get("tool") or ev.get("type") or ""
                    if txt:
                        last_msg = " ".join(str(txt).split())
                        with lock: statuses[idx] = f"[{sec}с] {last_msg[:68]}"
                except Exception:
                    with lock: statuses[idx] = f"[{sec}с] {line[:68]}"
            rc = proc.wait()
            sec = int(time.time() - t_start)
            summary = last_msg[:85] if last_msg else sub[:70]
            with lock: done_flags[idx] = True; statuses[idx] = f"готово ({sec}с): {summary}" if rc == 0 else f"код {rc} ({sec}с): {summary}"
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
        with ThreadPoolExecutor(max_workers=n) as pool:
            futs = [pool.submit(_worker, i, subtasks[i]) for i in range(n)]
            for f in futs: f.result()
        t_ui.join(timeout=1)
        live.update(_make_table())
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

def _wrap_words(prefix_len: int, text: str, width: int) -> list[str]:
    lines = [""]
    cur_len = prefix_len
    for tok in re.findall(r"\S+\s*|\s+", text):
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
        return console.input(prompt_str).strip()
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
            print()
            return "".join(buf).strip()
        elif ch == "\x03":
            raise KeyboardInterrupt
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
        m = re.match(r'^oc\s+quest\s+"([^"]+)"(?:\s+(\d+))?$', raw, flags=re.I)
        if m:
            run_oc_quest(m.group(1), int(m.group(2) or 3), cwd); continue

        subprocess.run(["powershell", "-NoProfile", "-Command", raw], cwd=str(cwd))

if __name__ == "__main__":
    main()



















