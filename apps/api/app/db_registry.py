"""Central ORM model registration for Alembic and metadata inspection."""

from app.modules.access.models import (
    Permission,
    Role,
    RolePermission,
    TenantMembership,
    UserRole,
)
from app.modules.audit.models import AuditEvent, Customer
from app.modules.branches.models import (
    Branch,
    Register,
    Terminal,
    TerminalCredential,
    TerminalPairingCode,
)
from app.modules.cash_management.models import CashMovement, CashShift
from app.modules.catalogue.models import (
    CatalogueImportBatch,
    Category,
    PriceList,
    Product,
    ProductBarcode,
    ProductPrice,
    ProductVariant,
    TaxConfiguration,
)
from app.modules.fiscalisation.models import FiscalSubmission, FiscalSubmissionAttempt
from app.modules.identity.models import RefreshToken, User
from app.modules.inventory.models import (
    InventoryReconciliationAlert,
    StockAdjustment,
    StockBalance,
    StockMovement,
)
from app.modules.onboarding.models import (
    EmailDeliveryAttempt,
    EmailOutbox,
    EmailVerificationToken,
    OwnerActivationToken,
)
from app.modules.payments.models import (
    Payment,
    PaymentAllocation,
    PaymentEvent,
    PaymentReconciliation,
    WebhookDelivery,
)
from app.modules.platform.models import PlatformOperator, PlatformOperatorSession
from app.modules.sales.models import (
    Refund,
    Return,
    ReturnItem,
    Sale,
    SaleDiscount,
    SaleItem,
    SaleTax,
    Void,
)
from app.modules.subscriptions.models import (
    EntitlementSnapshot,
    Plan,
    Subscription,
    SubscriptionEvent,
    SubscriptionMomoPayment,
)
from app.modules.synchronisation.models import (
    IdempotencyRecord,
    SyncConflict,
    SyncCursor,
    SyncDevice,
    SyncOperation,
    SyncQuarantine,
    SyncSession,
)
from app.modules.tenancy.models import Tenant, TenantSettings

__all__ = [
    "AuditEvent",
    "Branch",
    "CashMovement",
    "CashShift",
    "CatalogueImportBatch",
    "Category",
    "Customer",
    "EmailDeliveryAttempt",
    "EmailOutbox",
    "EmailVerificationToken",
    "EntitlementSnapshot",
    "FiscalSubmission",
    "FiscalSubmissionAttempt",
    "IdempotencyRecord",
    "InventoryReconciliationAlert",
    "OwnerActivationToken",
    "Payment",
    "PaymentAllocation",
    "PaymentEvent",
    "PaymentReconciliation",
    "Permission",
    "Plan",
    "PlatformOperator",
    "PlatformOperatorSession",
    "PriceList",
    "Product",
    "ProductBarcode",
    "ProductPrice",
    "ProductVariant",
    "RefreshToken",
    "Refund",
    "Register",
    "Return",
    "ReturnItem",
    "Role",
    "RolePermission",
    "Sale",
    "SaleDiscount",
    "SaleItem",
    "SaleTax",
    "StockAdjustment",
    "StockBalance",
    "StockMovement",
    "Subscription",
    "SubscriptionEvent",
    "SubscriptionMomoPayment",
    "SyncConflict",
    "SyncCursor",
    "SyncDevice",
    "SyncOperation",
    "SyncQuarantine",
    "SyncSession",
    "TaxConfiguration",
    "Tenant",
    "TenantMembership",
    "TenantSettings",
    "Terminal",
    "TerminalCredential",
    "TerminalPairingCode",
    "User",
    "UserRole",
    "Void",
    "WebhookDelivery",
]
