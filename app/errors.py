"""RawFrame engine - the one error the render chain raises."""


class EnhanceError(Exception):
    def __init__(self, code, message, status=500):
        super().__init__(message)
        self.code = code
        self.status = status
