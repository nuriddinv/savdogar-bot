class DomainError(Exception):
    """Отказ по правилам магазина. code уходит клиенту, extra не должен содержать себестоимость."""

    def __init__(self, code: str, status: int = 422, **extra):
        super().__init__(code)
        self.code, self.status, self.extra = code, status, extra
