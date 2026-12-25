from __future__ import annotations

from typing import Any


class AppError(Exception):
    """Base structured domain error mapped cleanly to HTTP responses."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}
        self.headers = headers or {}


class AuthRequiredError(AppError):
    def __init__(self, message: str = "Authentication credentials are required.") -> None:
        super().__init__(
            code="AUTH_REQUIRED",
            message=message,
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )


class AuthInvalidError(AppError):
    def __init__(self, message: str = "Invalid authentication credentials.") -> None:
        super().__init__(
            code="AUTH_INVALID",
            message=message,
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )


class AuthExpiredError(AppError):
    def __init__(self, message: str = "Authentication token has expired.") -> None:
        super().__init__(
            code="AUTH_EXPIRED",
            message=message,
            status_code=401,
            headers={"WWW-Authenticate": "Bearer"},
        )


class EmailAlreadyExistsError(AppError):
    def __init__(self, message: str = "An account with this email already exists.") -> None:
        super().__init__(
            code="EMAIL_ALREADY_EXISTS",
            message=message,
            status_code=409,
        )


class ResetTokenInvalidError(AppError):
    def __init__(self, message: str = "Invalid password reset link.") -> None:
        super().__init__(
            code="RESET_TOKEN_INVALID",
            message=message,
            status_code=400,
        )


class ResetTokenExpiredError(AppError):
    def __init__(self, message: str = "This password reset link has expired. Please request a new one.") -> None:
        super().__init__(
            code="RESET_TOKEN_EXPIRED",
            message=message,
            status_code=410,
        )


class ResetTokenAlreadyUsedError(AppError):
    def __init__(self, message: str = "This password reset link has already been used.") -> None:
        super().__init__(
            code="RESET_TOKEN_ALREADY_USED",
            message=message,
            status_code=409,
        )


class ValidationDomainError(AppError):
    def __init__(
        self,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="VALIDATION_ERROR",
            message=message,
            status_code=422,
            details=details,
        )


class ResourceNotFoundError(AppError):
    def __init__(
        self,
        message: str = "Requested resource was not found.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="RESOURCE_NOT_FOUND",
            message=message,
            status_code=404,
            details=details,
        )


class DietViolationError(AppError):
    def __init__(
        self,
        message: str = "Dish violates the user's dietary restrictions.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="DIET_VIOLATION",
            message=message,
            status_code=403,
            details=details,
        )


class AllergenViolationError(AppError):
    def __init__(
        self,
        message: str = "Dish violates the user's allergen restrictions.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="ALLERGEN_VIOLATION",
            message=message,
            status_code=403,
            details=details,
        )


class RestaurantClosedError(AppError):
    def __init__(
        self,
        message: str = "Restaurant is currently closed and cannot accept orders.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="RESTAURANT_CLOSED",
            message=message,
            status_code=400,
            details=details,
        )


class HighValueReconfirmRequiredError(AppError):
    def __init__(
        self,
        message: str = "Explicit re-confirmation is required for orders exceeding the high-value threshold.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="HIGH_VALUE_RECONFIRM_REQUIRED",
            message=message,
            status_code=409,
            details=details,
        )


class InvalidAddressSourceError(AppError):
    def __init__(
        self,
        message: str = "Invalid delivery address or untrusted address provenance.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="INVALID_ADDRESS_SOURCE",
            message=message,
            status_code=400,
            details=details,
        )


class CartRestaurantConflictError(AppError):
    def __init__(
        self,
        message: str = "Cart already contains items from another restaurant. Set replace_cart=true to switch restaurants.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="CART_RESTAURANT_CONFLICT",
            message=message,
            status_code=409,
            details=details,
        )


class CartEmptyError(AppError):
    def __init__(
        self,
        message: str = "Your cart is empty. Add items before previewing an order.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="CART_EMPTY",
            message=message,
            status_code=400,
            details=details,
        )


class ConfirmationInvalidError(AppError):
    def __init__(
        self,
        message: str = "Invalid order confirmation ID.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="CONFIRMATION_INVALID",
            message=message,
            status_code=400,
            details=details,
        )


class ConfirmationExpiredError(AppError):
    def __init__(
        self,
        message: str = "Order confirmation has expired. Please preview your order again.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="CONFIRMATION_EXPIRED",
            message=message,
            status_code=410,
            details=details,
        )


class ConfirmationAlreadyUsedError(AppError):
    def __init__(
        self,
        message: str = "Order confirmation has already been used.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="CONFIRMATION_ALREADY_USED",
            message=message,
            status_code=409,
            details=details,
        )


class ConfirmationStaleError(AppError):
    def __init__(
        self,
        message: str = "Order confirmation is no longer valid because your cart, profile, or pricing changed.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="CONFIRMATION_STALE",
            message=message,
            status_code=409,
            details=details,
        )


class DeliveryLocationUnavailableError(AppError):
    def __init__(
        self,
        message: str = "Valid delivery coordinates are required to calculate delivery ETA.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="DELIVERY_LOCATION_UNAVAILABLE",
            message=message,
            status_code=422,
            details=details,
        )


class OrderNotCancellableError(AppError):
    def __init__(
        self,
        message: str = "Order can no longer be cancelled at its current status.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="ORDER_NOT_CANCELLABLE",
            message=message,
            status_code=409,
            details=details,
        )


class PaymentAlreadyProcessedError(AppError):
    def __init__(
        self,
        message: str = "This demo payment has already been finalized.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="PAYMENT_ALREADY_PROCESSED",
            message=message,
            status_code=409,
            details=details,
        )


class PaymentOrderFailedError(AppError):
    def __init__(
        self,
        message: str = "Demo payment succeeded, but order placement could not be completed. No order was confirmed and no real money was charged.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="PAYMENT_SUCCEEDED_ORDER_FAILED",
            message=message,
            status_code=409,
            details=details,
        )


class LlmNotConfiguredError(AppError):
    def __init__(
        self,
        message: str = "Gemini API credentials are not configured on the server.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="LLM_NOT_CONFIGURED",
            message=message,
            status_code=503,
            details=details,
        )


class UpstreamLlmError(AppError):
    def __init__(
        self,
        message: str = "The AI service is temporarily unavailable. Please try again.",
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            code="UPSTREAM_LLM_ERROR",
            message=message,
            status_code=502,
            details=details,
        )


def build_error_payload(
    *,
    code: str,
    message: str,
    request_id: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": request_id,
        }
    }
