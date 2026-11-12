"""Точка входу для запуску сервера (host/port беруться з .env)."""
import os

import uvicorn

from app.config import get_settings

ROOT = os.path.dirname(os.path.abspath(__file__))


def _abs(p: str) -> str:
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def main() -> None:
    s = get_settings()
    kwargs = {}
    if s.ssl_enabled:
        cert, key = _abs(s.ssl_certfile), _abs(s.ssl_keyfile)
        if os.path.exists(cert) and os.path.exists(key):
            kwargs["ssl_certfile"] = cert
            kwargs["ssl_keyfile"] = key
        else:
            print(f"УВАГА: SSL увімкнено, але немає сертифіката ({cert}). Запуск по HTTP.")
    # log_config=None -> uvicorn використовує кореневе логування (файл + консоль),
    # налаштоване в app.main, тож усі логи потрапляють у logs\service-*.log.
    uvicorn.run("app.main:app", host=s.host, port=s.port,
                log_level=s.log_level.lower(), access_log=False, log_config=None, **kwargs)


if __name__ == "__main__":
    main()
