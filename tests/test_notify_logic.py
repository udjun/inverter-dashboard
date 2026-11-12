r"""Тест логіки сповіщень на імітованих подіях (без реального Telegram).

Запуск:  .venv\Scripts\python.exe tests\test_notify_logic.py
Також сумісно з pytest (функції test_*).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import Settings
from app.models import InverterSnapshot, ScheduleDay, ScheduleResult, ScheduleSlot
from app.notify_engine import DictStore, NotifyEngine
from app.telegram.bot import StubNotifier

TZ = ZoneInfo("Europe/Kyiv")
BASE = datetime(2026, 11, 12, 10, 0, 0, tzinfo=TZ)


def make_settings() -> Settings:
    return Settings(
        _env_file=None,
        timezone="Europe/Kyiv",
        light_confirm_polls=2,
        battery_warn_thresholds="30,15",
        battery_recovery_threshold=90,
        connection_loss_minutes=10,
        outage_reminder_minutes=30,
        battery_capacity_kwh=5.0,
    )


def snap(ts, grid_present=True, soc=80.0, voltage=230.0, load=600.0, online=True):
    return InverterSnapshot(
        ts=ts, online=online, grid_present=grid_present,
        grid_voltage=voltage if grid_present else 0.0,
        pv_power=0.0, grid_power=0.0, battery_power=0.0, load_power=load,
        battery_soc=soc, battery_capacity_kwh=5.0,
    )


def new_engine():
    notifier = StubNotifier()
    engine = NotifyEngine(make_settings(), notifier, store=DictStore())
    return engine, notifier


def _joined(notifier):
    return "\n---\n".join(notifier.messages)


# ---------------------------------------------------------------- тести

def test_light_change_requires_two_polls():
    engine, tg = new_engine()
    t = BASE
    engine.process(snap(t, grid_present=True), None, t)                 # init on
    engine.process(snap(t + timedelta(minutes=1), grid_present=False), None, t + timedelta(minutes=1))
    assert not tg.messages, "Не має сповіщати після 1 опитування"
    engine.process(snap(t + timedelta(minutes=2), grid_present=False), None, t + timedelta(minutes=2))
    assert any("Світло зникло" in m for m in tg.messages), "Має сповістити після 2 підтверджень"
    n = len(tg.messages)
    engine.process(snap(t + timedelta(minutes=3), grid_present=False), None, t + timedelta(minutes=3))
    assert len(tg.messages) == n, "Не має дублювати те саме сповіщення"
    # світло з'явилося
    engine.process(snap(t + timedelta(minutes=4), grid_present=True), None, t + timedelta(minutes=4))
    engine.process(snap(t + timedelta(minutes=5), grid_present=True), None, t + timedelta(minutes=5))
    assert any("з'явилося" in m for m in tg.messages), "Має сповістити про появу світла"
    print("OK  test_light_change_requires_two_polls")


def test_light_flicker_is_rejected():
    engine, tg = new_engine()
    t = BASE
    engine.process(snap(t, grid_present=True), None, t)
    # один збій, потім одразу назад — не підтверджено
    engine.process(snap(t + timedelta(minutes=1), grid_present=False), None, t + timedelta(minutes=1))
    engine.process(snap(t + timedelta(minutes=2), grid_present=True), None, t + timedelta(minutes=2))
    assert not tg.messages, "Короткий збій не має давати сповіщення"
    print("OK  test_light_flicker_is_rejected")


def test_battery_thresholds_and_recovery():
    engine, tg = new_engine()
    t = BASE
    engine.process(snap(t, soc=35), None, t)
    assert not tg.messages
    engine.process(snap(t, soc=28), None, t)
    assert any("нижче 30%" in m for m in tg.messages)
    engine.process(snap(t, soc=22), None, t)
    assert not any("нижче 15%" in m for m in tg.messages), "22% не має чіпати поріг 15%"
    engine.process(snap(t, soc=12), None, t)
    assert any("нижче 15%" in m for m in tg.messages)
    before = len(tg.messages)
    engine.process(snap(t, soc=11), None, t)
    assert len(tg.messages) == before, "Повтор нижче порогу — без дублю"
    engine.process(snap(t, soc=95), None, t)
    assert any("вище 90%" in m for m in tg.messages)
    # після відновлення пороги мають спрацьовувати знову
    engine.process(snap(t, soc=25), None, t)
    assert sum("нижче 30%" in m for m in tg.messages) == 2
    print("OK  test_battery_thresholds_and_recovery")


def test_no_duplicate_after_restart():
    # Імітуємо перезапуск: той самий store, новий engine.
    store = DictStore()
    s = make_settings()
    tg1 = StubNotifier()
    e1 = NotifyEngine(s, tg1, store=store)
    t = BASE
    e1.process(snap(t, grid_present=True), None, t)
    e1.process(snap(t + timedelta(minutes=1), grid_present=False), None, t + timedelta(minutes=1))
    e1.process(snap(t + timedelta(minutes=2), grid_present=False), None, t + timedelta(minutes=2))
    assert any("Світло зникло" in m for m in tg1.messages)
    # "перезапуск"
    tg2 = StubNotifier()
    e2 = NotifyEngine(s, tg2, store=store)
    e2.process(snap(t + timedelta(minutes=3), grid_present=False), None, t + timedelta(minutes=3))
    assert not tg2.messages, "Після перезапуску не має повторювати 'Світло зникло'"
    print("OK  test_no_duplicate_after_restart")


def test_connection_loss_and_restore():
    engine, tg = new_engine()
    t = BASE
    engine.process(snap(t, grid_present=True), None, t)          # online, last_online=t
    # серія невдалих опитувань
    engine.process(None, None, t + timedelta(minutes=5))
    assert not any("Втрачено зв'язок" in m for m in tg.messages), "5 хв — ще не втрата"
    engine.process(None, None, t + timedelta(minutes=11))
    assert any("Втрачено зв'язок" in m for m in tg.messages), "11 хв — втрата"
    before = len(tg.messages)
    engine.process(None, None, t + timedelta(minutes=15))
    assert len(tg.messages) == before, "Без дублю втрати зв'язку"
    engine.process(snap(t + timedelta(minutes=16), grid_present=True), None, t + timedelta(minutes=16))
    assert any("відновлено" in m for m in tg.messages), "Має сповістити про відновлення"
    print("OK  test_connection_loss_and_restore")


def test_schedule_reminder():
    engine, tg = new_engine()
    today = BASE.date().isoformat()
    slots = []
    for h in range(24):
        status = "no" if h == 14 else "yes"
        slots.append(ScheduleSlot(hour=h, status=status,
                                  start=f"{h:02d}:00", end=f"{(h+1)%24:02d}:00"))
    day = ScheduleDay(date=today, label="Сьогодні", slots=slots)
    sched = ScheduleResult(queue="2.2", region="kyivska-oblast", source="test",
                           updated_at=BASE.isoformat(), dtek_updated=None, stale=False, days=[day])
    now = BASE.replace(hour=13, minute=35)        # за 25 хв до 14:00
    engine.process(snap(now), sched, now)
    assert any("планове відключення" in m for m in tg.messages), "Має нагадати за 25 хв"
    before = len(tg.messages)
    engine.process(snap(now.replace(minute=36)), sched, now.replace(minute=36))
    assert len(tg.messages) == before, "Нагадування лише раз"
    print("OK  test_schedule_reminder")


def test_mute_suppresses():
    engine, tg = new_engine()
    t = BASE
    engine.process(snap(t, grid_present=True), None, t)
    engine.set_mute(120, now=t)
    engine.process(snap(t + timedelta(minutes=1), grid_present=False), None, t + timedelta(minutes=1))
    engine.process(snap(t + timedelta(minutes=2), grid_present=False), None, t + timedelta(minutes=2))
    assert not any("Світло зникло" in m for m in tg.messages), "Під mute не надсилаємо"
    print("OK  test_mute_suppresses")


def main() -> int:
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for fn in tests:
        try:
            fn()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {fn.__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"ERROR {fn.__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} тестів пройдено.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
