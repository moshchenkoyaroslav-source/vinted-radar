"""Здоровье Raspberry Pi: температура, питание, место на карте, память, нагрузка.

Всё читается из /sys и /proc без внешних утилит; на Windows/macOS поля просто пустые."""
from __future__ import annotations

import os
import shutil
import subprocess
import time

THERMAL = "/sys/class/thermal/thermal_zone0/temp"
THROTTLED_FILES = ("/sys/devices/platform/soc/soc:firmware/get_throttled",
                   "/sys/devices/platform/soc/soc:firmware/raspberrypi-hwmon/throttled")
# биты vcgencmd get_throttled
UNDERVOLT_NOW, THROTTLED_NOW, UNDERVOLT_EVER, THROTTLED_EVER = 0x1, 0x4, 0x10000, 0x40000

TEMP_ALERT_C = 80.0
DISK_ALERT_MB = 500


def _read(path: str) -> str | None:
    try:
        with open(path, encoding="ascii") as f:
            return f.read().strip()
    except OSError:
        return None


def cpu_temp() -> float | None:
    raw = _read(THERMAL)
    try:
        return round(int(raw) / 1000, 1) if raw else None
    except ValueError:
        return None


def throttled() -> int | None:
    for p in THROTTLED_FILES:
        raw = _read(p)
        if raw:
            try:
                return int(raw, 16)
            except ValueError:
                pass
    if shutil.which("vcgencmd"):
        try:
            out = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True,
                                 timeout=2).stdout
            return int(out.strip().split("=")[-1], 16)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    return None


def meminfo() -> tuple[float | None, float | None]:
    raw = _read("/proc/meminfo")
    if not raw:
        return None, None
    vals = {}
    for line in raw.splitlines():
        k, _, v = line.partition(":")
        try:
            vals[k] = int(v.split()[0]) / 1024
        except (IndexError, ValueError):
            pass
    return vals.get("MemAvailable"), vals.get("MemTotal")


def uptime_s() -> float | None:
    raw = _read("/proc/uptime")
    try:
        return float(raw.split()[0]) if raw else None
    except ValueError:
        return None


def system_health(data_dir: str, db_path: str | None = None) -> dict:
    h: dict = {"temp_c": cpu_temp(), "throttled": throttled()}
    try:
        du = shutil.disk_usage(data_dir if os.path.isdir(data_dir) else ".")
        h["disk_free_mb"] = round(du.free / 2**20)
        h["disk_total_mb"] = round(du.total / 2**20)
    except OSError:
        h["disk_free_mb"] = h["disk_total_mb"] = None
    avail, total = meminfo()
    h["mem_avail_mb"] = round(avail) if avail else None
    h["mem_total_mb"] = round(total) if total else None
    try:
        h["load1"] = round(os.getloadavg()[0], 2)
    except (OSError, AttributeError):
        h["load1"] = None
    h["uptime_s"] = uptime_s()
    size = 0
    if db_path and os.path.exists(db_path):
        for suffix in ("", "-wal", "-shm"):
            try:
                size += os.path.getsize(db_path + suffix)
            except OSError:
                pass
    h["db_mb"] = round(size / 2**20, 1) if size else 0.0
    t = h["throttled"]
    h["undervoltage_now"] = bool(t and t & UNDERVOLT_NOW)
    h["undervoltage_ever"] = bool(t and t & UNDERVOLT_EVER)
    h["throttled_now"] = bool(t and t & THROTTLED_NOW)
    h["checked_at"] = time.time()
    return h


def problems(h: dict) -> list[tuple[str, str]]:
    """[(ключ, текст)] — что требует внимания."""
    out = []
    if h.get("temp_c") is not None and h["temp_c"] >= TEMP_ALERT_C:
        out.append(("temp", f"🌡 Pi перегревается: {h['temp_c']:.0f} °C — нужен радиатор/вентилятор "
                            "или корпус с вентиляцией"))
    if h.get("undervoltage_now"):
        out.append(("power", "⚡ Pi не хватает питания (under-voltage) — нужен блок питания 5 В / 3 А "
                             "(официальный для Pi 4/5) и короткий кабель"))
    if h.get("disk_free_mb") is not None and h["disk_free_mb"] < DISK_ALERT_MB:
        out.append(("disk", f"💾 На карте памяти осталось {h['disk_free_mb']} МБ — уменьшите "
                            "«Хранить историю, дней» или удалите старые копии в data/backups"))
    if h.get("mem_avail_mb") is not None and h.get("mem_total_mb") and h["mem_avail_mb"] < 50:
        out.append(("mem", f"🧠 Мало свободной памяти: {h['mem_avail_mb']} МБ"))
    return out


def health_line(h: dict) -> str:
    """Одна строка для /status."""
    parts = []
    if h.get("temp_c") is not None:
        parts.append(f"🌡 {h['temp_c']:.0f} °C")
    if h.get("disk_free_mb") is not None:
        free = h["disk_free_mb"]
        parts.append(f"💾 свободно {free / 1024:.1f} ГБ" if free >= 1024 else f"💾 свободно {free} МБ")
    if h.get("mem_avail_mb") is not None:
        parts.append(f"🧠 {h['mem_avail_mb']} МБ RAM свободно")
    if h.get("load1") is not None:
        parts.append(f"нагрузка {h['load1']:g}")
    parts.append(f"база {h.get('db_mb', 0):g} МБ")
    if h.get("undervoltage_now"):
        parts.append("⚡ НЕ ХВАТАЕТ ПИТАНИЯ")
    elif h.get("undervoltage_ever"):
        parts.append("⚡ были просадки питания")
    return " · ".join(parts)
