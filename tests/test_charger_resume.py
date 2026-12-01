r"""Тести розумного відновлення зарядки (ChargerController).

Ключовий інваріант: якщо знімок інвертора (deye_local) зникає під час
перевірки відновлення, resume-watch НЕ замерзає — ведемо його по /status
самої станції (там є і напруга, і факт зарядки).

Запуск:  .venv\Scripts\python.exe tests\test_charger_resume.py
Також сумісно з pytest (функції test_*).
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Settings
from app.models import InverterSnapshot
from app.charger import ChargerController

TZ = ZoneInfo("Europe/Kyiv")


class _FakeNotifier:
    def __init__(self) -> None:
        self.msgs: list = []

    def enqueue(self, text: str) -> None:
        self.msgs.append(text)


def _make(**over):
    kw = dict(charger_control_enabled=True, charger_host="1.2.3.4",
              charger_confirm_polls=1, charger_resume_delay_seconds=10,
              charger_smart_resume_enabled=True, charger_resume_min_voltage=215,
              charger_resume_voltage_stable_seconds=6, charger_resume_max_wait_seconds=60,
              charger_resume_confirm_seconds=8, charger_resume_nudge_interval_seconds=30,
              charger_resume_deadline_seconds=120, charger_start_watch_seconds=20)
    kw.update(over)
    s = Settings(_env_file=None, **kw)
    n = _FakeNotifier()
    c = ChargerController(s, n)
    c._locked_by_us = False
    c._session_interrupted = False
    c._save_locked_flag = lambda v: setattr(c, "_locked_by_us", v)
    c._save_session_interrupted = lambda v: setattr(c, "_session_interrupted", v)
    clk = {"t": datetime(2026, 12, 1, 22, 0, 0, tzinfo=TZ)}
    c._now = lambda: clk["t"]
    station = {"loc": 0, "state": 0, "amp1": 0, "wat": 0, "volt": 2240}  # 224.0 В
    reach = {"ok": True}
    nud = {"n": 0}

    async def fake_status():
        return dict(station) if reach["ok"] else None

    async def fake_set_lock(v):
        station["loc"] = int(v)
        return True

    async def fake_nudge():
        nud["n"] += 1
        await fake_set_lock(1)
        await fake_set_lock(0)

    c.fetch_status = fake_status
    c._set_lock = fake_set_lock
    c._nudge = fake_nudge
    return c, n, clk, station, nud, reach


def _snap(grid, volt):
    return InverterSnapshot(ts=datetime.now(TZ), online=True,
                            grid_present=grid, grid_voltage=volt)


async def _enter_resume(c, clk, st):
    """Довести контролер до стану resume-watch (перервана активна сесія,
    світло повернулось, напруга тверда -> розблоковано)."""
    st.update(loc=0, state=3, amp1=16000)
    await c.process(_snap(True, 230))
    for _ in range(2):                      # світло зникло -> STOP, lock=1
        await c.process(_snap(False, 2)); clk["t"] += timedelta(seconds=5)
    st.update(state=0, amp1=0)
    for _ in range(5):                      # тверда напруга -> розблок, resume-watch
        await c.process(_snap(True, 230)); clk["t"] += timedelta(seconds=5)
    assert st["loc"] == 0 and c._resume_until is not None


def test_resume_nudges_without_inverter_snapshot():
    """snap=None (джерело завмерло), але станція відповідає з твердою напругою —
    нудж має спрацювати по /status станції, а старт — дати START."""
    async def run():
        c, n, clk, st, nud, reach = _make()
        await _enter_resume(c, clk, st)
        base = nud["n"]
        c._last_nudge_ts = None
        clk["t"] += timedelta(seconds=10)
        await c.process(None)               # знімка інвертора нема
        assert nud["n"] - base == 1, "мав штовхнути по /status навіть без знімка"
        st.update(state=3, amp1=16000)      # авто поїхало
        await c.process(None)
        assert any("відновлено" in m for m in n.msgs), "мав надіслати START"
        assert c._resume_until is None
    asyncio.run(run())
    print("OK  test_resume_nudges_without_inverter_snapshot")


def test_no_false_fail_when_grid_unconfirmable():
    """Дедлайн минув, але ні знімка, ні станції (мережу підтвердити не можна) —
    FAIL слати НЕ можна (це могла бути нова відсутність світла). Коли станція
    повертається (мережу видно) і авто все одно не їде — тоді FAIL."""
    async def run():
        c, n, clk, st, nud, reach = _make()
        await _enter_resume(c, clk, st)
        reach["ok"] = False
        clk["t"] = c._resume_started_ts + timedelta(seconds=c.resume_deadline_s + 20)
        await c.process(None)
        assert not any("не відновилась" in m for m in n.msgs), "без видимої мережі FAIL не слати"
        assert c._resume_until is not None, "вікно тримається, доки мережу не видно"
        reach["ok"] = True
        await c.process(None)
        assert any("не відновилась" in m for m in n.msgs), "мережу видно + дедлайн -> FAIL"
    asyncio.run(run())
    print("OK  test_no_false_fail_when_grid_unconfirmable")


def test_soft_voltage_from_station_blocks_nudge():
    """Якщо напруга (за даними станції) ще софт (<min) — не штовхати."""
    async def run():
        c, n, clk, st, nud, reach = _make()
        await _enter_resume(c, clk, st)
        st["volt"] = 2050                   # 205 В < 215
        c._last_nudge_ts = None
        clk["t"] += timedelta(seconds=10)
        base = nud["n"]
        await c.process(None)
        assert nud["n"] - base == 0, "на софт-напрузі не штовхати"
    asyncio.run(run())
    print("OK  test_soft_voltage_from_station_blocks_nudge")


def test_volt_from_status_parsing():
    assert ChargerController._volt_from_status({"volt": 2208}) == 220.8   # децивольти
    assert ChargerController._volt_from_status({"volt": 230}) == 230.0    # вольти
    assert ChargerController._volt_from_status({"volt": 0}) is None       # мережі нема
    assert ChargerController._volt_from_status(None) is None
    assert ChargerController._volt_from_status({}) is None
    print("OK  test_volt_from_status_parsing")


if __name__ == "__main__":
    test_volt_from_status_parsing()
    test_resume_nudges_without_inverter_snapshot()
    test_no_false_fail_when_grid_unconfirmable()
    test_soft_voltage_from_station_blocks_nudge()
    print("\n4/4 тестів пройдено.")
