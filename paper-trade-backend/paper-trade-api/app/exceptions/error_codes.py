"""Standardized error type enum."""

from enum import Enum


class ErrorCode(str, Enum):
    APP_ERROR = "app_error"
    AUTHENTICATION_ERROR = "authentication_error"
    AUTHORIZATION_ERROR = "authorization_error"
    VALIDATION_ERROR = "validation_error"
    RATE_LIMIT_ERROR = "rate_limit_error"

    # Domain-specific (paper-trade)
    ENTRY_WINDOW_CLOSED = "entry_window_closed"
    PHANTOM_STRIKE = "phantom_strike"
    GATES_FAILED = "gates_failed"
    INSUFFICIENT_MARGIN = "insufficient_margin"
    MAX_CONCURRENT_POSITIONS = "max_concurrent_positions"
    HALT_TRIPPED = "halt_tripped"
    SAMCO_ERROR = "samco_error"
    PROFILE_NOT_SET = "profile_not_set"
