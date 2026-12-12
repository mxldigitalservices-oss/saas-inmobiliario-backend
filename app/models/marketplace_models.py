from datetime import datetime
from typing import List, Optional

from beanie import PydanticObjectId
from pydantic import BaseModel, Field
from pymongo import ASCENDING, DESCENDING, IndexModel

from app.models.base import Money, TenantDocument
from app.models.enums import (
    JurisdictionCountry,
    KycStatus,
    NegotiationStatus,
    OrderEscrowStatus,
    PurchaseMode,
)


class LotTier(BaseModel):
    """Escala de precio y límites para compra por lote/volumen."""
    min_qty: int = Field(..., ge=1)
    max_qty: Optional[int] = Field(default=None, ge=1)
    unit_price: Money


class MediaAsset(BaseModel):
    """Foto o video corto del producto (con duración controlada)."""
    url: str
    media_type: str = "image"  # "image" | "short_video"
    duration_seconds: Optional[int] = Field(default=None, ge=1, le=120)
    enhanced_by_system: bool = False


class ProductListing(TenantDocument):
    """Producto con soporte simultáneo para lote (mínimo/máximo) y unidad."""
    title: str
    slug: str
    description: Optional[str] = None
    category: Optional[str] = None
    origin_country: JurisdictionCountry = JurisdictionCountry.PANAMA

    # Venta por unidad / cantidad mínima definida por el vendedor
    allows_unit_sale: bool = True
    unit_min_qty: int = Field(default=1, ge=1)
    unit_max_qty: Optional[int] = Field(default=None, ge=1)
    unit_price: Optional[Money] = None

    # Venta por lote / volumen con mínimos y máximos
    allows_lot_sale: bool = True
    lot_min_qty: int = Field(default=10, ge=1)
    lot_max_qty: Optional[int] = Field(default=None, ge=1)
    lot_tiers: List[LotTier] = Field(default_factory=list)

    stock_available: int = Field(default=0, ge=0)
    media: List[MediaAsset] = Field(default_factory=list)
    is_active: bool = True

    class Settings:
        name = "marketplace_products"
        indexes = [
            IndexModel([("tenant_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="ix_mp_prod_tenant_active"),
            IndexModel([("tenant_id", ASCENDING), ("slug", ASCENDING)], unique=True, name="uq_mp_prod_tenant_slug"),
        ]


class NegotiationMessage(BaseModel):
    """Mensaje dentro de una negociación (texto o nota de audio)."""
    sender_user_id: PydanticObjectId
    sender_role: str  # "buyer" | "seller"
    kind: str = "text"  # "text" | "audio"
    text: Optional[str] = None
    audio_url: Optional[str] = None
    audio_duration_seconds: Optional[int] = Field(default=None, ge=1, le=300)
    proposed_mode: Optional[PurchaseMode] = None
    proposed_qty: Optional[int] = Field(default=None, ge=1)
    proposed_unit_price: Optional[Money] = None
    created_at: datetime = Field(default_factory=datetime.utcnow)


class NegotiationThread(TenantDocument):
    """Negociación entre comprador y vendedor antes o al cerrar la orden."""
    product_id: PydanticObjectId
    buyer_user_id: PydanticObjectId
    seller_user_id: PydanticObjectId
    purchase_mode: PurchaseMode
    requested_qty: int = Field(..., ge=1)
    offered_unit_price: Optional[Money] = None
    status: NegotiationStatus = NegotiationStatus.OPEN
    messages: List[NegotiationMessage] = Field(default_factory=list)

    class Settings:
        name = "negotiation_threads"
        indexes = [
            IndexModel([("tenant_id", ASCENDING), ("status", ASCENDING), ("updated_at", DESCENDING)], name="ix_mp_neg_tenant_status"),
            IndexModel([("buyer_user_id", ASCENDING), ("created_at", DESCENDING)], name="ix_mp_neg_buyer"),
        ]


class KycCaptureFrame(BaseModel):
    """Captura facial automática tomada en vivo (frente, lado, movimiento)."""
    angle_label: str  # "front" | "left" | "right" | "up" | "down"
    image_url: str
    sha256_hash: str
    captured_at: datetime = Field(default_factory=datetime.utcnow)


class IdentityVerificationRecord(TenantDocument):
    """Verificación de identidad con documento y capturas automáticas en vivo."""
    user_id: PydanticObjectId
    jurisdiction: JurisdictionCountry = JurisdictionCountry.PANAMA
    document_type: str = "id_card"  # "id_card" | "passport" | "business_id"
    document_number: str
    document_front_url: str
    document_back_url: Optional[str] = None
    live_captures: List[KycCaptureFrame] = Field(default_factory=list)
    face_match_score: Optional[float] = None
    status: KycStatus = KycStatus.PENDING_REVIEW
    jurisdiction_support_ref: Optional[str] = None  # Ej. contacto/referencia consular o legal del país

    class Settings:
        name = "identity_verifications"
        indexes = [
            IndexModel([("user_id", ASCENDING)], unique=True, name="uq_mp_kyc_user"),
            IndexModel([("tenant_id", ASCENDING), ("status", ASCENDING)], name="ix_mp_kyc_tenant_status"),
        ]


class ShipmentTrackingInfo(BaseModel):
    """Seguimiento del envío (directo, casillero o carga)."""
    shipping_method: str = "forwarder"  # "direct" | "forwarder" | "cargo"
    carrier_name: Optional[str] = None
    tracking_code: Optional[str] = None
    destination_hub: Optional[str] = None
    shipped_at: Optional[datetime] = None
    delivered_at: Optional[datetime] = None


class MarketplaceOrder(TenantDocument):
    """Orden con retención de pago (3 a 5 días) y trazabilidad de envío."""
    negotiation_id: Optional[PydanticObjectId] = None
    product_id: PydanticObjectId
    buyer_user_id: PydanticObjectId
    seller_user_id: PydanticObjectId
    purchase_mode: PurchaseMode
    quantity: int = Field(..., ge=1)
    unit_price: Money
    total_amount: Money
    currency: str = "USD"
    payment_ref: Optional[str] = None

    escrow_status: OrderEscrowStatus = OrderEscrowStatus.PENDING_PAYMENT
    hold_days: int = Field(default=3, ge=3, le=5)
    funds_held_at: Optional[datetime] = None
    release_eligible_at: Optional[datetime] = None
    shipment: ShipmentTrackingInfo = Field(default_factory=ShipmentTrackingInfo)

    class Settings:
        name = "marketplace_orders"
        indexes = [
            IndexModel([("tenant_id", ASCENDING), ("escrow_status", ASCENDING), ("created_at", DESCENDING)], name="ix_mp_ord_tenant_status"),
            IndexModel([("buyer_user_id", ASCENDING), ("created_at", DESCENDING)], name="ix_mp_ord_buyer"),
            IndexModel([("seller_user_id", ASCENDING), ("created_at", DESCENDING)], name="ix_mp_ord_seller"),
        ]
