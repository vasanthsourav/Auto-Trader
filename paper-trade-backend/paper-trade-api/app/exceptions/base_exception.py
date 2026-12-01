"""Application error hierarchy."""

from __future__ import annotations

from app.exceptions.error_codes import ErrorCode


class AppError(Exception):
    """Base application error."""

    def __init__(self, message: str, status_code: int = 500,
                 error_type: str = ErrorCode.APP_ERROR):
        self.message = message
        self.status_code = status_code
        self.error_type = error_type
        super().__init__(message)

    def to_dict(self) -> dict:
        return {
            "error": {
                "message": self.message,
                "type": self.error_type,
                "code": self.status_code,
            }
        }


class AuthenticationError(AppError):
    def __init__(self, message: str = "login required"):
        super().__init__(message, status_code=401,
                         error_type=ErrorCode.AUTHENTICATION_ERROR)


class AuthorizationError(AppError):
    def __init__(self, message: str = "profile not set"):
        super().__init__(message, status_code=403,
                         error_type=ErrorCode.AUTHORIZATION_ERROR)


class ValidationError(AppError):
    def __init__(self, message: str = "Invalid request"):
        super().__init__(message, status_code=400,
                         error_type=ErrorCode.VALIDATION_ERROR)


class SamcoError(AppError):
    def __init__(self, message: str, raw: dict | None = None):
        super().__init__(message, status_code=400,
                         error_type=ErrorCode.SAMCO_ERROR)
        self.raw = raw
