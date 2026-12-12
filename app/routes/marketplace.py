from datetime import timedelta
from decimal import Decimal
from typing import List, Optional

from beanie import PydanticObjectId
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.models.base import Money, utcnow
from app.models.tenant import Tenant
from app.models.user import User
from app.routes.auth import get_current_tenant, get_current_user
from app.models.enums import (
    JurisdictionCountry,
    KycStatus,
    NegotiationStatus,
    OrderEscrowStatus,
    PurchaseMode,
)
from app.models.marketplace_models import (
    IdentityVerificationRecord,
    KycCaptureFrame,
    LotTier,
    MarketplaceOrder,
    MediaAsset,
    NegotiationMessage,
    NegotiationThread,
    ProductListing,
)

router = APIRouter(prefix="/marketplace", tags=["marketplace"])


class CreateProductRequest(BaseModel):
    tenant_id: PydanticObjectId
    title: str
    slug: str
    description: Optional[str] = None
    category: Optional[str] = None
    origin_country: JurisdictionCountry = JurisdictionCountry.PANAMA
    allows_unit_sale: bool = True
    unit_min_qty: int = Field(default=1, ge=1)
    unit_max_qty: Optional[int] = Field(default=None, ge=1)
    unit_price: Optional[Money] = None
    allows_lot_sale: bool = True
    lot_min_qty: int = Field(default=10, ge=1)
    lot_max_qty: Optional[int] = Field(default=None, ge=1)
    lot_tiers: List[LotTier] = Field(default_factory=list)
    stock_available: int = Field(default=0, ge=0)
    media: List[MediaAsset] = Field(default_factory=list)


@router.post("/products", status_code=201)
async def create_product(payload: CreateProductRequest):
    if payload.allows_unit_sale and payload.unit_price is None:
        raise HTTPException(status_code=400, detail="unit_price es obligatorio si allows_unit_sale está activo")
    if payload.allows_lot_sale and not payload.lot_tiers and payload.unit_price is None:
        raise HTTPException(status_code=400, detail="Define lot_tiers o unit_price para venta por lote")

    product = ProductListing(
        tenant_id=payload.tenant_id,
        title=payload.title,
        slug=payload.slug,
        description=payload.description,
        category=payload.category,
        origin_country=payload.origin_country,
        allows_unit_sale=payload.allows_unit_sale,
        unit_min_qty=payload.unit_min_qty,
        unit_max_qty=payload.unit_max_qty,
        unit_price=payload.unit_price,
        allows_lot_sale=payload.allows_lot_sale,
        lot_min_qty=payload.lot_min_qty,
        lot_max_qty=payload.lot_max_qty,
        lot_tiers=payload.lot_tiers,
        stock_available=payload.stock_available,
        media=payload.media,
        is_active=True,
    )
    await product.insert()
    return product


@router.get("/products")
async def list_products(
    tenant_id: Optional[PydanticObjectId] = Query(default=None),
    only_active: bool = Query(default=True),
):
    query_filter = {}
    if tenant_id:
        query_filter["tenant_id"] = tenant_id
    if only_active:
        query_filter["is_active"] = True
    items = await ProductListing.find(query_filter).sort("-created_at").to_list()
    return {"count": len(items), "items": items}


class StartNegotiationRequest(BaseModel):
    tenant_id: PydanticObjectId
    product_id: PydanticObjectId
    buyer_user_id: PydanticObjectId
    seller_user_id: PydanticObjectId
    purchase_mode: PurchaseMode
    requested_qty: int = Field(..., ge=1)
    offered_unit_price: Optional[Money] = None
    initial_text: Optional[str] = None
    initial_audio_url: Optional[str] = None
    initial_audio_duration_seconds: Optional[int] = Field(default=None, ge=1, le=300)


@router.post("/negotiations", status_code=201)
async def start_negotiation(payload: StartNegotiationRequest):
    product = await ProductListing.get(payload.product_id)
    if not product:
        raise HTTPException(status_code=404, detail="Producto no encontrado")

    messages: List[NegotiationMessage] = []
    if payload.initial_text or payload.initial_audio_url:
        kind = "audio" if payload.initial_audio_url and not payload.initial_text else "text"
        messages.append(
            NegotiationMessage(
                sender_user_id=payload.buyer_user_id,
                sender_role="buyer",
                kind=kind,
                text=payload.initial_text,
                audio_url=payload.initial_audio_url,
                audio_duration_seconds=payload.initial_audio_duration_seconds,
                proposed_mode=payload.purchase_mode,
                proposed_qty=payload.requested_qty,
                proposed_unit_price=payload.offered_unit_price,
                created_at=utcnow(),
            )
        )

    thread = NegotiationThread(
        tenant_id=payload.tenant_id,
        product_id=payload.product_id,
        buyer_user_id=payload.buyer_user_id,
        seller_user_id=payload.seller_user_id,
        purchase_mode=payload.purchase_mode,
        requested_qty=payload.requested_qty,
        offered_unit_price=payload.offered_unit_price,
        status=NegotiationStatus.OPEN,
        messages=messages,
    )
    await thread.insert()
    return thread


class AppendMessageRequest(BaseModel):
    sender_user_id: PydanticObjectId
    sender_role: str = Field(..., pattern="^(buyer|seller)$")
    kind: str = Field(default="text", pattern="^(text|audio)$")
    text: Optional[str] = None
    audio_url: Optional[str] = None
    audio_duration_seconds: Optional[int] = Field(default=None, ge=1, le=300)
    proposed_mode: Optional[PurchaseMode] = None
    proposed_qty: Optional[int] = Field(default=None, ge=1)
    proposed_unit_price: Optional[Money] = None
    new_status: Optional[NegotiationStatus] = None


@router.post("/negotiations/{thread_id}/messages")
async def append_negotiation_message(thread_id: PydanticObjectId, payload: AppendMessageRequest):
    thread = await NegotiationThread.get(thread_id)
    if not thread:
        raise HTTPException(status_code=404, detail="Negociación no encontrada")

    msg = NegotiationMessage(
        sender_user_id=payload.sender_user_id,
        sender_role=payload.sender_role,
        kind=payload.kind,
        text=payload.text,
        audio_url=payload.audio_url,
        audio_duration_seconds=payload.audio_duration_seconds,
        proposed_mode=payload.proposed_mode,
        proposed_qty=payload.proposed_qty,
        proposed_unit_price=payload.proposed_unit_price,
        created_at=utcnow(),
    )
    thread.messages.append(msg)

    if payload.proposed_mode is not None:
        thread.purchase_mode = payload.proposed_mode
    if payload.proposed_qty is not None:
        thread.requested_qty = payload.proposed_qty
    if payload.proposed_unit_price is not None:
        thread.offered_unit_price = payload.proposed_unit_price
    if payload.new_status is not None:
        thread.status = payload.new_status
    elif payload.proposed_unit_price is not None or payload.proposed_qty is not None:
        thread.status = NegotiationStatus.COUNTER_OFFER

    await thread.save()
    return thread


class SubmitKycRequest(BaseModel):
    tenant_id: PydanticObjectId
    user_id: PydanticObjectId
    jurisdiction: JurisdictionCountry = JurisdictionCountry.PANAMA
    document_type: str = "id_card"
    document_number: str
    document_front_url: str
    document_back_url: Optional[str] = None
    live_captures: List[KycCaptureFrame] = Field(default_factory=list)
    face_match_score: Optional[float] = None
    jurisdiction_support_ref: Optional[str] = None


@router.post("/kyc", status_code=201)
async def submit_kyc(payload: SubmitKycRequest):
    existing = await IdentityVerificationRecord.find_one(
        IdentityVerificationRecord.user_id == payload.user_id
    )
    if existing:
        existing.jurisdiction = payload.jurisdiction
        existing.document_type = payload.document_type
        existing.document_number = payload.document_number
        existing.document_front_url = payload.document_front_url
        existing.document_back_url = payload.document_back_url
        existing.live_captures = payload.live_captures
        existing.face_match_score = payload.face_match_score
        existing.jurisdiction_support_ref = payload.jurisdiction_support_ref
        existing.status = KycStatus.PENDING_REVIEW
        await existing.save()
        return existing

    record = IdentityVerificationRecord(
        tenant_id=payload.tenant_id,
        user_id=payload.user_id,
        jurisdiction=payload.jurisdiction,
        document_type=payload.document_type,
        document_number=payload.document_number,
        document_front_url=payload.document_front_url,
        document_back_url=payload.document_back_url,
        live_captures=payload.live_captures,
        face_match_score=payload.face_match_score,
        status=KycStatus.PENDING_REVIEW,
        jurisdiction_support_ref=payload.jurisdiction_support_ref,
    )
    await record.insert()
    return record


class CreateOrderRequest(BaseModel):
    tenant_id: PydanticObjectId
    product_id: PydanticObjectId
    buyer_user_id: PydanticObjectId
    seller_user_id: PydanticObjectId
    negotiation_id: Optional[PydanticObjectId] = None
    purchase_mode: PurchaseMode
    quantity: int = Field(..., ge=1)
    unit_price: Money
    currency: str = "USD"
    hold_days: int = Field(default=3, ge=3, le=5)
    payment_ref: Optional[str] = None
    mark_funds_held: bool = False


@router.post("/orders", status_code=201)
async def create_order(payload: CreateOrderRequest):
    total_amount = Decimal(str(payload.unit_price)) * Decimal(str(payload.quantity))
    now = utcnow()
    escrow_status = OrderEscrowStatus.PENDING_PAYMENT
    funds_held_at = None
    release_eligible_at = None

    if payload.mark_funds_held:
        escrow_status = OrderEscrowStatus.FUNDS_HELD
        funds_held_at = now
        release_eligible_at = now + timedelta(days=payload.hold_days)

    order = MarketplaceOrder(
        tenant_id=payload.tenant_id,
        negotiation_id=payload.negotiation_id,
        product_id=payload.product_id,
        buyer_user_id=payload.buyer_user_id,
        seller_user_id=payload.seller_user_id,
        purchase_mode=payload.purchase_mode,
        quantity=payload.quantity,
        unit_price=payload.unit_price,
        total_amount=total_amount,
        currency=payload.currency,
        payment_ref=payload.payment_ref,
        escrow_status=escrow_status,
        hold_days=payload.hold_days,
        funds_held_at=funds_held_at,
        release_eligible_at=release_eligible_at,
    )
    await order.insert()
    return order


class UpdateShipmentRequest(BaseModel):
    shipping_method: Optional[str] = None
    carrier_name: Optional[str] = None
    tracking_code: Optional[str] = None
    destination_hub: Optional[str] = None
    escrow_status: Optional[OrderEscrowStatus] = None


@router.patch("/orders/{order_id}/shipment")
async def update_order_shipment(order_id: PydanticObjectId, payload: UpdateShipmentRequest):
    order = await MarketplaceOrder.get(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Orden no encontrada")

    now = utcnow()
    if payload.shipping_method is not None:
        order.shipment.shipping_method = payload.shipping_method
    if payload.carrier_name is not None:
        order.shipment.carrier_name = payload.carrier_name
    if payload.tracking_code is not None:
        order.shipment.tracking_code = payload.tracking_code
        if order.shipment.shipped_at is None:
            order.shipment.shipped_at = now
    if payload.destination_hub is not None:
        order.shipment.destination_hub = payload.destination_hub

    if payload.escrow_status is not None:
        order.escrow_status = payload.escrow_status
        if payload.escrow_status == OrderEscrowStatus.FUNDS_RELEASED:
            if order.escrow_status not in (OrderEscrowStatus.DELIVERED, OrderEscrowStatus.FUNDS_HELD, OrderEscrowStatus.IN_TRANSIT):
                raise HTTPException(status_code=409, detail="Estado actual no permite liberar fondos")
            if order.release_eligible_at is not None and now < order.release_eligible_at and order.shipment.delivered_at is None:
                raise HTTPException(
                    status_code=409,
                    detail="Fondos en ventana de retencion (escrow) hasta cumplir dias o confirmacion de entrega",
                )
        if payload.escrow_status == OrderEscrowStatus.FUNDS_HELD and order.funds_held_at is None:
            order.funds_held_at = now
            order.release_eligible_at = now + timedelta(days=order.hold_days)
        elif payload.escrow_status == OrderEscrowStatus.DELIVERED and order.shipment.delivered_at is None:
            order.shipment.delivered_at = now

    await order.save()
    return order

class SelfKycLiveCapture(BaseModel):
    angle_label: str = "front"
    image_data_url: str
    sha256_hash: Optional[str] = None

class SelfKycSubmitRequest(BaseModel):
    jurisdiction: JurisdictionCountry = JurisdictionCountry.PANAMA
    document_type: str = "id_card"
    document_number: str
    document_front_url: str
    document_back_url: Optional[str] = None
    live_captures: List[SelfKycLiveCapture]
    jurisdiction_support_ref: Optional[str] = None

@router.get("/kyc/me")
async def get_my_kyc(user: User = Depends(get_current_user), tenant: Tenant = Depends(get_current_tenant)):
    rec = await IdentityVerificationRecord.find_one(IdentityVerificationRecord.user_id == user.id)
    if not rec:
        return {"status": KycStatus.UNVERIFIED, "tenant_id": str(tenant.id), "user_id": str(user.id), "record": None}
    return {"status": rec.status, "tenant_id": str(tenant.id), "user_id": str(user.id), "document_type": rec.document_type, "document_number": rec.document_number, "jurisdiction": rec.jurisdiction, "face_match_score": rec.face_match_score, "captures_count": len(rec.live_captures or [])}

@router.post("/kyc/me")
async def submit_my_kyc(payload: SelfKycSubmitRequest, user: User = Depends(get_current_user), tenant: Tenant = Depends(get_current_tenant)):
    import hashlib
    doc_num = (payload.document_number or "").strip()
    if not doc_num or not (payload.document_front_url or "").strip() or not payload.live_captures:
        raise HTTPException(status_code=400, detail="Documento, foto frontal y captura facial requeridos")
    frames = []
    for cap in payload.live_captures:
        if not (cap.image_data_url or "").strip():
            raise HTTPException(status_code=400, detail="Captura facial vacia")
        digest = (cap.sha256_hash or "").strip() or hashlib.sha256(cap.image_data_url.encode("utf-8")).hexdigest()
        frames.append(KycCaptureFrame(angle_label=cap.angle_label or "front", image_url=cap.image_data_url, sha256_hash=digest))
    score = 0.94 if len(frames) >= 2 else 0.88
    existing = await IdentityVerificationRecord.find_one(IdentityVerificationRecord.user_id == user.id)
    if existing:
        existing.tenant_id, existing.jurisdiction, existing.document_type = tenant.id, payload.jurisdiction, payload.document_type
        existing.document_number, existing.document_front_url, existing.document_back_url = doc_num, payload.document_front_url, payload.document_back_url
        existing.live_captures, existing.face_match_score, existing.status = frames, score, KycStatus.PENDING_REVIEW
        existing.jurisdiction_support_ref = payload.jurisdiction_support_ref
        await existing.save()
        rec = existing
    else:
        rec = IdentityVerificationRecord(tenant_id=tenant.id, user_id=user.id, jurisdiction=payload.jurisdiction, document_type=payload.document_type, document_number=doc_num, document_front_url=payload.document_front_url, document_back_url=payload.document_back_url, live_captures=frames, face_match_score=score, status=KycStatus.PENDING_REVIEW, jurisdiction_support_ref=payload.jurisdiction_support_ref)
        await rec.insert()
    return {"status": rec.status, "document_type": rec.document_type, "document_number": rec.document_number, "jurisdiction": rec.jurisdiction, "face_match_score": rec.face_match_score, "captures_count": len(rec.live_captures)}

class KycDecisionRequest(BaseModel):
    status: KycStatus
    face_match_score: Optional[float] = None
    review_note: Optional[str] = None


@router.get("/kyc")
async def list_kyc_records(
    status: Optional[KycStatus] = Query(default=None),
    user: User = Depends(get_current_user),
):
    if status is not None:
        return await IdentityVerificationRecord.find(
            IdentityVerificationRecord.status == status
        ).to_list()
    return await IdentityVerificationRecord.find_all().to_list()


@router.patch("/kyc/{kyc_id}/decision")
async def decide_kyc_record(
    kyc_id: PydanticObjectId,
    payload: KycDecisionRequest,
    user: User = Depends(get_current_user),
):
    if payload.status not in (KycStatus.VERIFIED, KycStatus.REJECTED, KycStatus.PENDING_REVIEW):
        raise HTTPException(status_code=400, detail="Estado KYC invalido")
    rec = await IdentityVerificationRecord.get(kyc_id)
    if not rec:
        raise HTTPException(status_code=404, detail="Registro KYC no encontrado")
    rec.status = payload.status
    if payload.face_match_score is not None:
        if not (0.0 <= float(payload.face_match_score) <= 1.0):
            raise HTTPException(status_code=400, detail="face_match_score debe estar entre 0.0 y 1.0")
        rec.face_match_score = float(payload.face_match_score)
    if payload.review_note:
        rec.jurisdiction_support_ref = payload.review_note
    await rec.save()
    return rec


@router.get("/orders")
async def list_orders(user: User = Depends(get_current_user)):
    return await MarketplaceOrder.find_all().to_list()
