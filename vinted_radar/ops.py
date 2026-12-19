"""Удалённое обслуживание: последние строки журнала в памяти (/logs) и обновление из Git
(/update) — чтобы чинить и обновлять радар на Pi, не заходя на него по SSH."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import sys
import time
from collections import deque

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ================================================================ журнал
class RingHandler(logging.Handler):
    """Последние N строк журнала в памяти."""

    def __init__(self, capacity: int = 600):
        super().__init__(logging.INFO)
        self.lines: deque[tuple[int, str]] = deque(maxlen=capacity)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname).1s %(name)s: %(message)s",
                                            datefmt="%d.%m %H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append((record.levelno, mask(self.format(record))))
        except Exception:  # noqa: BLE001 — журнал не должен ронять программу
            pass

    def tail(self, n: int = 40, min_level: int = logging.INFO) -> list[str]:
        out = [line for lvl, line in self.lines if lvl >= min_level]
        return out[-n:]


LOGS = RingHandler()


def install_log_buffer() -> None:
    root = logging.getLogger()
    if LOGS not in root.handlers:
        root.addHandler(LOGS)


_SECRET_RES = [
    re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@"),            # https://user:token@github.com
    re.compile(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}\b"),            # токен Telegram-бота
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{10,}\b"),              # ключ Anthropic
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),             # токен GitHub
]


def mask(text: str) -> str:
    """Убрать из текста токены и пароли (журнал уходит в Telegram)."""
    text = _SECRET_RES[0].sub(r"\1***@", text)
    for rx in _SECRET_RES[1:]:
        text = rx.sub("***", text)
    return text


# ================================================================ обновление
async def run(*cmd: str, timeout: float = 120, cwd: str = ROOT) -> tuple[int, str]:
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=cwd, env=env,
                                                    stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)
    except FileNotFoundError:
        return 127, f"не найдена программа {cmd[0]}"
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, f"{cmd[0]}: не уложился в {timeout:.0f} с"
    return proc.returncode or 0, mask(out.decode("utf-8", "replace").strip())


def _file_hash(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return ""


async def check_updates(root: str = ROOT) -> dict:
    """{ok, error?, branch, current, remote, commits: [str], dirty}."""
    if not os.path.isdir(os.path.join(root, ".git")):
        return {"ok": False, "error": "это не Git-копия (скачано архивом) — обновляйте заново "
                                      "через git clone, см. README"}
    code, out = await run("git", "fetch", "--quiet", timeout=90, cwd=root)
    if code:
        return {"ok": False, "error": "git fetch не удался: " + out[-400:]}
    _, branch = await run("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=root)
    _, cur = await run("git", "rev-parse", "--short", "HEAD", cwd=root)
    code, remote = await run("git", "rev-parse", "--short", "@{u}", cwd=root)
    if code:
        return {"ok": False, "error": f"у ветки {branch} нет удалённой ветки (git branch -u)"}
    _, log_out = await run("git", "log", "--oneline", "--no-decorate", "-n", "15", "HEAD..@{u}",
                           cwd=root)
    _, dirty = await run("git", "status", "--porcelain", "--untracked-files=no", cwd=root)
    return {"ok": True, "branch": branch, "current": cur, "remote": remote,
            "commits": [x for x in log_out.splitlines() if x.strip()], "dirty": bool(dirty.strip())}


async def apply_update(root: str = ROOT, data_dir: str | None = None) -> dict:
    """git pull --ff-only и, если поменялись зависимости, pip install. {ok, log, version}.

    С data_dir запоминает прежнюю версию: если новая не запустится 3 раза подряд,
    deploy/guard.sh (systemd, перед каждым запуском) вернёт прежнюю."""
    req = os.path.join(root, "requirements.txt")
    before = _file_hash(req)
    _, old_full = await run("git", "rev-parse", "HEAD", cwd=root)
    code, out = await run("git", "pull", "--ff-only", timeout=120, cwd=root)
    log = ["$ git pull --ff-only", out[-800:]]
    if code:
        return {"ok": False, "log": "\n".join(log),
                "error": "git pull не удался (локальные правки или нет доступа к GitHub)"}
    if _file_hash(req) != before:
        code, out = await run(sys.executable, "-m", "pip", "install", "-q", "-r", req,
                              timeout=1200, cwd=root)
        log += ["$ pip install -r requirements.txt", out[-800:] or "ok"]
        if code:
            return {"ok": False, "log": "\n".join(log), "error": "pip install не удался"}
    _, ver = await run("git", "rev-parse", "--short", "HEAD", cwd=root)
    if data_dir and re.fullmatch(r"[0-9a-f]{7,40}", old_full or "") and not ver.startswith(old_full[:7]):
        mark_pending(data_dir, old_full, ver)
    return {"ok": True, "log": "\n".join(log), "version": ver}


# ================================================================ откат неудачного обновления
PENDING = "update_pending.json"          # обновились, но новая версия ещё не подтвердила, что жива
ATTEMPTS = "update_attempts"             # сколько раз systemd запускал её (считает guard.sh)
ROLLED_BACK = "update_rolled_back.json"  # guard.sh вернул прежнюю версию
HEALTHY_AFTER_S = 90                     # столько секунд без падения — обновление удалось


def mark_pending(data_dir: str, old: str, new: str) -> None:
    os.makedirs(data_dir, exist_ok=True)
    with open(os.path.join(data_dir, PENDING), "w", encoding="utf-8") as f:
        json.dump({"from": old, "to": new, "ts": time.time()}, f)
    _remove(os.path.join(data_dir, ATTEMPTS))


def _read_json(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def confirm_update(data_dir: str) -> dict | None:
    """Новая версия проработала HEALTHY_AFTER_S — снять пометку. Вернёт {from, to} или None."""
    info = _read_json(os.path.join(data_dir, PENDING))
    if info is None:
        return None
    _remove(os.path.join(data_dir, PENDING))
    _remove(os.path.join(data_dir, ATTEMPTS))
    return info


def take_rollback_note(data_dir: str) -> dict | None:
    """Если guard.sh откатил обновление — {from, to, ...} (и пометка снимается)."""
    path = os.path.join(data_dir, ROLLED_BACK)
    info = _read_json(path)
    if info is not None:
        _remove(path)
    return info


def git_version(root: str = ROOT) -> str:
    """Короткий хеш коммита или пусто (без Git)."""
    import subprocess
    if not os.path.isdir(os.path.join(root, ".git")):
        return ""
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True,
                           text=True, timeout=5)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def restart_process() -> None:
    """Перезапустить себя тем же интерпретатором с теми же аргументами (работает и без systemd)."""
    logging.shutdown()
    args = [sys.executable, "-m", "vinted_radar", *sys.argv[1:]]
    if sys.platform == "win32":
        import subprocess
        # без окна и отдельно от родителя; вывод (лог) наследуется
        subprocess.Popen(args, creationflags=0x08000000 | 0x00000008, close_fds=False)  # NO_WINDOW | DETACHED
        os._exit(0)
    os.execv(sys.executable, args)
