"""Точка входу для запуску сервера (host/port беруться з .env)."""
import uvicorn

from app.config import get_settings


def main() -> None:
    s = get_settings()
    # log_config=None -> uvicorn використовує кореневе логування (файл + консоль),
    # налаштоване в app.main, тож усі логи потрапляють у logs\service-*.log.
    uvicorn.run("app.main:app", host=s.host, port=s.port,
                log_level=s.log_level.lower(), access_log=False, log_config=None)


if __name__ == "__main__":
    main()
