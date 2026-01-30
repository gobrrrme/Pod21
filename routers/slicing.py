"""
POD21 Slicing Router
3D model upload and slicing endpoints
"""
from fastapi import APIRouter, HTTPException, Request, UploadFile, File, Form, Depends
from fastapi.responses import FileResponse, JSONResponse
from typing import Optional
from pathlib import Path
import os
import hashlib
import time
import logging
import uuid

from schemas import SlicingRequest, SlicingResult, FilamentType, APIResponse, OrderCreate
from security import RequestValidator, sanitize_filename, get_current_user
from services.slicing import slicing_service
from services.btcpay import price_converter
from db import get_session, OrderRepository, ProviderRepository
from db.encryption import encrypt
from config import settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/slicing", tags=["Slicing"])


# ============================================
# File Upload and Slicing
# ============================================

@router.post("/process", response_model=SlicingResult)
async def process_3d_file(
    request: Request,
    file: UploadFile = File(...),
    quality: str = Form(...),
    filament_type: FilamentType = Form(...)
):
    """
    Upload and process a 3D file through OrcaSlicer.
    Returns slicing results including cost calculation.
    """
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    # Validate file
    RequestValidator.validate_file_upload(
        content_type=file.content_type or "",
        file_size=file.size or 0,
        filename=file.filename or ""
    )

    # Generate unique filename
    original_filename = sanitize_filename(file.filename or "model.stl")
    timestamp = int(time.time() * 1000)
    file_hash = hashlib.md5(f"{client_ip}{timestamp}".encode()).hexdigest()[:8]
    ext = os.path.splitext(original_filename)[1].lower()
    temp_filename = f"file_{file_hash}{ext}"
    temp_path = Path(settings.temp_dir) / temp_filename

    # Save uploaded file
    try:
        content = await file.read()
        with open(temp_path, "wb") as f:
            f.write(content)
        logger.info(f"File saved: {temp_path} ({len(content)} bytes)")
    except Exception as e:
        logger.error(f"File save error: {e}")
        raise HTTPException(500, "Error saving file")

    # Security validation
    valid, error_msg = slicing_service.validate_file(str(temp_path), original_filename)
    if not valid:
        slicing_service.quarantine_file(str(temp_path), original_filename, error_msg)
        raise HTTPException(400, f"Security validation failed: {error_msg}")

    # Process file
    try:
        result = await slicing_service.process_file(
            file_path=str(temp_path),
            quality=quality,
            filament_type=filament_type.value,
            original_filename=original_filename
        )

        if not result.get("success"):
            raise HTTPException(400, result.get("error", "Slicing failed"))

        # Convert EUR to sats using BTCPay Server rate
        try:
            total_sats = await price_converter.eur_to_sats(result["total_cost_eur"])
            result["total_cost_sats"] = total_sats
        except Exception as e:
            logger.error(f"BTCPay price conversion failed: {e}")
            raise HTTPException(503, "Could not get exchange rate from BTCPay Server")

        return SlicingResult(**result)

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Slicing error: {e}")
        raise HTTPException(500, f"Slicing error: {str(e)}")
    finally:
        # Cleanup temp file
        if temp_path.exists():
            temp_path.unlink()


# ============================================
# Create Order from Slicing Result
# ============================================

@router.post("/create-order", response_model=APIResponse)
async def create_order_from_slicing(
    request: Request,
    quality: str = Form(...),
    filament_type: FilamentType = Form(...),
    color: Optional[str] = Form(None),
    total_sats: int = Form(...),
    filename: str = Form(...),
    customer_email: Optional[str] = Form(None),
    shipping_address: Optional[str] = Form(None),
    provider_id: Optional[int] = Form(None),
    customer_lat: Optional[float] = Form(None),
    customer_lng: Optional[float] = Form(None),
    user: Optional[dict] = Depends(get_current_user)
):
    """
    Create an order from slicing results.
    Optionally assigns to a specific provider or auto-routes.
    """
    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    # Calculate fee split
    platform_fee = int(total_sats * settings.platform_fee_percent / 100)
    provider_payout = total_sats - platform_fee

    async with get_session() as session:
        # Auto-select provider if not specified
        if not provider_id and customer_lat and customer_lng:
            provider_id = await auto_select_provider(
                session, customer_lat, customer_lng, filament_type.value
            )

        # Create order
        order_data = {
            "order_uuid": str(uuid.uuid4()),
            "filename": sanitize_filename(filename),
            "original_filename": filename,
            "quality": quality,
            "material_type": filament_type.value,
            "color": color,
            "total_price_sats": total_sats,
            "platform_fee_sats": platform_fee,
            "provider_payout_sats": provider_payout,
            "customer_email": customer_email,
            "shipping_address": shipping_address,
            "provider_id": provider_id
        }

        # Add customer nostr pubkey if authenticated (encrypted for privacy)
        if user and user.get("type") == "nostr":
            order_data["customer_nostr_pubkey"] = encrypt(user.get("sub"))

        order = await OrderRepository.create(session, order_data)

        logger.info(f"Order created: {order.order_uuid}")

        return APIResponse(
            success=True,
            message="Order created",
            data={
                "order_uuid": order.order_uuid,
                "total_sats": total_sats,
                "platform_fee_sats": platform_fee,
                "provider_payout_sats": provider_payout,
                "provider_id": provider_id
            }
        )


async def auto_select_provider(
    session,
    customer_lat: float,
    customer_lng: float,
    material_type: str
) -> Optional[int]:
    """Auto-select best provider based on location"""
    import math

    def haversine(lat1, lon1, lat2, lon2):
        R = 6371  # Earth radius in km
        dlat = math.radians(lat2 - lat1)
        dlon = math.radians(lon2 - lon1)
        a = (
            math.sin(dlat / 2) ** 2 +
            math.cos(math.radians(lat1)) *
            math.cos(math.radians(lat2)) *
            math.sin(dlon / 2) ** 2
        )
        c = 2 * math.asin(math.sqrt(a))
        return R * c

    providers = await ProviderRepository.get_active_for_globe(session)

    if not providers:
        return None

    # Score providers by distance and rating
    scored = []
    for p in providers:
        distance = haversine(customer_lat, customer_lng, p.latitude, p.longitude)
        # Score: lower distance = better, higher rating = better
        score = (1000 / (distance + 1)) + (p.rating * 10)
        scored.append((p.id, score, distance))

    # Sort by score descending
    scored.sort(key=lambda x: x[1], reverse=True)

    return scored[0][0] if scored else None


# ============================================
# Download Processed File
# ============================================

@router.get("/download/{filename}")
async def download_processed_file(filename: str):
    """Download a processed 3MF file"""
    # Sanitize filename to prevent path traversal
    safe_filename = sanitize_filename(filename)
    file_path = Path(settings.exports_dir) / safe_filename

    if not file_path.exists():
        # Try temp directory
        file_path = Path(settings.temp_dir) / "output.3mf"

    if not file_path.exists():
        raise HTTPException(404, "File not found")

    return FileResponse(
        path=file_path,
        filename=safe_filename,
        media_type="application/octet-stream"
    )


# ============================================
# List Quality Profiles
# ============================================

@router.get("/profiles", response_model=APIResponse)
async def list_quality_profiles():
    """List available quality profiles"""
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    process_dir = Path(base_dir) / "files/process"

    profiles = {}
    for file in process_dir.rglob("*.json"):
        name = file.stem
        clean_name = name.split("@")[0].strip() if "@" in name else name.strip()
        profiles[clean_name] = str(file)

    return APIResponse(
        success=True,
        message=f"Found {len(profiles)} quality profiles",
        data={"profiles": list(profiles.keys())}
    )


# ============================================
# List Filament Types
# ============================================

@router.get("/filaments", response_model=APIResponse)
async def list_filament_types():
    """List available filament types"""
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    filament_dir = Path(base_dir) / "files/filament"

    filaments = {}
    for file in filament_dir.rglob("*.json"):
        name = file.stem.split("@")[0].strip()
        filaments[name] = str(file)

    return APIResponse(
        success=True,
        message=f"Found {len(filaments)} filament types",
        data={"filaments": list(filaments.keys())}
    )


# ============================================
# Service Status
# ============================================

@router.get("/status", response_model=APIResponse)
async def slicing_status():
    """Get slicing service status"""
    temp_dir = Path(settings.temp_dir)
    exports_dir = Path(settings.exports_dir)
    quarantine_dir = Path(settings.quarantine_dir)

    return APIResponse(
        success=True,
        message="Slicing service status",
        data={
            "max_file_size_mb": settings.max_file_size / 1024 / 1024,
            "max_concurrent_jobs": settings.max_concurrent_slicing,
            "temp_files": len(list(temp_dir.glob("*"))) if temp_dir.exists() else 0,
            "exported_files": len(list(exports_dir.glob("*.3mf"))) if exports_dir.exists() else 0,
            "quarantined_files": len(list(quarantine_dir.glob("*"))) if quarantine_dir.exists() else 0
        }
    )
