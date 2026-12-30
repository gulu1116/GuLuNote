class Problem(Exception):
    def __init__(self, code, message, status=409, retryable=False, details=None):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status
        self.retryable, self.details = retryable, details or {}

    def body(self):
        return {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
            "details": self.details,
        }


def require(condition, code, message, status=409):
    if not condition:
        raise Problem(code, message, status)


def require_revision(current: int, expected: str | int, message: str):
    require(current == int(expected), "REVISION_CONFLICT", message)
