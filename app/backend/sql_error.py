"""The warehouse's statement error, apart from the SDK so pure modules can use it."""


class SqlError(Exception):
    """A statement failed. `message` is the warehouse's error text."""

    def __init__(self, message: str, error_code: str | None = None):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
