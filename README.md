# Моніторинг інвертора Deye

Локальний сервіс-дашборд для моніторингу гібридного інвертора Deye:
стан мережі («світло є/немає»), потоки енергії, заряд батареї, графік
відключень (Київська область, черга 2.2) та Telegram-сповіщення.

- **Стек:** Python 3.12, FastAPI, SQLite, uvicorn.
- **Порт:** `8080` → http://localhost:8080
- **Темна тема, українська мова, оновлення кожні 60 секунд.**

---

## Швидкий старт

Сервіс уже встановлено в `C:\inverter-dashboard` і запущено в режимі **demo**
як завдання Планувальника (автозапуск при вході в систему).

Відкрийте: **http://localhost:8080**

Ручний запуск (для відлагодження):

```powershell
C:\inverter-dashboard\.venv\Scripts\python.exe C:\inverter-dashboard\run.py
```

---

## Налаштування (`.env`)

Усі параметри й секрети — у файлі `.env` (він у `.gitignore` і не потрапляє в git).
Зразок із коментарями — `.env.example`.

### Перемкнути джерело на реальний інвертор (deye_account)

1. Відкрийте `C:\inverter-dashboard\.env`.
2. Змініть джерело та впишіть логін/пароль від застосунку Deye:

   ```ini
   DATA_SOURCE=deye_account
   DEYE_EMAIL=ваш_email@приклад.com
   DEYE_PASSWORD=ваш_пароль
   BATTERY_CAPACITY_KWH=5.0        # повна ємність вашої батареї
   ```

3. Перезапустіть сервіс:

   ```powershell
   Stop-ScheduledTask -TaskName InverterDashboard; Start-ScheduledTask -TaskName InverterDashboard
   ```

> **Про deye_account.** Це неофіційний вхід у хмару Deye/Solarman за логіном і
> паролем. Пароль зберігається лише у `.env` і надсилається як SHA-256.
> Назви ендпоінтів/полів можуть відрізнятися залежно від регіону та станції;
> якщо дані не з'являються — перегляньте `logs\service-*.log` і за потреби
> уточніть `DEYE_ACCOUNT_BASE_URL` або заповніть `DEYE_ACCOUNT_APP_ID/SECRET`.
> Перевірений «з коробки» режим — `demo`.

### Джерело `deye_openapi` (на майбутнє)

Офіційний Deye Cloud OpenAPI за `appId`/`appSecret` — заповніть відповідні
поля `DEYE_OPENAPI_*` і встановіть `DATA_SOURCE=deye_openapi`.

---

## Telegram-сповіщення (необов'язково)

1. **Створіть бота:** у Telegram відкрийте **@BotFather** → `/newbot`, вкажіть
   ім'я та username (має закінчуватися на `bot`). BotFather надішле **токен**.
2. **Дізнайтеся chat_id:** напишіть вашому боту будь-що (натисніть *Start*),
   тоді відкрийте в браузері
   `https://api.telegram.org/bot<ТОКЕН>/getUpdates` і знайдіть `"chat":{"id":...}`.
   (Або напишіть боту **@userinfobot**.)
3. Впишіть у `.env` і увімкніть:

   ```ini
   TELEGRAM_ENABLED=true
   TELEGRAM_BOT_TOKEN=123456789:AAE...
   TELEGRAM_CHAT_ID=123456789
   ```

4. Перезапустіть сервіс (див. вище) і натисніть на дашборді
   **«Надіслати тестове повідомлення»**.

### Події сповіщень
- 🔌 «Світло зникло» / 💡 «Світло з'явилося» (з тривалістю попереднього стану);
  зміна підтверджується двома послідовними опитуваннями (захист від хибних).
- 🪫 заряд батареї нижче порогів (типово 30% і 15%) та 🔋 відновлення вище 90%.
- ⏰ нагадування за 30 хв до планового відключення за графіком.
- ⚠️ втрата зв'язку з джерелом даних понад 10 хв і ✅ відновлення.

Стан (останній стан світла, які пороги спрацювали) зберігається в SQLite —
після перезапуску дублів немає.

### Команди бота (лише з вашого chat_id)
- `/status` — поточний стан, напруга, заряд, на скільки вистачить батареї.
- `/schedule` — відключення на сьогодні й завтра.
- `/mute 2h` — тимчасово вимкнути сповіщення (напр. `30m`, `2h`).

Команди від інших chat_id ігноруються. Повідомлення надсилаються лише у ваш chat_id.

---

## Графік відключень

- Область/черга: **Київська область, черга 2.2** (ДТЕК КРЕМ).
- Джерело: статичний JSON, який формує GitHub Actions-скрейпер (обходить
  бот-захист сайту ДТЕК і публікує розібраний графік через CDN GitHub), тому
  доступний із домашнього IP без ключа. URL — у `.env` (`SCHEDULE_URL`), тож
  джерело легко замінити на інше сумісне.
- Змінити чергу: `SCHEDULE_QUEUE=2.2` у `.env`.

---

## Керування сервісом

```powershell
# статус / старт / стоп
Get-ScheduledTask -TaskName InverterDashboard
Start-ScheduledTask -TaskName InverterDashboard
Stop-ScheduledTask  -TaskName InverterDashboard

# повна переустановка (завдання + брандмауер + сон), з UAC
C:\inverter-dashboard\install_service.ps1

# видалення сервісу (з UAC)
C:\inverter-dashboard\uninstall_service.ps1
```

**Логи:** `C:\inverter-dashboard\logs\service-РРРР-ММ-ДД.log`.

Що робить `install_service.ps1` (потрібні права адміністратора):
1. Завдання Планувальника `InverterDashboard` — автозапуск при вході,
   перезапуск при збої (кожну хвилину), без обмеження часу виконання.
2. Правило брандмауера для **TCP 8080** лише для **приватної** мережі.
3. Вимкнення сплячого режиму на живленні від мережі (`powercfg`).

---

## Тести

Логіка сповіщень покрита тестами на імітованих подіях (без реального Telegram):

```powershell
C:\inverter-dashboard\.venv\Scripts\python.exe C:\inverter-dashboard\tests\test_notify_logic.py
```

---

## Структура

```
app\
  main.py            FastAPI: дашборд, API, життєвий цикл
  config.py          конфігурація з .env
  polling.py         фоновий поллер (60 с)
  notify_engine.py   рушій подій і сповіщень (підтвердження, де-дуп, стан у SQLite)
  formatters.py      тексти /status, /schedule
  db.py              SQLite: історія + стан
  models.py          InverterSnapshot, ScheduleResult
  sources\           джерела даних: demo, deye_account, deye_openapi (+ factory)
  schedule\          графік відключень: dtek_krem_bridge (+ factory)
  telegram\          бот: надсилання з повторами, команди, заглушка
  static\            дашборд (HTML/CSS/JS, без зовнішніх залежностей)
tests\               тести логіки сповіщень
run.py, run.ps1      запуск сервера
install_service.ps1  встановлення сервісу
```
