"""Самопроверка установки: `python -m vinted_radar doctor` — всё ли готово на Raspberry Pi.

Каждая проверка — ✅ / ⚠️ / ❌ и подсказка, что сделать. Секреты (токены) не печатаются."""
from __future__ import annotations

import os
import platform
import re
import shutil
import sys
from dataclasses import dataclass

ICON = {"ok": "✅", "warn": "⚠️", "fail": "❌", "info": "ℹ️"}


@dataclass
class Check:
    status: str          # ok | warn | fail | info
    name: str
    text: str
    hint: str = ""

    def line(self) -> str:
        out = f"{ICON[self.status]} {self.name}: {self.text}"
        if self.hint:
            out += f"\n   → {self.hint}"
        return out


# ------------------------------------------------------------------ системные мелочи
def root_device(mounts: str | None = None) -> str | None:
    """Устройство, с которого смонтирован корень «/»."""
    if mounts is None:
        try:
            with open("/proc/mounts", encoding="utf-8") as f:
                mounts = f.read()
        except OSError:
            return None
    for line in mounts.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "/":
            return parts[0]
    return None


def storage_kind(dev: str | None) -> str:
    """sd — карта памяти, nvme — SSD NVMe, usb — диск или флешка по USB, other — не знаю."""
    name = os.path.basename(dev or "")
    if name.startswith("mmcblk"):
        return "sd"
    if name.startswith("nvme"):
        return "nvme"
    if re.match(r"sd[a-z]", name):
        return "usb"
    return "other"


async def telegram_me(token: str) -> dict:
    """getMe — проверка токена. Возвращает {"ok": bool, "username"?, "status"?}."""
    import aiohttp
    url = f"https://api.telegram.org/bot{token}/getMe"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        async with s.get(url) as r:
            data = await r.json(content_type=None)
            res = data.get("result") or {}
            return {"ok": bool(data.get("ok")), "status": r.status, "username": res.get("username")}


async def ollama_models(url: str) -> list[str]:
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as s:
        async with s.get(url.rstrip("/") + "/api/tags") as r:
            data = await r.json(content_type=None)
            return [m.get("name", "") for m in data.get("models", [])]


# ------------------------------------------------------------------ проверки
async def run_checks(app, vinted: bool = True) -> list[Check]:
    from .health import problems, system_health
    out: list[Check] = []
    add = out.append

    v = sys.version_info
    machine = platform.machine()
    if v < (3, 11):
        add(Check("fail", "Python", f"{v.major}.{v.minor}", "нужен Python 3.11+"))
    else:
        add(Check("ok", "Python", f"{v.major}.{v.minor} · {machine}"))
    if machine in ("armv7l", "armv6l"):
        add(Check("warn", "Система", "32-битная", "поставьте 64-битную Raspberry Pi OS (uname -m → aarch64)"))

    # Telegram
    token = app.env.telegram_token
    if not token:
        add(Check("fail", "Telegram", "токен не задан", "впишите TELEGRAM_TOKEN= в файл .env и "
                  "перезапустите: sudo systemctl restart vinted-radar"))
    elif not re.match(r"^\d{5,}:[\w-]{30,}$", token):
        add(Check("fail", "Telegram", "токен не похож на токен бота",
                  "скопируйте его заново у @BotFather (вид 123456789:AA…)"))
    else:
        try:
            me = await telegram_me(token)
            if me["ok"]:
                add(Check("ok", "Telegram", f"бот @{me.get('username')}"))
            else:
                add(Check("fail", "Telegram", f"Telegram не принял токен (HTTP {me.get('status')})",
                          "токен неверный или отозван — новый у @BotFather → /token"))
        except Exception as e:  # noqa: BLE001 — сеть, DNS
            add(Check("warn", "Telegram", f"нет связи с api.telegram.org ({type(e).__name__})",
                      "проверьте интернет на Pi"))
    chats = app.db.chats()
    if chats:
        add(Check("ok", "Чат", f"привязано: {len(chats)}"))
    else:
        add(Check("warn", "Чат", "ни один чат не привязан",
                  f"отправьте боту /start {app.db.secret('pairing_code', 4)}"))

    # Vinted
    if vinted:
        from .engine.watch import Watch
        from .vinted.errors import Blocked, RateLimited, VintedError
        try:
            items = await app.client.search_html(Watch(query="nike"))
            add(Check("ok" if items else "warn", "Vinted",
                      f"поиск работает: {len(items)} объявлений" if items else "поиск вернул 0 объявлений",
                      "" if items else "запустите python -m vinted_radar diagnose и пришлите вывод"))
        except (Blocked, RateLimited) as e:
            add(Check("fail", "Vinted", f"ограничил запросы ({e})",
                      "подождите 10–30 минут; не запускайте проверки слишком часто"))
        except VintedError as e:
            add(Check("fail", "Vinted", f"{type(e).__name__}: {str(e)[:120]}",
                      "python -m vinted_radar diagnose — подробнее"))
        finally:
            try:
                await app.client.close()
            except Exception:  # noqa: BLE001
                pass
    else:
        add(Check("info", "Vinted", "не проверял (--no-vinted)"))

    # веб
    if app.db.get_setting("web_password_hash"):
        add(Check("ok", "Веб-интерфейс", f"порт {app.env.web_port}, пароль задан"))
    else:
        add(Check("warn", "Веб-интерфейс", f"порт {app.env.web_port}, без пароля",
                  "задайте пароль: python -m vinted_radar password (или в Настройках)"))

    # необязательное
    try:
        import PIL  # noqa: F401
        add(Check("ok", "Сравнение фото", "Pillow установлен"))
    except ImportError:
        add(Check("warn", "Сравнение фото", "нет Pillow", ".venv/bin/pip install -r requirements.txt"))

    out += await _ai_checks(app)
    out += await _git_check()

    # железо
    dev = root_device()
    kind = storage_kind(dev)
    if kind == "sd":
        add(Check("info", "Диск", f"система на SD-карте ({dev})",
                  "работает; для 24/7 надёжнее SSD — см. README «Pi на SSD»"))
    elif kind in ("nvme", "usb"):
        add(Check("ok", "Диск", f"система на {'SSD NVMe' if kind == 'nvme' else 'USB-диске'} ({dev})"))
    h = system_health(app.env.data_dir, app.env.db_path)
    mem = h.get("mem_total_mb")
    if mem:
        add(Check("ok", "Память", f"{mem / 1024:.1f} ГБ, свободно {h.get('mem_avail_mb')} МБ"))
    if h.get("temp_c") is not None:
        add(Check("ok", "Температура", f"{h['temp_c']:.0f} °C"))
    if h.get("undervoltage_ever") and not h.get("undervoltage_now"):
        add(Check("warn", "Питание", "с момента включения было падение напряжения",
                  "блок питания 5 В / 3 А (для Pi 5 — 5 А) и короткий кабель"))
    for _, text in problems(h):
        add(Check("warn", "Pi", text))
    if h.get("disk_free_mb") is not None:
        add(Check("ok", "Место", f"свободно {h['disk_free_mb'] / 1024:.1f} ГБ, база {h.get('db_mb')} МБ"))

    # служба
    if shutil.which("systemctl"):
        from .ops import run
        code, state = await run("systemctl", "is-active", "vinted-radar", timeout=10)
        state = (state.strip().splitlines() or [""])[0]
        if state == "active":
            add(Check("ok", "Служба", "vinted-radar работает"))
        elif state not in ("inactive", "failed", "activating", "deactivating", "unknown", ""):
            add(Check("info", "Служба", "systemd недоступен — запускайте вручную: "
                      "python -m vinted_radar run"))
        else:
            add(Check("warn", "Служба", f"vinted-radar: {state or 'не найдена'}",
                      "sudo systemctl enable --now vinted-radar · логи: journalctl -u vinted-radar -n 50"))
    return out


async def _ai_checks(app) -> list[Check]:
    s = app.settings
    p = str(s["ai_provider"]).strip().lower()
    if p == "off":
        return [Check("info", "Модель", "выключена — всё основное работает без неё")]
    if p == "local":
        url, model = str(s["ai_local_url"]), str(s["ai_local_model"])
        try:
            names = await ollama_models(url)
        except Exception as e:  # noqa: BLE001
            return [Check("fail", "Модель", f"нет связи с Ollama ({url}, {type(e).__name__})",
                          "curl -fsSL https://ollama.com/install.sh | sh — или проверьте ai_local_url")]
        if model in names or f"{model}:latest" in names:
            out = [Check("ok", "Модель", f"Ollama · {model}"
                         + (" · быстрый режим" if s["ai_local_fast"] else ""))]
            from .health import meminfo
            _, total = meminfo()
            if total and total < 6000:
                out.append(Check("warn", "Модель", f"памяти {total / 1024:.1f} ГБ — модели на 4 млрд "
                                 "параметров будет тесно", "возьмите лёгкую: qwen3-vl:2b"))
            return out
        return [Check("fail", "Модель", f"{model} не скачана (есть: {', '.join(names) or 'ничего'})",
                      f"ollama pull {model}")]
    if p == "claude":
        problem = app.ai.setup_problem()
        return [Check("fail" if problem else "ok", "Модель", problem or "Claude API настроен")]
    return [Check("fail", "Модель", f"неизвестный ai_provider «{p}»", "/settings ai_provider off")]


async def _git_check() -> list[Check]:
    from .ops import ROOT, check_updates
    if not os.path.isdir(os.path.join(ROOT, ".git")):
        return [Check("info", "Обновления", "не Git-копия — /update работать не будет",
                      "ставьте через git clone (README)")]
    info = await check_updates(ROOT)
    if not info["ok"]:
        err = info["error"]
        hint = ("репозиторий приватный: настройте доступ без пароля (ключ SSH или сохранённый токен "
                "GitHub), иначе /update не сработает" if "fetch" in err else "")
        from .ops import mask
        return [Check("warn", "Обновления", mask(err)[:200], hint)]
    n = len(info["commits"])
    return [Check("ok", "Обновления", f"ветка {info['branch']} · {info['current']}"
                  + (f" · доступно {n} новых — /update" if n else " · последняя версия"))]


def report(checks: list[Check]) -> tuple[str, int]:
    lines = [c.line() for c in checks]
    fails = sum(c.status == "fail" for c in checks)
    warns = sum(c.status == "warn" for c in checks)
    if fails:
        lines.append(f"\nИсправьте ❌ ({fails}) — без этого радар не заработает как надо.")
    elif warns:
        lines.append(f"\nВсё работает. Есть советы ⚠️ ({warns}).")
    else:
        lines.append("\nВсё готово 👍")
    return "\n".join(lines), 1 if fails else 0
