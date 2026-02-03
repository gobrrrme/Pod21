"""
POD21 - Bitcoin 3D Printing Marketplace
FastAPI Application Entry Point
"""
from typing import Optional
from fastapi import FastAPI, Request, UploadFile, File, Form, HTTPException, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, HTMLResponse, RedirectResponse
from contextlib import asynccontextmanager
from pathlib import Path
import logging
import os
import asyncio

from config import settings
from security import SecurityHeadersMiddleware, RateLimitMiddleware, decode_access_token
from db import init_db, close_db, AdminRepository, OrderRepository, ProviderRepository, get_session
from routers.auth import router as auth_router
from services.btcpay import price_converter
import uuid
from datetime import datetime, timedelta

# Simple in-memory cache for slice results (with expiration)
slice_results_cache = {}
CACHE_EXPIRY_MINUTES = 60

# Country name normalization to English
COUNTRY_NAME_MAP = {
    # German
    "österreich": "Austria",
    "deutschland": "Germany",
    "schweiz": "Switzerland",
    "schweiz/suisse/svizzera/svizra": "Switzerland",
    # French
    "suisse": "Switzerland",
    "allemagne": "Germany",
    "autriche": "Austria",
    # Italian
    "svizzera": "Switzerland",
    "austria": "Austria",
    "germania": "Germany",
    # Portuguese
    "brasil": "Brazil",
    # Spanish
    "alemania": "Germany",
    "suiza": "Switzerland",
    # Dutch
    "zwitserland": "Switzerland",
    "duitsland": "Germany",
    "oostenrijk": "Austria",
    # Common variations
    "usa": "United States",
    "u.s.a.": "United States",
    "u.s.": "United States",
    "uk": "United Kingdom",
    "u.k.": "United Kingdom",
    "england": "United Kingdom",
    "nederland": "Netherlands",
    "holland": "Netherlands",
    "belgien": "Belgium",
    "belgique": "Belgium",
    "tschechien": "Czech Republic",
    "česko": "Czech Republic",
    "polska": "Poland",
    "polen": "Poland",
    "magyarország": "Hungary",
    "ungarn": "Hungary",
    "españa": "Spain",
    "spanien": "Spain",
    "frankreich": "France",
    "italien": "Italy",
    "italia": "Italy",
    "日本": "Japan",
    "中国": "China",
}

def normalize_country(country: str) -> str:
    """Normalize country name to English"""
    if not country:
        return country
    # Check direct match (case-insensitive)
    lower = country.lower().strip()
    if lower in COUNTRY_NAME_MAP:
        return COUNTRY_NAME_MAP[lower]
    # Return original with title case if not in map
    return country.strip()

import re

def extract_filament_density(gcode_content: str) -> float:
    """Extract filament density from gcode header comments"""
    if not gcode_content:
        return None
    # Look for patterns like "; filament_density: 1.26" or "; filament_density = 1.26"
    match = re.search(r';\s*filament_density[:\s=]+(\d+\.?\d*)', gcode_content[:5000])
    if match:
        try:
            return float(match.group(1))
        except ValueError:
            pass
    return None

# HTTP client for remote slicer service
import httpx

async def call_remote_slicer(file_content: bytes, filename: str, quality: str, filament_type: str) -> dict:
    """Call the remote slicer service via HTTP"""
    async with httpx.AsyncClient(timeout=settings.slicing_timeout) as client:
        files = {"file": (filename, file_content)}
        data = {"quality": quality, "filament_type": filament_type}

        response = await client.post(
            f"{settings.slicer_url}/slice",
            files=files,
            data=data
        )

        if response.status_code != 200:
            error_detail = response.json().get("detail", "Slicing failed")
            return {"success": False, "error": error_detail}

        result = response.json()

        # Fetch gcode and 3MF from slicer service with retry
        if result.get("success") and result.get("job_id"):
            import asyncio
            import logging
            logger = logging.getLogger(__name__)
            job_id = result['job_id']
            gcode_content = None

            # Retry up to 5 times with increasing delays
            for attempt in range(5):
                try:
                    logger.info(f"Fetching gcode for job {job_id}, attempt {attempt + 1}")
                    gcode_response = await client.get(f"{settings.slicer_url}/gcode/{job_id}")
                    if gcode_response.status_code == 200:
                        gcode_content = gcode_response.text
                        if gcode_content and len(gcode_content) > 100:
                            logger.info(f"Gcode fetched successfully, size: {len(gcode_content)}")
                            result["gcode_content"] = gcode_content
                            break
                        else:
                            logger.warning(f"Gcode too small: {len(gcode_content) if gcode_content else 0}")
                    else:
                        logger.warning(f"Gcode fetch returned status {gcode_response.status_code}")
                except Exception as e:
                    logger.warning(f"Gcode fetch attempt {attempt + 1} failed: {e}")

                # Wait before retry (0.5s, 1s, 1.5s, 2s, 2.5s)
                if attempt < 4:
                    await asyncio.sleep(0.5 * (attempt + 1))

            if not result.get("gcode_content"):
                logger.error(f"Failed to fetch gcode for job {job_id} after 5 attempts")

            # Fetch 3MF file from slicer service (security: sanitized export)
            for attempt in range(3):
                try:
                    logger.info(f"Fetching 3MF for job {job_id}, attempt {attempt + 1}")
                    threemf_response = await client.get(f"{settings.slicer_url}/3mf/{job_id}")
                    if threemf_response.status_code == 200:
                        threemf_content = threemf_response.content
                        if threemf_content and len(threemf_content) > 100:
                            # Save 3MF to exports directory (use absolute path)
                            safe_name = re.sub(r"[^\w\.-]", "_", filename)
                            export_base = os.path.splitext(safe_name)[0]
                            export_filename = f"{export_base}_{job_id}.3mf"
                            exports_dir_abs = Path(settings.exports_dir).resolve()
                            export_path = exports_dir_abs / export_filename

                            os.makedirs(exports_dir_abs, exist_ok=True)
                            with open(export_path, "wb") as f:
                                f.write(threemf_content)

                            result["export_filename"] = export_filename
                            result["export_path"] = str(export_path)
                            logger.info(f"3MF saved: {export_path} ({len(threemf_content)} bytes)")
                            break
                        else:
                            logger.warning(f"3MF too small: {len(threemf_content) if threemf_content else 0}")
                    else:
                        logger.warning(f"3MF fetch returned status {threemf_response.status_code}")
                except Exception as e:
                    logger.warning(f"3MF fetch attempt {attempt + 1} failed: {e}")

                if attempt < 2:
                    await asyncio.sleep(0.5 * (attempt + 1))

            if not result.get("export_filename"):
                logger.warning(f"Failed to fetch 3MF for job {job_id} - gcode will be used as fallback")

        return result
from routers.provider import router as provider_router
from routers.user import router as user_router
from routers.payment import router as payment_router
from routers.admin import router as admin_router, html_router as admin_html_router
from routers.slicing import router as slicing_router

# ============================================
# Logging Configuration
# ============================================

logging.basicConfig(
    level=logging.DEBUG if settings.debug else logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)


# ============================================
# Helper: Decrypt provider sensitive fields for display
# ============================================

def decrypt_provider_for_display(provider):
    """
    Create a wrapper that decrypts sensitive fields when accessed.
    Used for passing provider data to templates.
    """
    from db.encryption import decrypt
    from enum import Enum

    class DecryptedProvider:
        def __init__(self, original):
            self._original = original

        def __getattr__(self, name):
            value = getattr(self._original, name)
            # Decrypt sensitive fields
            if name == 'lightning_address' and value:
                return decrypt(value)
            # Convert enums to their string values for templates
            if isinstance(value, Enum):
                return value.value
            return value

        # Allow iteration over materials relationship
        @property
        def materials(self):
            return self._original.materials if hasattr(self._original, 'materials') else []

    return DecryptedProvider(provider)


# ============================================
# Application Lifespan
# ============================================

async def cleanup_pending_orders():
    """Delete orders that have been pending for more than 1 hour"""
    from datetime import datetime, timedelta
    from db import OrderRepository, PaymentStatusEnum
    from sqlalchemy import text

    while True:
        try:
            await asyncio.sleep(300)  # Run every 5 minutes

            async with get_session() as session:
                # Find pending orders older than 1 hour
                cutoff_time = datetime.utcnow() - timedelta(hours=1)

                result = await session.execute(
                    text("""
                        SELECT id, order_uuid, filename, file_path
                        FROM orders
                        WHERE payment_status = 'PENDING'
                          AND created_at < :cutoff
                    """),
                    {"cutoff": cutoff_time}
                )
                expired_orders = result.fetchall()

                if expired_orders:
                    logger.info(f"Cleaning up {len(expired_orders)} expired pending orders")

                    for order in expired_orders:
                        order_id, order_uuid, filename, file_path = order

                        # Delete associated files
                        if file_path:
                            try:
                                file_to_delete = Path(file_path)
                                if file_to_delete.exists():
                                    file_to_delete.unlink()
                                    logger.debug(f"Deleted file: {file_path}")
                            except Exception as e:
                                logger.warning(f"Could not delete file {file_path}: {e}")

                        # Also try exports/temp directories
                        if filename:
                            for dir_path in [settings.exports_dir, settings.temp_dir]:
                                try:
                                    potential_file = Path(dir_path) / filename
                                    if potential_file.exists():
                                        potential_file.unlink()
                                        logger.debug(f"Deleted file: {potential_file}")
                                except Exception as e:
                                    pass

                    # Delete the orders from database
                    await session.execute(
                        text("""
                            DELETE FROM orders
                            WHERE payment_status = 'PENDING'
                              AND created_at < :cutoff
                        """),
                        {"cutoff": cutoff_time}
                    )

                    logger.info(f"Deleted {len(expired_orders)} expired pending orders")

        except asyncio.CancelledError:
            logger.info("Order cleanup task cancelled")
            break
        except Exception as e:
            logger.error(f"Error in order cleanup task: {e}")
            await asyncio.sleep(60)  # Wait a minute before retrying on error


# Background task reference
_cleanup_task = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup and shutdown"""
    global _cleanup_task

    # Startup
    logger.info("Starting POD21 API...")

    # Initialize database
    await init_db()
    logger.info("Database initialized")

    # Initialize encryption with validation
    from db.encryption import init_encryption, encryption_enabled
    init_encryption(settings.db_encryption_key)
    if encryption_enabled():
        logger.info("Encryption initialized and ENABLED")
    else:
        logger.critical("WARNING: Encryption is DISABLED! Set DB_ENCRYPTION_KEY in environment!")
        logger.critical("Sensitive data will be stored in PLAINTEXT!")

    # Ensure admin user exists and default settings
    from db import SettingsRepository
    async with get_session() as session:
        await AdminRepository.ensure_admin_exists(session)
        await SettingsRepository.ensure_defaults(session)

    # Create directories
    os.makedirs(settings.temp_dir, exist_ok=True)
    os.makedirs(settings.exports_dir, exist_ok=True)
    os.makedirs(settings.quarantine_dir, exist_ok=True)

    # Start background cleanup task
    _cleanup_task = asyncio.create_task(cleanup_pending_orders())
    logger.info("Order cleanup task started (pending orders expire after 1 hour)")

    logger.info(f"POD21 API started on port 8080")
    logger.info(f"Debug mode: {settings.debug}")

    yield

    # Shutdown
    logger.info("Shutting down POD21 API...")

    # Cancel cleanup task
    if _cleanup_task:
        _cleanup_task.cancel()
        try:
            await _cleanup_task
        except asyncio.CancelledError:
            pass

    await close_db()


# ============================================
# FastAPI Application
# ============================================

app = FastAPI(
    title="POD21 API",
    description="Bitcoin-native 3D Printing Marketplace",
    version=settings.app_version,
    lifespan=lifespan,
    docs_url="/api/docs" if settings.debug else None,
    redoc_url="/api/redoc" if settings.debug else None,
    openapi_url="/api/openapi.json" if settings.debug else None
)


# ============================================
# Middleware
# ============================================

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"]
)

# Security Headers
app.add_middleware(SecurityHeadersMiddleware)

# Rate Limiting
app.add_middleware(RateLimitMiddleware)


# ============================================
# Include Routers
# ============================================

app.include_router(auth_router)
app.include_router(provider_router)
app.include_router(user_router)
app.include_router(payment_router)
app.include_router(admin_router)
app.include_router(admin_html_router)
app.include_router(slicing_router)


# ============================================
# Templates Setup
# ============================================

# Use absolute path for Docker container
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
static_dir = os.path.join(BASE_DIR, "static")
templates_dir = os.path.join(BASE_DIR, "templates")

# Log paths for debugging
logger.info(f"Static dir: {static_dir} (exists: {os.path.exists(static_dir)})")
logger.info(f"Templates dir: {templates_dir} (exists: {os.path.exists(templates_dir)})")

# Templates
templates = Jinja2Templates(directory=templates_dir)

# Custom Jinja2 template functions
def shorten_npub(npub: str, length: int = 12) -> str:
    """Shorten npub for display: npub1abc...xyz"""
    if not npub or len(npub) <= length:
        return npub
    half = length // 2
    return f"{npub[:half]}...{npub[-half:]}"

# Register custom functions in Jinja2 globals
templates.env.globals["shorten_npub"] = shorten_npub


# ============================================
# Root Routes
# ============================================

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    """Home page with 3D upload"""
    from pathlib import Path

    # Load quality profiles from files/process/
    process_dir = Path(BASE_DIR) / "files" / "process"
    json_dict = {}

    if process_dir.exists():
        for file in process_dir.glob("*.json"):
            # Clean name: remove .json and @BBL X1C suffix
            clean_name = file.stem.replace(" @BBL X1C", "")
            json_dict[clean_name] = str(file)

    # Sort by name
    sorted_json_dict = dict(sorted(json_dict.items()))

    return templates.TemplateResponse(
        "index.html",
        {"request": request, "json_dict": sorted_json_dict}
    )


@app.post("/price", response_class=HTMLResponse)
async def price_endpoint(
    request: Request,
    file: UploadFile = File(...),
    quality: str = Form(...),
    filament_type: str = Form(...)
):
    """Process 3D file and return pricing result page"""
    from services.slicing import slicing_service
    from security import sanitize_filename
    import hashlib
    import time

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    # Validate filament type
    if filament_type not in ['PLA', 'PETG']:
        return templates.TemplateResponse(
            "index.html",
            {"request": request, "json_dict": {}, "error": "Invalid filament type"}
        )

    # Validate file
    if not file.filename:
        return templates.TemplateResponse(
            "index.html",
            {"request": request, "json_dict": {}, "error": "No file selected"}
        )

    # Generate unique filename
    original_filename = sanitize_filename(file.filename)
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
        return templates.TemplateResponse(
            "index.html",
            {"request": request, "json_dict": {}, "error": "Error saving file"}
        )

    # Process file - use remote slicer if configured, otherwise local
    try:
        if settings.slicer_url:
            # Remote slicer service
            logger.info(f"Using remote slicer at {settings.slicer_url}")
            with open(temp_path, "rb") as f:
                file_content = f.read()
            result = await call_remote_slicer(file_content, original_filename, quality, filament_type)
        else:
            # Local slicing
            # Security validation (only for local slicing)
            valid, error_msg = slicing_service.validate_file(str(temp_path), original_filename)
            if not valid:
                slicing_service.quarantine_file(str(temp_path), original_filename, error_msg)
                return templates.TemplateResponse(
                    "index.html",
                    {"request": request, "json_dict": {}, "error": f"Security validation failed: {error_msg}"}
                )

            result = await slicing_service.process_file(
                file_path=str(temp_path),
                quality=quality,
                filament_type=filament_type,
                original_filename=original_filename
            )

        if not result.get("success"):
            error = result.get("error", "Slicing failed")
            return f"<html><body><h1>Slicing Error</h1><p>{error}</p><a href='/'>Back</a></body></html>"

        # Prepare result data - handle both local and remote slicer formats
        if settings.slicer_url:
            # Remote slicer format
            filament_data = result.get("filament", {})
            filament_used_g = filament_data.get("used_g", 0)
            filament_used_m = filament_data.get("used_m", 0)
            total_time_min = result.get("total_time_in_min", 0)

            # Calculate costs locally (remote slicer doesn't do this)
            from services.slicing import SlicingService
            costs = SlicingService()._calculate_costs(filament_used_g, total_time_min, filament_type)

            result_data = {
                "quality": quality,
                "filament_type": filament_type,
                "filament": {
                    "used_g": round(filament_used_g, 2),
                    "used_m": round(filament_used_m, 2)
                },
                "max_z": round(result.get("max_z", 0), 1),
                "model_time": result.get("model_time", "0m"),
                "model_time_in_min": result.get("model_time_in_min", 0),
                "total_time": result.get("total_time", "0m"),
                "total_time_in_min": round(total_time_min, 1),
                "first_layer_time": result.get("first_layer_time", "0m"),
                "first_layer_time_in_min": result.get("first_layer_time_in_min", 0),
                "model_weight": round(filament_used_g, 1),
                "material_cost": costs.get("material_cost_eur", 0),
                "electricity_cost": costs.get("electricity_cost_eur", 0),
                "maintenance_cost": costs.get("maintenance_cost_eur", 0),
                "printer_cost": costs.get("printer_cost_eur", 0),
                "minimum_price": costs.get("minimum_price_eur", 0),
                "total_cost": costs.get("total_cost_eur", 0),
                "original_filename": original_filename
            }
            gcode_content = result.get("gcode_content")
        else:
            # Local slicer format
            result_data = {
                "quality": quality,
                "filament_type": filament_type,
                "filament": {
                    "used_g": round(result.get("filament_used_g", 0), 2),
                    "used_m": round(result.get("filament_used_m", 0), 2)
                },
                "max_z": round(result.get("max_z_height", 0), 1),
                "model_time": result.get("model_time_str", "0m"),
                "model_time_in_min": result.get("model_time_min", 0),
                "total_time": result.get("total_time_str", "0m"),
                "total_time_in_min": round(result.get("print_time_minutes", 0), 1),
                "first_layer_time": result.get("first_layer_str", "0m"),
                "first_layer_time_in_min": result.get("first_layer_min", 0),
                "model_weight": round(result.get("filament_used_g", 0), 1),
                "material_cost": result.get("material_cost_eur", 0),
                "electricity_cost": result.get("electricity_cost_eur", 0),
                "maintenance_cost": result.get("maintenance_cost_eur", 0),
                "printer_cost": result.get("printer_cost_eur", 0),
                "minimum_price": result.get("minimum_price_eur", 0),
                "total_cost": result.get("total_cost_eur", 0),
                "original_filename": original_filename
            }
            # Read gcode from local file
            gcode_content = None
            gcode_path = Path(settings.temp_dir) / "output" / "Metadata" / "plate_1.gcode"
            if gcode_path.exists():
                try:
                    with open(gcode_path, "r") as f:
                        gcode_content = f.read()
                    logger.info(f"Gcode stored in cache, length: {len(gcode_content)}")
                except Exception as e:
                    logger.error(f"Error reading gcode for cache: {e}")

        # Extract filament density from gcode and add to result_data
        filament_density = extract_filament_density(gcode_content)
        if filament_density:
            result_data["filament_density"] = filament_density
            logger.info(f"Extracted filament density: {filament_density} g/cm³")

        # Store export filename if available (from local slicer)
        if result.get("export_filename"):
            result_data["export_filename"] = result["export_filename"]
            logger.info(f"Export file created: {result['export_filename']}")

        # Store in cache with unique ID
        result_id = str(uuid.uuid4())[:8]
        slice_results_cache[result_id] = {
            "data": result_data,
            "gcode": gcode_content,
            "expires": datetime.now() + timedelta(minutes=CACHE_EXPIRY_MINUTES)
        }

        # Also persist to database for durability across restarts
        try:
            from db import SliceResultRepository
            async with get_session() as session:
                await SliceResultRepository.create(
                    session,
                    result_id=result_id,
                    original_filename=original_filename,
                    quality=quality,
                    filament_type=filament_type,
                    result_data=result_data,
                    gcode_content=gcode_content,
                    expires_hours=24
                )
                logger.info(f"Slice result persisted to database: {result_id}")
        except Exception as e:
            logger.error(f"Failed to persist slice result to DB: {e}")

        # Clean up expired cache entries
        now = datetime.now()
        expired = [k for k, v in slice_results_cache.items() if v["expires"] < now]
        for k in expired:
            del slice_results_cache[k]

        # Redirect to result page with ID
        return RedirectResponse(url=f"/result/{result_id}", status_code=303)

    except Exception as e:
        logger.error(f"Slicing error: {e}")
        return f"<html><body><h1>Error</h1><p>{str(e)}</p><a href='/'>Back</a></body></html>"
    finally:
        # Cleanup temp file
        if temp_path.exists():
            temp_path.unlink()


@app.get("/result/{result_id}", response_class=HTMLResponse)
async def get_result(request: Request, result_id: str):
    """Display slice result page by ID (supports page refresh)"""
    from db import SliceResultRepository

    result_data = None
    gcode_content = None

    # First, check in-memory cache
    if result_id in slice_results_cache:
        cached = slice_results_cache[result_id]
        if cached["expires"] >= datetime.now():
            result_data = cached["data"]
            gcode_content = cached.get("gcode")
        else:
            # Expired in memory, remove it
            del slice_results_cache[result_id]

    # If not in memory, try database
    if result_data is None:
        try:
            async with get_session() as session:
                db_result = await SliceResultRepository.get_by_id(session, result_id)
                if db_result:
                    import json
                    result_data = json.loads(db_result.result_data)
                    gcode_content = db_result.gcode_content
                    # Re-populate memory cache
                    slice_results_cache[result_id] = {
                        "data": result_data,
                        "gcode": gcode_content,
                        "expires": db_result.expires_at
                    }
                    logger.info(f"Slice result loaded from database: {result_id}")
        except Exception as e:
            logger.error(f"Error loading slice result from DB: {e}")

    # If still no result, redirect to home
    if result_data is None:
        return templates.TemplateResponse(
            "index.html",
            {"request": request, "json_dict": {}, "error": "Result expired or not found. Please slice again."}
        )

    # Add request and result_id to template data
    template_data = result_data.copy()
    template_data["request"] = request
    template_data["result_id"] = result_id

    # Return with no-cache headers to ensure JavaScript runs after redirect
    response = templates.TemplateResponse("result.html", template_data)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.get("/download-3mf/{result_id}")
async def download_3mf(result_id: str):
    """Download the processed 3MF file by result_id"""
    from fastapi.responses import FileResponse
    from db import SliceResultRepository
    import json

    exports_dir = Path(settings.exports_dir).resolve()

    # Try to get export_filename from database
    try:
        async with get_session() as session:
            slice_result = await SliceResultRepository.get_by_id(session, result_id)
            if slice_result and slice_result.result_data:
                result_data = json.loads(slice_result.result_data)
                export_filename = result_data.get("export_filename")
                if export_filename:
                    export_path = exports_dir / export_filename
                    if export_path.exists():
                        # Use original filename for download
                        download_name = slice_result.original_filename or "model"
                        if not download_name.lower().endswith('.3mf'):
                            download_name = download_name.rsplit(".", 1)[0] + ".3mf"
                        return FileResponse(
                            path=str(export_path),
                            filename=download_name,
                            media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
                        )
    except Exception as e:
        logger.warning(f"Error fetching slice result: {e}")

    # Fallback: check temp directory
    output_path = Path(settings.temp_dir) / "output.3mf"
    if output_path.exists():
        return FileResponse(
            path=str(output_path),
            filename="model.3mf",
            media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
        )

    raise HTTPException(status_code=404, detail="3MF file not found")


@app.get("/api/gcode/{result_id}")
async def get_gcode(result_id: str):
    """Get the sliced gcode file content for preview by result_id"""
    from fastapi.responses import PlainTextResponse
    from db import SliceResultRepository

    gcode_content = None

    # First, check in-memory cache
    if result_id in slice_results_cache:
        cached = slice_results_cache[result_id]
        if cached["expires"] >= datetime.now():
            gcode_content = cached.get("gcode")
        else:
            del slice_results_cache[result_id]

    # If not in memory, try database
    if gcode_content is None:
        try:
            async with get_session() as session:
                gcode_content = await SliceResultRepository.get_gcode(session, result_id)
                if gcode_content:
                    logger.info(f"Gcode loaded from database: {result_id}")
        except Exception as e:
            logger.error(f"Error loading gcode from DB: {e}")

    if not gcode_content:
        raise HTTPException(status_code=404, detail="Gcode not available for this result")

    return PlainTextResponse(gcode_content, media_type="text/plain")


@app.post("/add-to-cart", response_class=HTMLResponse)
async def add_to_cart(
    request: Request,
    color: str = Form(...),
    total_price: str = Form(...),
    filename: str = Form(...),
    material: str = Form(...),
    print_time: str = Form(...),
    filament_used: str = Form(...),
    quality: str = Form(...),
    max_z: str = Form(...),
    material_cost: str = Form(...),
    electricity_cost: str = Form(...),
    maintenance_cost: str = Form(...),
    printer_cost: str = Form(...),
    result_id: str = Form("")
):
    """Add sliced model to cart and redirect to checkout"""
    from db import OrderRepository
    import uuid

    # Convert EUR price to sats using BTCPay Server rate
    try:
        total_eur = float(total_price)
        total_sats = await price_converter.eur_to_sats(total_eur)
    except Exception as e:
        logger.error(f"Price conversion failed: {e}")
        raise HTTPException(500, "Could not get current exchange rate from BTCPay Server")

    # Calculate fee split (5% platform fee)
    platform_fee_sats = int(total_sats * 0.05)
    provider_payout_sats = total_sats - platform_fee_sats

    # Try to get export file path from slice result
    file_path = None
    if result_id:
        from db import SliceResultRepository
        import json
        async with get_session() as session:
            slice_result = await SliceResultRepository.get_by_id(session, result_id)
            if slice_result and slice_result.result_data:
                try:
                    data = json.loads(slice_result.result_data)
                    export_filename = data.get("export_filename")
                    if export_filename:
                        export_path = Path(settings.exports_dir).resolve() / export_filename
                        if export_path.exists():
                            file_path = str(export_path)
                            logger.info(f"Found export file: {file_path}")
                except:
                    pass

    # Create order
    async with get_session() as session:
        order = await OrderRepository.create(session, {
            "order_uuid": str(uuid.uuid4()),
            "filename": filename,
            "original_filename": filename,
            "file_path": file_path,
            "quality": quality,
            "material_type": material,
            "color": color,
            "base_price_sats": total_sats,  # Price before shipping
            "shipping_cost_sats": 0,  # Will be set when provider is selected
            "total_price_sats": total_sats,  # Will be updated with shipping
            "platform_fee_sats": platform_fee_sats,
            "provider_payout_sats": provider_payout_sats,
            "result_id": result_id if result_id else None
        })

        logger.info(f"Order created: {order.order_uuid} - {total_sats} sats")

    # Redirect to checkout/provider selection
    return RedirectResponse(
        url=f"/checkout/{order.order_uuid}",
        status_code=303
    )


@app.get("/checkout/{order_uuid}", response_class=HTMLResponse)
async def checkout_page(request: Request, order_uuid: str):
    """Checkout page with provider selection"""
    from db import OrderRepository, ProviderRepository

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)
        if not order:
            return templates.TemplateResponse("404.html", {"request": request}, status_code=404)

        # Get active providers
        providers = await ProviderRepository.get_active_for_globe(session)

    # Build back URL - to result page if result_id exists, otherwise to home
    back_url = f"/result/{order.result_id}" if order.result_id else "/"

    return templates.TemplateResponse("payment/checkout_select.html", {
        "request": request,
        "order": order,
        "providers": providers,
        "back_url": back_url
    })


@app.post("/checkout/{order_uuid}/select-provider")
async def select_provider(
    request: Request,
    order_uuid: str,
    provider_id: int = Form(...)
):
    """Assign provider to order and proceed to payment"""
    from db import OrderRepository, ProviderRepository

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)
        if not order:
            raise HTTPException(404, "Order not found")

        # Get provider to get shipping cost
        provider = await ProviderRepository.get_by_id(session, provider_id)
        if not provider:
            raise HTTPException(404, "Provider not found")

        # Calculate new total with shipping
        shipping_cost = provider.shipping_cost_sats or 0
        base_price = order.base_price_sats or order.total_price_sats
        new_total = base_price + shipping_cost

        # Recalculate fee split with new total (5% platform fee)
        platform_fee_sats = int(new_total * 0.05)
        provider_payout_sats = new_total - platform_fee_sats

        await OrderRepository.update(session, order_uuid, {
            "provider_id": provider_id,
            "shipping_cost_sats": shipping_cost,
            "total_price_sats": new_total,
            "platform_fee_sats": platform_fee_sats,
            "provider_payout_sats": provider_payout_sats
        })

        logger.info(f"Provider {provider_id} selected for order {order_uuid}, shipping: {shipping_cost} sats, total: {new_total} sats")

    # Redirect to login page (user must sign in before payment)
    return RedirectResponse(
        url=f"/checkout/{order_uuid}/login",
        status_code=303
    )


@app.get("/checkout/{order_uuid}/login", response_class=HTMLResponse)
async def checkout_login_page(request: Request, order_uuid: str):
    """Login page before payment - user must sign in to proceed"""
    from db import OrderRepository, ProviderRepository, UserRepository

    # Check if user is already logged in
    token = request.cookies.get("user_token", "")
    if token:
        try:
            payload = decode_access_token(token)
            if payload and payload.get("type") == "user":
                pubkey = payload.get("sub", "")
                if pubkey:
                    # User is logged in, link order and redirect to payment
                    async with get_session() as session:
                        user = await UserRepository.get_by_pubkey(session, pubkey)
                        if user:
                            order = await OrderRepository.get_by_uuid(session, order_uuid)
                            if order and not order.user_id:
                                await OrderRepository.update(session, order_uuid, {"user_id": user.id})
                                logger.info(f"Order {order_uuid[:8]} linked to user {user.id}")
                    return RedirectResponse(f"/checkout/{order_uuid}/pay", status_code=302)
        except Exception as e:
            logger.debug(f"Token decode error: {e}")

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)
        if not order:
            return templates.TemplateResponse("404.html", {"request": request}, status_code=404)

        # Must have provider selected
        if not order.provider_id:
            return RedirectResponse(f"/checkout/{order_uuid}", status_code=302)

        provider = await ProviderRepository.get_by_id(session, order.provider_id)

    return templates.TemplateResponse("payment/checkout_login.html", {
        "request": request,
        "order": order,
        "provider": provider
    })


@app.get("/checkout/{order_uuid}/pay", response_class=HTMLResponse)
async def payment_page(request: Request, order_uuid: str):
    """Final payment page - requires user login"""
    from db import OrderRepository, ProviderRepository, UserRepository

    # Check if user is logged in
    token = request.cookies.get("user_token", "")
    pubkey = ""
    if token:
        try:
            payload = decode_access_token(token)
            if payload and payload.get("type") == "user":
                pubkey = payload.get("sub", "")
        except:
            pass

    # Redirect to login if not authenticated
    if not pubkey:
        return RedirectResponse(f"/checkout/{order_uuid}/login", status_code=302)

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)
        if not order:
            return templates.TemplateResponse("404.html", {"request": request}, status_code=404)

        # Link order to user if not already linked
        if not order.user_id:
            user = await UserRepository.get_by_pubkey(session, pubkey)
            if user:
                await OrderRepository.update(session, order_uuid, {"user_id": user.id})
                logger.info(f"Order {order_uuid[:8]} linked to user {user.id}")

        provider = None
        if order.provider_id:
            provider = await ProviderRepository.get_by_id(session, order.provider_id)

    # Build back URL - to checkout select page
    back_url = f"/checkout/{order_uuid}"

    return templates.TemplateResponse("payment/checkout.html", {
        "request": request,
        "order": order,
        "provider": decrypt_provider_for_display(provider),
        "back_url": back_url
    })


@app.get("/order/{order_uuid}/status", response_class=HTMLResponse)
async def order_status_page(request: Request, order_uuid: str):
    """Order status page - shows timeline and tracking info"""
    from db import ProviderRepository

    async with get_session() as session:
        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order:
            raise HTTPException(status_code=404, detail="Order not found")

        provider = None
        if order.provider_id:
            provider = await ProviderRepository.get_by_id(session, order.provider_id)

    return templates.TemplateResponse("payment/status.html", {
        "request": request,
        "order": order,
        "provider": decrypt_provider_for_display(provider),
        "payment_status": order.payment_status.value
    })


@app.get("/robots.txt", response_class=Response)
async def robots_txt():
    """Serve robots.txt for search engines"""
    robots_path = os.path.join(os.path.dirname(__file__), "static", "robots.txt")
    with open(robots_path, "r") as f:
        content = f.read()
    return Response(content=content, media_type="text/plain")


@app.get("/sitemap.xml", response_class=Response)
async def sitemap_xml():
    """Serve sitemap.xml for search engines"""
    sitemap_path = os.path.join(os.path.dirname(__file__), "static", "sitemap.xml")
    with open(sitemap_path, "r") as f:
        content = f.read()
    return Response(content=content, media_type="application/xml")


@app.get("/about", response_class=HTMLResponse)
async def about_page(request: Request):
    """About page"""
    return templates.TemplateResponse("about.html", {"request": request})


@app.get("/tos", response_class=HTMLResponse)
async def tos_page(request: Request):
    """Terms of Service page"""
    return templates.TemplateResponse("tos.html", {"request": request})


# Hidden test pages (not linked anywhere)
@app.get("/test/viewer", response_class=HTMLResponse, include_in_schema=False)
async def test_viewer_page(request: Request):
    """3D viewer test page - hidden from navigation"""
    return templates.TemplateResponse("test/viewer.html", {"request": request})


@app.get("/providers", response_class=HTMLResponse)
async def providers_page(request: Request):
    """Provider listing page"""
    from db import ProviderRepository
    from nostr_auth import hex_to_npub
    async with get_session() as session:
        providers_raw = await ProviderRepository.get_active_for_globe(session)

    # Normalize country names and build provider list with normalized data
    providers = []
    for p in providers_raw:
        # Convert hex pubkey to npub for njump links
        npub = None
        if p.nostr_npub:
            npub = p.nostr_npub
        elif p.nostr_pubkey:
            try:
                npub = hex_to_npub(p.nostr_pubkey)
            except Exception:
                npub = None

        providers.append({
            "id": p.id,
            "name": p.name,
            "nostr_picture": p.nostr_picture,
            "logo_url": p.logo_url,
            "nostr_nip05": p.nostr_nip05,
            "nostr_npub": npub,
            "nostr_pubkey": p.nostr_pubkey,
            "nostr_about": p.nostr_about,
            "bio": p.bio,
            "state": p.state,
            "country": normalize_country(p.country),
            "total_orders": p.total_orders,
            "rating": p.rating,
        })

    # Get unique normalized country names
    countries = sorted(set(p["country"] for p in providers if p["country"]))

    return templates.TemplateResponse(
        "providers.html",
        {
            "request": request,
            "providers": providers,
            "provider_count": len(providers),
            "country_count": len(countries),
            "countries": countries
        }
    )


# ============================================
# Provider HTML Routes
# ============================================

@app.get("/provider/register", response_class=HTMLResponse)
async def provider_register_page(request: Request):
    """Provider registration page"""
    return templates.TemplateResponse("provider/register.html", {"request": request})


@app.get("/provider/login", response_class=HTMLResponse)
async def provider_login_page(request: Request):
    """Provider login page"""
    return templates.TemplateResponse("provider/login.html", {"request": request})


@app.get("/provider/auth/challenge")
async def provider_auth_challenge(request: Request):
    """Get challenge for Nostr provider auth"""
    from db import AuthChallengeRepository

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)

    async with get_session() as session:
        challenge = await AuthChallengeRepository.create(
            session, client_ip=client_ip, expires_in=300
        )

        return {
            "challenge": challenge.challenge,
            "expires_in": 300
        }


@app.post("/provider/auth/verify")
async def provider_auth_verify(request: Request):
    """Verify Nostr signed event for provider auth"""
    from db import AuthChallengeRepository, ProviderRepository
    from security import create_access_token
    from datetime import timedelta
    import hashlib
    import json

    client_ip = request.headers.get("X-Forwarded-For", request.client.host)
    event = await request.json()

    if not event:
        return JSONResponse({"success": False, "error": "No event provided"}, status_code=400)

    # Extract challenge from tags
    challenge = None
    for tag in event.get("tags", []):
        if len(tag) >= 2 and tag[0] == "challenge":
            challenge = tag[1]
            break

    if not challenge:
        return JSONResponse({"success": False, "error": "No challenge in event"}, status_code=400)

    pubkey = event.get("pubkey", "")

    async with get_session() as session:
        # Verify challenge
        if not await AuthChallengeRepository.verify_and_consume(session, challenge, client_ip):
            return JSONResponse({"success": False, "error": "Invalid or expired challenge"}, status_code=400)

        # Verify event ID (basic verification)
        try:
            serialized = json.dumps([
                0,
                pubkey,
                event.get("created_at"),
                event.get("kind"),
                event.get("tags", []),
                event.get("content", "")
            ], separators=(",", ":"), ensure_ascii=False)
            computed_id = hashlib.sha256(serialized.encode()).hexdigest()

            if computed_id != event.get("id"):
                return JSONResponse({"success": False, "error": "Invalid event ID"}, status_code=400)
        except Exception as e:
            logger.error(f"Event verification error: {e}")
            return JSONResponse({"success": False, "error": "Event verification failed"}, status_code=400)

        # Check if provider exists
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)

        if provider:
            # Existing provider - create token and redirect to dashboard
            token = create_access_token(
                {"sub": pubkey, "type": "provider", "provider_id": provider.id},
                expires_delta=timedelta(hours=24)
            )
            return {
                "success": True,
                "redirect": "/provider/dashboard",
                "token": token,
                "provider": {
                    "id": provider.id,
                    "name": provider.name,
                    "status": provider.status.value,
                    "picture": provider.nostr_picture or provider.logo_url,
                    "pubkey": pubkey
                }
            }
        else:
            # New provider - create temporary token for registration
            token = create_access_token(
                {"sub": pubkey, "type": "new_provider"},
                expires_delta=timedelta(hours=1)
            )
            return {
                "success": True,
                "redirect": f"/provider/register/complete?pubkey={pubkey}",
                "token": token,
                "new_provider": True
            }


@app.get("/provider/register/complete", response_class=HTMLResponse)
async def provider_complete_registration(request: Request, pubkey: str = ""):
    """Complete provider registration after Nostr auth"""
    if not pubkey:
        return RedirectResponse(url="/provider/register", status_code=303)

    # Show shortened pubkey (full npub conversion would need bech32 library)
    npub = f"{pubkey[:8]}...{pubkey[-8:]}"

    return templates.TemplateResponse(
        "provider/complete_registration.html",
        {"request": request, "pubkey": pubkey, "npub": npub}
    )


@app.get("/provider/dashboard", response_class=HTMLResponse)
async def provider_dashboard(request: Request):
    """Provider dashboard page"""
    from db import ProviderRepository, OrderRepository

    # For now, get provider from query param or show login prompt
    # In a full implementation, we'd use session/cookie auth
    pubkey = request.query_params.get("pubkey", "")

    if not pubkey:
        # Try to get from Authorization header (for API clients)
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            try:
                token = auth_header[7:]
                payload = decode_access_token(token)
                if payload:
                    pubkey = payload.get("sub", "")
            except:
                pass

    # If still no pubkey, show a simple prompt
    if not pubkey:
        return templates.TemplateResponse(
            "provider/login.html",
            {"request": request, "error": "Please log in to access your dashboard"}
        )

    async with get_session() as session:
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)

        if not provider:
            return templates.TemplateResponse(
                "provider/login.html",
                {"request": request, "error": "Provider not found. Please register first."}
            )

        # Check if approved
        if provider.status.value == "pending":
            return templates.TemplateResponse(
                "provider/login.html",
                {"request": request, "error": "Your account is pending approval. Please check back later."}
            )

        # Get recent orders
        orders = await OrderRepository.get_by_provider(session, provider.id, limit=10)

        # Convert pubkey to npub for display
        try:
            import bech32
            data = bytes.fromhex(pubkey)
            npub = bech32.bech32_encode("npub", bech32.convertbits(data, 8, 5))
        except:
            npub = pubkey

        # Wrap provider to decrypt sensitive fields for display
        display_provider = decrypt_provider_for_display(provider)

        return templates.TemplateResponse(
            "provider/dashboard.html",
            {
                "request": request,
                "provider": display_provider,
                "npub": npub,
                "orders": orders,
                "pending_orders": [o for o in orders if o.order_status.value in ("new", "assigned")],
                "active_orders": [o for o in orders if o.order_status.value == "printing"],
                "materials": provider.materials if hasattr(provider, 'materials') else [],
                "stats": {
                    "total_orders": provider.total_orders,
                    "rating": provider.rating,
                    "pending_orders": len([o for o in orders if o.order_status.value in ("new", "assigned")]),
                }
            }
        )


@app.get("/provider/orders", response_class=HTMLResponse)
async def provider_orders_page(request: Request, status: Optional[str] = None):
    """Provider orders list page"""
    from db import ProviderRepository, OrderRepository

    pubkey = request.query_params.get("pubkey", "")

    if not pubkey:
        return templates.TemplateResponse(
            "provider/login.html",
            {"request": request, "error": "Please log in to view your orders"}
        )

    async with get_session() as session:
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)

        if not provider:
            return templates.TemplateResponse(
                "provider/login.html",
                {"request": request, "error": "Provider not found. Please register first."}
            )

        orders = await OrderRepository.get_by_provider(session, provider.id, limit=100)

        # Filter by status if provided
        if status:
            orders = [o for o in orders if o.order_status.value == status]

        return templates.TemplateResponse(
            "provider/orders.html",
            {
                "request": request,
                "provider": decrypt_provider_for_display(provider),
                "orders": orders,
                "status_filter": status
            }
        )


@app.get("/provider/orders/{order_uuid}", response_class=HTMLResponse)
async def provider_order_detail_page(request: Request, order_uuid: str):
    """Provider order detail page"""
    from db import ProviderRepository, OrderRepository
    from db.encryption import decrypt

    pubkey = request.query_params.get("pubkey", "")

    if not pubkey:
        return templates.TemplateResponse(
            "provider/login.html",
            {"request": request, "error": "Please log in to view order details"}
        )

    async with get_session() as session:
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)

        if not provider:
            return templates.TemplateResponse(
                "provider/login.html",
                {"request": request, "error": "Provider not found"}
            )

        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order or order.provider_id != provider.id:
            return templates.TemplateResponse(
                "provider/orders.html",
                {"request": request, "provider": decrypt_provider_for_display(provider), "orders": [], "error": "Order not found"}
            )

        # Wrapper to decrypt sensitive order data for provider display
        class DecryptedOrderForProvider:
            def __init__(self, original):
                self._original = original

            def __getattr__(self, name):
                value = getattr(self._original, name)
                # Decrypt encrypted fields
                if name in ('customer_email', 'customer_nostr_pubkey', 'shipping_name', 'shipping_street', 'shipping_city', 'shipping_postal_code', 'shipping_country') and value:
                    try:
                        return decrypt(value)
                    except:
                        return value
                if hasattr(value, 'value'):  # Enum
                    return type('EnumWrapper', (), {'value': value.value})()
                return value

            @property
            def order_status(self):
                status = self._original.order_status
                return type('EnumWrapper', (), {'value': status.value})()

            @property
            def payment_status(self):
                status = self._original.payment_status
                return type('EnumWrapper', (), {'value': status.value})()

            @property
            def shipping_address(self):
                """Combine decrypted shipping fields into address string"""
                parts = []
                if self._original.shipping_name:
                    try:
                        parts.append(decrypt(self._original.shipping_name))
                    except:
                        pass
                if self._original.shipping_street:
                    try:
                        parts.append(decrypt(self._original.shipping_street))
                    except:
                        pass
                city_parts = []
                if self._original.shipping_postal_code:
                    try:
                        city_parts.append(decrypt(self._original.shipping_postal_code))
                    except:
                        pass
                if self._original.shipping_city:
                    try:
                        city_parts.append(decrypt(self._original.shipping_city))
                    except:
                        pass
                if city_parts:
                    parts.append(" ".join(city_parts))
                if self._original.shipping_country:
                    try:
                        parts.append(decrypt(self._original.shipping_country))
                    except:
                        parts.append(self._original.shipping_country)
                return "\n".join(parts) if parts else None

        return templates.TemplateResponse(
            "provider/order_detail.html",
            {
                "request": request,
                "provider": decrypt_provider_for_display(provider),
                "order": DecryptedOrderForProvider(order)
            }
        )


@app.get("/provider/orders/{order_uuid}/download")
async def provider_download_file(request: Request, order_uuid: str):
    """Download 3MF file - pubkey authenticated for provider dashboard"""
    from db import ProviderRepository, OrderRepository, SliceResultRepository
    from fastapi.responses import FileResponse, PlainTextResponse
    from pathlib import Path
    import glob
    import json

    pubkey = request.query_params.get("pubkey", "")

    if not pubkey:
        raise HTTPException(401, "Authentication required")

    async with get_session() as session:
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)
        if not provider:
            raise HTTPException(401, "Provider not found")

        order = await OrderRepository.get_by_uuid(session, order_uuid)
        if not order:
            raise HTTPException(404, "Order not found")

        if order.provider_id != provider.id:
            raise HTTPException(403, "Order not assigned to you")

        download_name = order.original_filename or order.filename or "model"

        # Order ID prefix for filenames
        order_prefix = f"#{order.order_uuid[:8]}_"

        # 1. Check order.file_path first (exported 3MF)
        if order.file_path:
            file_path = Path(order.file_path)
            if file_path.exists():
                # If it's a 3MF file, use proper filename and MIME type
                if file_path.suffix.lower() == '.3mf':
                    threemf_name = f"{order_prefix}{Path(download_name).stem}.3mf"
                    return FileResponse(
                        path=file_path,
                        filename=threemf_name,
                        media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
                    )
                return FileResponse(
                    path=file_path,
                    filename=f"{order_prefix}{download_name}",
                    media_type="application/octet-stream"
                )

        # 2. Try to find exported 3MF based on result_id
        if order.result_id:
            slice_result = await SliceResultRepository.get_by_id(session, order.result_id)
            if slice_result:
                # Try to find export file by pattern
                result_data = json.loads(slice_result.result_data) if slice_result.result_data else {}

                # Check if export_filename is in result_data
                export_filename = result_data.get("export_filename")
                exports_dir_abs = Path(settings.exports_dir).resolve()
                if export_filename:
                    export_path = exports_dir_abs / export_filename
                    if export_path.exists():
                        # Return 3MF with proper filename
                        threemf_name = f"{order_prefix}{Path(download_name).stem}.3mf"
                        return FileResponse(
                            path=export_path,
                            filename=threemf_name,
                            media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
                        )

                # Try to find by wildcard pattern in exports dir
                base_name = Path(download_name).stem
                pattern = f"*{base_name}*.3mf"
                matches = list(exports_dir_abs.glob(pattern))
                if matches:
                    return FileResponse(
                        path=matches[0],
                        filename=f"{order_prefix}{base_name}.3mf",
                        media_type="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"
                    )

                # 3. Fallback: Return gcode if 3MF not found
                if slice_result.gcode_content:
                    gcode_name = f"{order_prefix}{base_name}.gcode"
                    return PlainTextResponse(
                        content=slice_result.gcode_content,
                        media_type="text/plain",
                        headers={"Content-Disposition": f'attachment; filename="{gcode_name}"'}
                    )

        # 4. Try temp/exports directories with filename (use absolute paths)
        for dir_path in [settings.exports_dir, settings.temp_dir]:
            if order.filename:
                file_path = Path(dir_path).resolve() / order.filename
                if file_path.exists():
                    return FileResponse(
                        path=file_path,
                        filename=f"{order_prefix}{download_name}",
                        media_type="application/octet-stream"
                    )

        raise HTTPException(404, "File not found. The exported 3MF may have been cleaned up. Please contact support.")


@app.get("/provider/earnings", response_class=HTMLResponse)
async def provider_earnings_page(request: Request):
    """Provider earnings page"""
    from db import ProviderRepository, OrderRepository, PaymentStatusEnum

    pubkey = request.query_params.get("pubkey", "")

    if not pubkey:
        return templates.TemplateResponse(
            "provider/login.html",
            {"request": request, "error": "Please log in to view earnings"}
        )

    async with get_session() as session:
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)

        if not provider:
            return templates.TemplateResponse(
                "provider/login.html",
                {"request": request, "error": "Provider not found"}
            )

        orders = await OrderRepository.get_by_provider(session, provider.id, limit=1000)
        paid_orders = [o for o in orders if o.payment_status == PaymentStatusEnum.PAID]
        total_earned = sum(o.provider_payout_sats or 0 for o in paid_orders)

        return templates.TemplateResponse(
            "provider/earnings.html",
            {
                "request": request,
                "provider": decrypt_provider_for_display(provider),
                "paid_orders": paid_orders,
                "total_earned_sats": total_earned,
                "total_orders": len(paid_orders)
            }
        )


@app.get("/provider/api-keys", response_class=HTMLResponse)
async def provider_api_keys_page(request: Request):
    """Provider API keys page"""
    from db import ProviderRepository, APIKeyRepository

    pubkey = request.query_params.get("pubkey", "")

    if not pubkey:
        return templates.TemplateResponse(
            "provider/login.html",
            {"request": request, "error": "Please log in to manage API keys"}
        )

    async with get_session() as session:
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)

        if not provider:
            return templates.TemplateResponse(
                "provider/login.html",
                {"request": request, "error": "Provider not found"}
            )

        api_keys = await APIKeyRepository.get_by_provider(session, provider.id)

        return templates.TemplateResponse(
            "provider/api_keys.html",
            {
                "request": request,
                "provider": decrypt_provider_for_display(provider),
                "api_keys": api_keys
            }
        )


@app.post("/provider/api-keys/generate", response_class=HTMLResponse)
async def provider_generate_api_key(request: Request):
    """Generate new API key"""
    from db import ProviderRepository, APIKeyRepository

    form = await request.form()
    pubkey = request.query_params.get("pubkey", "")
    name = form.get("name", "")

    if not pubkey:
        return RedirectResponse("/provider/login", status_code=302)

    async with get_session() as session:
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)

        if not provider:
            return RedirectResponse("/provider/login", status_code=302)

        key_data = await APIKeyRepository.create(session, provider.id, name or None)

        return templates.TemplateResponse(
            "provider/api_key_created.html",
            {
                "request": request,
                "provider": decrypt_provider_for_display(provider),
                "api_key": key_data["api_key"],
                "api_secret": key_data["api_secret"]
            }
        )


@app.post("/provider/api-keys/{key_id}/revoke", response_class=HTMLResponse)
async def provider_revoke_api_key(request: Request, key_id: int):
    """Revoke API key"""
    from db import ProviderRepository, APIKeyRepository

    pubkey = request.query_params.get("pubkey", "")

    if not pubkey:
        return RedirectResponse("/provider/login", status_code=302)

    async with get_session() as session:
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)

        if not provider:
            return RedirectResponse("/provider/login", status_code=302)

        await APIKeyRepository.revoke_by_id(session, key_id, provider.id)

        return RedirectResponse(f"/provider/api-keys?pubkey={pubkey}", status_code=302)


@app.get("/provider/profile", response_class=HTMLResponse)
async def provider_profile_page(request: Request):
    """Provider profile edit page"""
    from db import ProviderRepository

    pubkey = request.query_params.get("pubkey", "")

    if not pubkey:
        return templates.TemplateResponse(
            "provider/login.html",
            {"request": request, "error": "Please log in to access your profile"}
        )

    async with get_session() as session:
        provider = await ProviderRepository.get_by_pubkey(session, pubkey)

        if not provider:
            return templates.TemplateResponse(
                "provider/login.html",
                {"request": request, "error": "Provider not found. Please register first."}
            )

        # Convert pubkey to npub for display
        try:
            import bech32
            data = bytes.fromhex(pubkey)
            npub = bech32.bech32_encode("npub", bech32.convertbits(data, 8, 5))
        except:
            npub = pubkey

        return templates.TemplateResponse(
            "provider/profile.html",
            {
                "request": request,
                "provider": decrypt_provider_for_display(provider),
                "npub": npub,
                "pubkey": pubkey
            }
        )


@app.post("/provider/profile/update")
async def provider_profile_update(request: Request):
    """Update provider profile (lightning address)"""
    from db import ProviderRepository
    from db.encryption import encrypt

    try:
        data = await request.json()
        pubkey = data.get("pubkey", "")
        lightning_address = data.get("lightning_address", "")

        if not pubkey:
            return JSONResponse({"success": False, "error": "Missing pubkey"}, status_code=400)

        if not lightning_address:
            return JSONResponse({"success": False, "error": "Lightning address is required"}, status_code=400)

        async with get_session() as session:
            provider = await ProviderRepository.get_by_pubkey(session, pubkey)

            if not provider:
                return JSONResponse({"success": False, "error": "Provider not found"}, status_code=404)

            # Update lightning address (encrypted for storage)
            await ProviderRepository.update(session, provider.id, {"lightning_address": encrypt(lightning_address)})
            await session.commit()

            logger.info(f"Provider {pubkey[:8]} profile updated")

            return JSONResponse({"success": True, "message": "Profile updated"})

    except Exception as e:
        logger.error(f"Error updating provider profile: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


@app.post("/provider/settings/update")
async def provider_settings_update(request: Request):
    """Update provider settings (materials, shipping cost)"""
    from db import ProviderRepository

    try:
        data = await request.json()
        pubkey = data.get("pubkey", "")
        materials = data.get("materials", [])
        shipping_cost_sats = data.get("shipping_cost_sats", 0)

        if not pubkey:
            return JSONResponse({"success": False, "error": "Missing pubkey"}, status_code=400)

        async with get_session() as session:
            provider = await ProviderRepository.get_by_pubkey(session, pubkey)

            if not provider:
                return JSONResponse({"success": False, "error": "Provider not found"}, status_code=404)

            # Update shipping cost
            await ProviderRepository.update(session, provider.id, {"shipping_cost_sats": shipping_cost_sats})

            # Update materials - delete existing and add new ones
            # First delete all existing materials for this provider
            from db.models import ProviderMaterial
            from sqlalchemy import delete
            await session.execute(
                delete(ProviderMaterial).where(ProviderMaterial.provider_id == provider.id)
            )

            # Add new materials
            for material_type in materials:
                new_material = ProviderMaterial(
                    provider_id=provider.id,
                    material_type=material_type
                )
                session.add(new_material)

            await session.commit()

            logger.info(f"Provider {pubkey[:8]} settings updated: materials={materials}, shipping={shipping_cost_sats}")

            return JSONResponse({"success": True, "message": "Settings saved"})

    except Exception as e:
        logger.error(f"Error updating provider settings: {e}")
        return JSONResponse({"success": False, "error": str(e)}, status_code=500)


# ============================================
# User Dashboard Pages
# ============================================

@app.get("/user/login", response_class=HTMLResponse)
async def user_login_page(request: Request):
    """User login page"""
    return templates.TemplateResponse("user/login.html", {"request": request})


@app.get("/user/dashboard", response_class=HTMLResponse)
async def user_dashboard(request: Request):
    """User dashboard page"""
    from db import UserRepository

    # Get token from cookie or query param
    token = request.cookies.get("user_token", "")
    pubkey = ""

    if token:
        try:
            payload = decode_access_token(token)
            if payload and payload.get("type") == "user":
                pubkey = payload.get("sub", "")
        except:
            pass

    if not pubkey:
        return RedirectResponse("/user/login", status_code=302)

    async with get_session() as session:
        user = await UserRepository.get_by_pubkey(session, pubkey)

        if not user:
            return RedirectResponse("/user/login", status_code=302)

        # Get orders
        orders = await UserRepository.get_orders(session, user.id, limit=10)

        # Calculate stats
        active_orders = [o for o in orders if o.order_status.value in ("new", "assigned", "printing")]
        completed_orders = [o for o in orders if o.order_status.value in ("shipped", "delivered")]

        return templates.TemplateResponse(
            "user/dashboard.html",
            {
                "request": request,
                "user": user,
                "recent_orders": orders[:5],
                "stats": {
                    "total_orders": len(orders),
                    "active_orders": len(active_orders),
                    "completed_orders": len(completed_orders)
                }
            }
        )


@app.get("/user/orders", response_class=HTMLResponse)
async def user_orders_page(request: Request, status: Optional[str] = None):
    """User orders list page"""
    from db import UserRepository

    token = request.cookies.get("user_token", "")
    pubkey = ""

    if token:
        try:
            payload = decode_access_token(token)
            if payload and payload.get("type") == "user":
                pubkey = payload.get("sub", "")
        except:
            pass

    if not pubkey:
        return RedirectResponse("/user/login", status_code=302)

    async with get_session() as session:
        user = await UserRepository.get_by_pubkey(session, pubkey)

        if not user:
            return RedirectResponse("/user/login", status_code=302)

        orders = await UserRepository.get_orders(session, user.id, limit=100)

        # Filter by status if provided
        if status:
            orders = [o for o in orders if o.order_status.value == status]

        return templates.TemplateResponse(
            "user/orders.html",
            {
                "request": request,
                "user": user,
                "orders": orders,
                "status_filter": status
            }
        )


@app.get("/user/orders/{order_uuid}", response_class=HTMLResponse)
async def user_order_detail_page(request: Request, order_uuid: str):
    """User order detail page"""
    from db import UserRepository, OrderRepository
    from db.encryption import decrypt

    token = request.cookies.get("user_token", "")
    pubkey = ""

    if token:
        try:
            payload = decode_access_token(token)
            if payload and payload.get("type") == "user":
                pubkey = payload.get("sub", "")
        except:
            pass

    if not pubkey:
        return RedirectResponse("/user/login", status_code=302)

    async with get_session() as session:
        user = await UserRepository.get_by_pubkey(session, pubkey)

        if not user:
            return RedirectResponse("/user/login", status_code=302)

        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order or order.user_id != user.id:
            return RedirectResponse("/user/orders", status_code=302)

        # Create a wrapper to decrypt shipping info
        class DecryptedOrder:
            def __init__(self, original):
                self._original = original

            def __getattr__(self, name):
                value = getattr(self._original, name)
                if name in ('shipping_name', 'shipping_street', 'shipping_city', 'shipping_postal_code', 'shipping_country') and value:
                    try:
                        return decrypt(value)
                    except:
                        return value
                if hasattr(value, 'value'):  # Enum
                    return type('EnumWrapper', (), {'value': value.value})()
                return value

            @property
            def provider(self):
                return self._original.provider

            @property
            def order_status(self):
                status = self._original.order_status
                return type('EnumWrapper', (), {'value': status.value})()

            @property
            def payment_status(self):
                status = self._original.payment_status
                return type('EnumWrapper', (), {'value': status.value})()

        return templates.TemplateResponse(
            "user/order_detail.html",
            {
                "request": request,
                "user": user,
                "order": DecryptedOrder(order)
            }
        )


@app.get("/user/orders/{order_uuid}/select-provider", response_class=HTMLResponse)
async def user_select_provider_page(request: Request, order_uuid: str):
    """Provider selection page for order reassignment"""
    from db import UserRepository, OrderRepository, ProviderRepository, OrderStatusEnum, PaymentStatusEnum
    from db.encryption import decrypt

    token = request.cookies.get("user_token", "")
    pubkey = ""

    if token:
        try:
            payload = decode_access_token(token)
            if payload and payload.get("type") == "user":
                pubkey = payload.get("sub", "")
        except:
            pass

    if not pubkey:
        return RedirectResponse("/user/login", status_code=302)

    async with get_session() as session:
        user = await UserRepository.get_by_pubkey(session, pubkey)

        if not user:
            return RedirectResponse("/user/login", status_code=302)

        order = await OrderRepository.get_by_uuid(session, order_uuid)

        if not order or order.user_id != user.id:
            return RedirectResponse("/user/orders", status_code=302)

        # Only allow selection for paid orders without a provider
        if order.payment_status != PaymentStatusEnum.PAID or order.order_status != OrderStatusEnum.NEW:
            return RedirectResponse(f"/user/orders/{order_uuid}", status_code=302)

        # Get available providers
        providers = await ProviderRepository.get_active_for_globe(session)

        # Calculate original shipping cost
        original_shipping = order.shipping_cost_sats or 0

        return templates.TemplateResponse(
            "user/select_provider.html",
            {
                "request": request,
                "user": user,
                "order": order,
                "providers": providers,
                "original_shipping": original_shipping
            }
        )


@app.get("/user/profile", response_class=HTMLResponse)
async def user_profile_page(request: Request):
    """User profile page"""
    from db import UserRepository
    from db.encryption import decrypt

    token = request.cookies.get("user_token", "")
    pubkey = ""

    if token:
        try:
            payload = decode_access_token(token)
            if payload and payload.get("type") == "user":
                pubkey = payload.get("sub", "")
        except:
            pass

    if not pubkey:
        return RedirectResponse("/user/login", status_code=302)

    async with get_session() as session:
        user = await UserRepository.get_by_pubkey(session, pubkey)

        if not user:
            return RedirectResponse("/user/login", status_code=302)

        # Create wrapper to decrypt lightning address
        class DecryptedUser:
            def __init__(self, original):
                self._original = original

            def __getattr__(self, name):
                value = getattr(self._original, name)
                if name == 'lightning_address' and value:
                    return decrypt(value)
                return value

        return templates.TemplateResponse(
            "user/profile.html",
            {
                "request": request,
                "user": DecryptedUser(user)
            }
        )


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    return {"status": "ok", "version": settings.app_version}


@app.get("/.well-known/nostr.json")
async def nostr_nip05():
    """NIP-05 identifier endpoint for Nostr verification"""
    from fastapi.responses import FileResponse
    import os

    nostr_json_path = os.path.join(
        os.path.dirname(__file__),
        "static", ".well-known", "nostr.json"
    )

    if os.path.exists(nostr_json_path):
        return FileResponse(
            nostr_json_path,
            media_type="application/json",
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "max-age=3600"
            }
        )
    return {"names": {}}


@app.get("/api/status")
async def api_status():
    """API status with system info"""
    return {
        "status": "ok",
        "version": settings.app_version,
        "debug": settings.debug,
        "features": {
            "nostr_auth": True,
            "lightning_payments": True,
            "btcpay_integration": bool(settings.btcpay_api_key),
            "3d_slicing": True
        }
    }


@app.get("/api/geocode")
async def geocode_proxy(q: str):
    """Proxy for Nominatim geocoding API to avoid CORS issues"""
    import httpx

    if len(q) < 3:
        return []

    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://nominatim.openstreetmap.org/search",
                params={
                    "format": "json",
                    "q": q,
                    "limit": 5,
                    "addressdetails": 1
                },
                headers={
                    "User-Agent": "POD21-3DPrintMarketplace/1.0 (contact@pod21.org)"
                },
                timeout=10.0
            )
            response.raise_for_status()
            return response.json()
    except Exception as e:
        logger.error(f"Geocoding error: {e}")
        return []


# ============================================
# Error Handlers
# ============================================

@app.exception_handler(404)
async def not_found_handler(request: Request, exc):
    """Custom 404 handler"""
    if request.url.path.startswith("/api/"):
        return JSONResponse(
            status_code=404,
            content={"error": "Not found", "path": request.url.path}
        )
    try:
        return templates.TemplateResponse(
            "404.html",
            {"request": request},
            status_code=404
        )
    except Exception:
        return JSONResponse(status_code=404, content={"error": "Not found"})


@app.exception_handler(500)
async def server_error_handler(request: Request, exc):
    """Custom 500 handler"""
    logger.error(f"Server error: {exc}")
    return JSONResponse(
        status_code=500,
        content={"error": "Internal server error"}
    )


# ============================================
# Static Files Mount (MUST be last!)
# ============================================
# Mount static files at the very end so it doesn't shadow other routes
app.mount("/static", StaticFiles(directory=static_dir), name="static")


# ============================================
# Development Server
# ============================================

if __name__ == "__main__":
    import uvicorn

    logger.info("=" * 50)
    logger.info("POD21 - Bitcoin 3D Printing Marketplace")
    logger.info("=" * 50)
    logger.info(f"Version: {settings.app_version}")
    logger.info(f"Debug: {settings.debug}")
    logger.info(f"Database: {settings.database_url}")
    logger.info(f"BTCPay: {settings.btcpay_url}")
    logger.info("=" * 50)

    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=8080,
        reload=settings.debug,
        log_level="debug" if settings.debug else "info",
        access_log=True
    )
