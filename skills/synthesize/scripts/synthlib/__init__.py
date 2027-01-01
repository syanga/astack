class Refusal(Exception):
    """A command that ends without a result. Codes are 2 usage, 3 missing, 4 invalid, 5 conflict, 6 storage."""

    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details
