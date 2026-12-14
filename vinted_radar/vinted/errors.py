"""Ошибки клиента Vinted и что с ними делать."""


class VintedError(Exception):
    """Базовая ошибка."""


class AuthExpired(VintedError):
    """401: токен сессии истёк — новый токен и быстрый повтор."""


class Blocked(VintedError):
    """403/407: защита. Не повторять сразу: пауза и новая сессия."""


class RateLimited(VintedError):
    def __init__(self, msg: str, retry_after: float | None = None):
        super().__init__(msg)
        self.retry_after = retry_after


class ApiChanged(VintedError):
    """404 или неожиданная структура ответа: Vinted что-то поменял."""


class BadRequest(VintedError):
    """400: неверные параметры поиска."""


class NetworkError(VintedError):
    """Сеть, таймаут, 5xx — короткая пауза."""
