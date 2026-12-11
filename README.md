# ⚡ VozduxCMD — AI Orchestrator Terminal & Dual-Pane Commander

Киберпанк-терминал поверх Python & Rich для вайбкодеров: объединяет обычный системный shell, параллельный распределитель задач для AI-агентов (`oc quest`), общую память контекста (`AGENTS.md` + `perepiska.md`) и встроенный двухпанельный файловый командер (`mc`).

## ✨ Фичи
- **`oc quest "задача" N`** — разбивает задачу на `N` независимых подзадач и параллельно раскидывает по AI-воркерам (OpenCode CLI / Claude / Aider) с live-таблицей прогресса и офлайн-очередью `pending_fixes/`.
- **Единый контекст (`AGENTS.md` + `perepiska.md`)** — воркеры автоматически читают правила проекта и отчитываются в общий лог.
- **`mc`** — встроенный двухпанельный файловый менеджер прямо в окне терминала (`Tab`, `Enter`, `F5` копирование, `F7` создание папки, `Esc` выход без мусора в буфере).
- **Нативный Shell** — любая привычная команда (`git`, `python`, `npm`, `powershell`) работает прямо из строки приглашения.

## 🚀 Быстрый старт
```bash
git clone https://github.com/VOZDUXAN-vibe/VozduxCMD.git
cd VozduxCMD
pip install -r requirements.txt
python vozdux_cmd.py
```


