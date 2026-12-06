"""Конфігурація застосунку. Усі значення читаються з .env (секрети — лише там)."""
from __future__ import annotations

from functools import lru_cache
from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Загальне ---
    data_source: str = Field(
        "demo", description="demo | deye_account | deye_openapi | deye_local")
    host: str = "0.0.0.0"
    port: int = 8080
    poll_interval_seconds: int = 60
    timezone: str = "Europe/Kyiv"
    log_level: str = "INFO"

    # Номінальна ємність батареї (кВт·год). Використовується, якщо джерело не
    # повертає ємність у кВт·год напряму.
    battery_capacity_kwh: float = 5.0
    # Мінімальний заряд, нижче якого інвертор вимикається (резерв, %).
    battery_min_soc: int = 10
    # Номінальна потужність інвертора (Вт) — для показника навантаження у %.
    inverter_rated_power_w: float = 6000.0
    # Адреса об'єкта (показується у шапці дашборда).
    site_address: str = "с. Гатне, вул. Симоненка 18В"

    # --- Автентифікація (для зовнішнього доступу) ---
    auth_enabled: bool = False
    auth_username: str = "admin"
    auth_password: str = ""

    # --- HTTPS ---
    ssl_enabled: bool = False
    ssl_certfile: str = "certs/server.crt"
    ssl_keyfile: str = "certs/server.key"

    # --- Джерело: deye_account (неофіційний вхід у Deye/Solarman Cloud) ---
    deye_account_base_url: str = "https://api.solarmanpv.com"
    deye_account_app_id: str = ""          # app-level appId (за потреби регіону)
    deye_account_app_secret: str = ""      # app-level secret (за потреби регіону)
    deye_email: str = ""
    deye_password: str = ""
    deye_station_id: str = ""              # якщо порожнє — береться перша станція

    # --- Джерело: deye_openapi (офіційний OpenAPI, на майбутнє) ---
    deye_openapi_base_url: str = "https://eu1-developer.deyecloud.com"
    deye_openapi_app_id: str = ""
    deye_openapi_app_secret: str = ""
    deye_openapi_email: str = ""
    deye_openapi_password: str = ""
    deye_openapi_station_id: str = ""

    # --- Джерело: deye_local (пряме читання логера по LAN, Modbus-TCP) ---
    deye_local_host: str = ""               # локальна IP Wi-Fi-логера (напр. 192.168.1.234)
    deye_local_serial: str = ""             # серійний номер логера (число)
    deye_local_port: int = 8899
    deye_local_mb_slave_id: int = 1
    deye_local_timeout_seconds: int = 8

    # --- Графік відключень ---
    schedule_provider: str = "dtek_krem_bridge"
    schedule_url: str = (
        "https://raw.githubusercontent.com/PLNB1038/dtek-krem-bridge/"
        "data/out/schedule.json"
    )
    schedule_region: str = "kyivska-oblast"
    schedule_queue: str = "2.2"
    schedule_refresh_seconds: int = 900
    schedule_max_age_hours: int = 6

    # --- Другий графік (інша адреса) + окремий канал сповіщень ---
    # Незалежний від основного: своє джерело, своя черга та окремий бот/чат.
    # Надсилає ЛИШЕ нагадування «за N хв до відключення» згідно графіка.
    schedule2_enabled: bool = False
    schedule2_provider: str = "yasno_kyiv_bridge"
    schedule2_url: str = (
        "https://raw.githubusercontent.com/Baskerville42/outage-data-ua/"
        "main/data/kyiv.json"
    )
    schedule2_region: str = "kyiv"
    schedule2_queue: str = "GPV54.1"           # ГПВ-група YASNO (Київ-місто)
    schedule2_label: str = ""                   # підпис адреси у тексті (необов'язково)
    schedule2_reminder_minutes: int = 15
    schedule2_refresh_seconds: int = 900
    schedule2_max_age_hours: int = 24
    # Окремий бот + отримувач (не пов'язані з основним каналом).
    schedule2_telegram_bot_token: str = ""
    schedule2_telegram_chat_id: str = ""

    # --- Telegram ---
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    # Пороги заряду батареї (%), через кому, від більшого до меншого.
    battery_warn_thresholds: str = "30,15"
    battery_recovery_threshold: int = 90
    outage_reminder_minutes: int = 30
    connection_loss_minutes: int = 10
    # Скільки послідовних опитувань мають підтвердити зміну стану світла.
    light_confirm_polls: int = 2
    # Пороги для сповіщень про перегрів / напругу мережі.
    inverter_temp_warn_c: int = 60
    battery_temp_warn_c: int = 50
    grid_voltage_min: int = 207
    grid_voltage_max: int = 253
    # Мін. інтервал між повторними сповіщеннями про напругу мережі (хв):
    # під час брауноту напруга скаче через поріг — щоб не спамити, після
    # сповіщення наступне того ж типу шлемо не раніше ніж через стільки хв.
    grid_voltage_alert_cooldown_minutes: int = 30

    # --- Алерт про просідання спроможності батареї (відпадання модуля) ---
    # Ловить СПРАВЖНЄ відпадання модуля (а не «offline» у Solarman, що лише
    # про зв'язок). Дві ознаки, незалежні від навантаження:
    #   1) SOC різко обвалюється за одне опитування (фізично неможливо від
    #      реального струму — отже BMS перерахував залишок на меншу к-сть банок);
    #   2) дозволений BMS струм розряду падає нижче частки від базового (менше
    #      паралельних банок → менший ліміт). Базовий = максимум, бачений досі.
    battery_capability_alert_enabled: bool = True
    # Обвал SOC (пунктів %) за одне опитування, що вважаємо аномальним.
    battery_soc_jump_drop_pts: float = 8.0
    # Ліміт розряду впав нижче цієї частки базового → тривога.
    battery_dischg_limit_drop_ratio: float = 0.5
    # Нижче цього базовий ліміт розряду (А) не вважаємо значущим (щоб не
    # спрацьовувати на малих/невизначених значеннях на старті).
    battery_dischg_limit_min_baseline: float = 50.0
    # Не перевіряти ліміт розряду при низькому SOC: там BMS ріже струм штатно
    # (батарея майже порожня), а не через відпадання модуля.
    battery_dischg_limit_min_soc: float = 20.0

    # --- Генератор (GEN-порт) ---
    # Потужність генератора у deye_local виводимо з балансу потужностей (окремий
    # регістр не мапимо). Нижче цього порогу (Вт) вважаємо, що генератор вимкнено
    # — щоб залишок балансу через шум не давав хибне значення.
    gen_power_min_w: float = 50.0

    # --- Керування зарядкою EV (OnCharger по локальній мережі) ---
    # Коли міська мережа зникає (дім на акумуляторах) — блокуємо зарядку
    # авто, щоб вона не розряджала батареї; коли світло повертається —
    # розблоковуємо. Логіка «за станом»: якщо авто підключили вже під час
    # відключення, зарядка все одно заблокується.
    charger_control_enabled: bool = False
    charger_host: str = ""                      # IP зарядки OnCharger у LAN (напр. 192.168.1.5)
    charger_confirm_polls: int = 2              # підтверджень відсутності мережі перед блокуванням
    charger_resume_delay_seconds: int = 45      # затримка перед розблокуванням після повернення світла
    charger_timeout_seconds: float = 5.0
    # Як часто фіксувати лічильник «передано всього» у добовий підсумок (с).
    # Для місячної статистики досить рідкого запису; беремо MAX за добу.
    charger_record_interval_seconds: int = 300
    # Скільки секунд після розблокування (повернення світла) стежити, чи
    # почалась зарядка — щоб надіслати «зарядку розпочато», якщо авто
    # підключили ще під час відключення (сесії тоді не було).
    charger_start_watch_seconds: int = 180

    # --- Розумне відновлення зарядки після повернення світла ---
    # Після довгого відключення інвертор агресивно дозаряджає домашню батарею,
    # і на слабкій лінії напруга просідає (бачили 205 В). Якщо розблокувати
    # зарядку в цей момент, авто не стартує («обладнання не дає живлення»).
    # Тому: 1) розблоковуємо не лише по таймеру, а коли напруга піднялась і
    # ТРИМАЄТЬСЯ (>= min_voltage протягом stable_seconds), але не довше
    # max_wait_seconds; 2) після розблокування перевіряємо, що зарядка реально
    # пішла, і якщо ні — делікатно «штовхаємо» (lock=1->lock=0) раз на
    # nudge_interval, лише коли напруга в нормі; 3) якщо за deadline так і не
    # поїхало — шлемо алерт. Вимкнути розумне відновлення: лишиться старий
    # таймер (charger_resume_delay_seconds) без перевірки.
    charger_smart_resume_enabled: bool = True
    charger_resume_min_voltage: float = 190.0       # «тверда» напруга для розблок./нуджа (над захистом станції 180 В)
    charger_resume_voltage_stable_seconds: int = 60  # скільки напруга має триматись >= min
    charger_resume_max_wait_seconds: int = 900       # стеля очікування твердої напруги
    charger_resume_confirm_seconds: int = 120        # пауза після розблок. перед 1-м нуджем
    charger_resume_nudge_interval_seconds: int = 180  # період повторних нуджів
    charger_resume_deadline_seconds: int = 1200      # доки пробуємо, потім алерт

    # --- Діагностичне логування «температура батареї ↔ ліміт струму заряду» ---
    # Пише періодично (кожні N секунд) температуру, ліміт заряду, SOC тощо,
    # щоб побудувати емпіричну криву дерейтингу по холоду для цієї батареї.
    charge_temp_log_enabled: bool = True
    charge_temp_log_interval_seconds: int = 180

    # --- Вартовий джерела (авто-перезапуск при завислому сокеті) ---
    # Будь-який блимок мережі (зміна IP, Apply у роутері, Wi-Fi) може лишити
    # Modbus-сокет до логера «завислим»: читання таймаутяться, хоча логер
    # доступний. Вартовий перезапускає процес (run.ps1 підніме чистий), якщо
    # джерело offline довше N секунд І при цьому логер відповідає по TCP
    # (тобто мережа є, винен саме сокет). Якщо логер недоступний (вимкнули) —
    # перезапуску НЕ буде, лише звичайні спроби. Працює тільки для deye_local.
    source_watchdog_enabled: bool = True
    source_watchdog_after_seconds: int = 120

    @property
    def battery_thresholds(self) -> List[int]:
        out: List[int] = []
        for part in str(self.battery_warn_thresholds).split(","):
            part = part.strip()
            if part:
                try:
                    out.append(int(float(part)))
                except ValueError:
                    continue
        return sorted(set(out), reverse=True)

    @property
    def telegram_chat_ids(self) -> List[str]:
        """Список дозволених chat_id (TELEGRAM_CHAT_ID — один або кілька через кому)."""
        return [p.strip() for p in str(self.telegram_chat_id).split(",") if p.strip()]

    @property
    def schedule2_telegram_chat_ids(self) -> List[str]:
        """Отримувачі другого каналу (SCHEDULE2_TELEGRAM_CHAT_ID — через кому)."""
        return [p.strip() for p in str(self.schedule2_telegram_chat_id).split(",") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
