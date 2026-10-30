class AppError(Exception):
    def __init__(self, message, status=400, code="VALIDATION_FAILED"):
        super().__init__(message)
        self.status = status
        self.code = code


def need(test, message, status=400, code="VALIDATION_FAILED"):
    if not test:
        raise AppError(message, status, code)
