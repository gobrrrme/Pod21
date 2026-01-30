"""
POD21 Slicer Service - Standalone HTTP Service
Handles OrcaSlicer operations via REST API
"""
import asyncio
import subprocess
import os
import re
import json
import shutil
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, Any
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import logging
import tempfile

from fastapi import FastAPI, File, UploadFile, Form, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="POD21 Slicer Service", version="1.0.0")

# Config
TEMP_DIR = Path("/tmp/slicer")
FILES_DIR = Path("/app/files")
MAX_CONCURRENT = int(os.getenv("MAX_CONCURRENT_SLICING", "3"))
SLICING_TIMEOUT = int(os.getenv("SLICING_TIMEOUT", "600"))

# Thread pool for blocking slicing operations
_executor = ThreadPoolExecutor(max_workers=MAX_CONCURRENT)

TEMP_DIR.mkdir(exist_ok=True)


@app.get("/health")
async def health():
    """Health check endpoint"""
    return {"status": "healthy", "service": "slicer"}


@app.post("/slice")
async def slice_file(
    file: UploadFile = File(...),
    quality: str = Form(...),
    filament_type: str = Form(...)
):
    """
    Slice a 3D file and return the results.
    Returns JSON with slicing info and gcode.
    """
    # Create temp directory for this job
    job_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    job_dir = TEMP_DIR / job_id
    job_dir.mkdir(exist_ok=True)

    try:
        # Save uploaded file
        original_filename = file.filename
        input_path = job_dir / original_filename

        with open(input_path, "wb") as f:
            content = await file.read()
            f.write(content)

        logger.info(f"Processing file: {original_filename}, quality={quality}, filament={filament_type}")

        # Run slicing in thread pool
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            _executor,
            _slice_sync,
            str(input_path),
            quality,
            filament_type,
            original_filename,
            str(job_dir)
        )

        if not result.get("success"):
            raise HTTPException(status_code=400, detail=result.get("error", "Slicing failed"))

        return result

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Slicing error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        # Cleanup job directory after 1 hour (let it linger for gcode retrieval)
        asyncio.create_task(_cleanup_after_delay(job_dir, 3600))


@app.get("/gcode/{job_id}")
async def get_gcode(job_id: str):
    """Get gcode file for a slicing job"""
    gcode_path = TEMP_DIR / job_id / "gcode.txt"

    if not gcode_path.exists():
        raise HTTPException(status_code=404, detail="Gcode not found")

    return FileResponse(gcode_path, media_type="text/plain")


@app.get("/3mf/{job_id}")
async def get_3mf(job_id: str):
    """Get processed 3MF file for a slicing job"""
    # Find the 3mf file in job directory
    job_dir = TEMP_DIR / job_id

    for f in job_dir.glob("*.3mf"):
        return FileResponse(f, media_type="application/octet-stream", filename=f.name)

    raise HTTPException(status_code=404, detail="3MF not found")


async def _cleanup_after_delay(path: Path, delay_seconds: int):
    """Cleanup directory after delay"""
    await asyncio.sleep(delay_seconds)
    try:
        if path.exists():
            shutil.rmtree(path)
            logger.info(f"Cleaned up: {path}")
    except Exception as e:
        logger.warning(f"Cleanup failed: {e}")


def _slice_sync(
    input_file: str,
    quality: str,
    filament_type: str,
    original_filename: str,
    job_dir: str
) -> Dict[str, Any]:
    """Synchronous slicing operation"""
    try:
        # Run OrcaSlicer
        success, output_3mf = _run_orcaslicer(input_file, quality, filament_type, original_filename, job_dir)

        if not success:
            return {"success": False, "error": "Slicing failed"}

        # Parse results
        result = _parse_slicing_results(output_3mf, quality, filament_type, original_filename, job_dir)

        return result

    except Exception as e:
        logger.error(f"Slicing error: {e}")
        return {"success": False, "error": str(e)}


def _run_orcaslicer(
    input_file: str,
    quality: str,
    filament_type: str,
    original_filename: str,
    job_dir: str
) -> tuple:
    """Run OrcaSlicer CLI - matching original working implementation"""

    # Use /app as working directory (like original code used app_dir)
    app_dir = "/app"

    # Relative paths from /app (like original)
    if filament_type == "PLA":
        filament_file = "files/filament/Bambu PLA Basic @BBL X1C.json"
    else:
        filament_file = "files/filament/Bambu PETG Basic @BBL X1C.json"

    # Find quality profile
    process_dir = Path(app_dir) / "files/process"
    process_file = None

    for file in process_dir.rglob("*.json"):
        name = file.stem
        clean_name = name.split("@")[0].strip() if "@" in name else name.strip()
        if clean_name == quality:
            # Use relative path from app_dir
            process_file = str(file.relative_to(app_dir))
            logger.info(f"Found matching profile: {process_file}")
            break

    if not process_file:
        logger.error(f"Quality profile not found: {quality}")
        return False, None

    machine_file = "files/printers/Bambu Lab P1S 0.4 nozzle.json"

    # Export filename
    safe_name = re.sub(r"[^\w\.-]", "_", original_filename)
    export_base = os.path.splitext(safe_name)[0]
    export_filename = f"{export_base}_processed.3mf"

    # Copy input file to temp dir relative to app_dir
    temp_dir = Path(app_dir) / "temp"
    temp_dir.mkdir(exist_ok=True)

    # Copy input to temp with original filename
    input_filename = os.path.basename(input_file)
    temp_input = temp_dir / input_filename
    shutil.copy(input_file, temp_input)

    # Relative paths for OrcaSlicer (like original)
    relative_input = f"./temp/{input_filename}"
    relative_output = f"./temp/{export_filename}"

    arrange = "1"
    orient = "1"

    while True:
        cmd = [
            "/usr/local/bin/orca-slicer",
            # 1. Load settings first
            "--load-settings", f"{machine_file};{process_file}",
            "--load-filaments", filament_file,
            # 2. Behavior flags (modifiers for arrange/orient)
            "--allow-rotations",
            "--allow-multicolor-oneplate",
            "--allow-newer-file",
            "--ensure-on-bed",
            # 3. Transformations (try = format)
            f"--orient={orient}",
            f"--arrange={arrange}",
            # 4. Output options
            "--export-slicedata", "./temp",
            "--export-3mf", relative_output,
            # 5. Slicing
            "--slice", "0",
            # 6. Other flags
            "--debug", "4",
            "--no-check",
            # 7. Input file last
            relative_input
        ]

        logger.info(f"Running OrcaSlicer with arrange={arrange}, orient={orient}")
        logger.info(f"Command: {' '.join(cmd)}")
        logger.info(f"Working directory: {app_dir}")

        try:
            result = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=app_dir,
                timeout=SLICING_TIMEOUT
            )

            # Log output for debugging
            if result.stdout:
                logger.info(f"stdout: {result.stdout[:5000]}")
            if result.stderr:
                logger.info(f"stderr: {result.stderr[:2000]}")

            output_3mf = temp_dir / export_filename
            if result.returncode == 0 and output_3mf.exists():
                logger.info(f"Slicing successful: {export_filename}")
                # Copy result to job_dir for consistency
                final_output = Path(job_dir) / export_filename
                shutil.copy(output_3mf, final_output)
                # Also copy slicedata
                slice_info = temp_dir / "Metadata" / "slice_info.config"
                if slice_info.exists():
                    dest_metadata = Path(job_dir) / "Metadata"
                    dest_metadata.mkdir(exist_ok=True)
                    shutil.copy(slice_info, dest_metadata / "slice_info.config")
                gcode_file = temp_dir / "Metadata" / "plate_1.gcode"
                if gcode_file.exists():
                    shutil.copy(gcode_file, dest_metadata / "plate_1.gcode")
                return True, str(final_output)

        except subprocess.TimeoutExpired:
            logger.error("OrcaSlicer timeout")
            return False, None
        except subprocess.CalledProcessError as e:
            logger.error(f"OrcaSlicer failed with return code {e.returncode}")
        except Exception as e:
            logger.error(f"OrcaSlicer error: {e}")

        # Retry logic from original code
        if arrange == "1" and orient == "1":
            logger.info("Retry with arrange=0, orient=1")
            arrange = "0"
            orient = "1"
        elif arrange == "0" and orient == "1":
            logger.info("Retry with arrange=1, orient=0")
            arrange = "1"
            orient = "0"
        elif arrange == "1" and orient == "0":
            logger.info("Retry with arrange=0, orient=0")
            arrange = "0"
            orient = "0"
        else:
            logger.error("All OrcaSlicer attempts failed")
            return False, None


def _parse_slicing_results(
    output_3mf: str,
    quality: str,
    filament_type: str,
    original_filename: str,
    job_dir: str
) -> Dict[str, Any]:
    """Parse slicing results"""
    output_path = Path(output_3mf)
    extract_dir = Path(job_dir) / "extracted"
    extract_dir.mkdir(exist_ok=True)

    # Extract 3MF
    with zipfile.ZipFile(output_path, "r") as zip_ref:
        zip_ref.extractall(extract_dir)

    # Parse slice_info.config
    slice_info_path = extract_dir / "Metadata/slice_info.config"
    if not slice_info_path.exists():
        return {"success": False, "error": "Slice info not found"}

    with open(slice_info_path) as f:
        content = f.read()

    root = ET.fromstring(content)
    filament = root.find("plate").find("filament")

    filament_data = {
        "type": filament.attrib.get("type"),
        "used_m": float(filament.attrib.get("used_m", 0)),
        "used_g": float(filament.attrib.get("used_g", 0))
    }

    # Parse G-code
    gcode_path = extract_dir / "Metadata/plate_1.gcode"
    if not gcode_path.exists():
        return {"success": False, "error": "G-code not found"}

    with open(gcode_path) as f:
        gcode = f.read()

    # Save gcode for later retrieval
    gcode_save_path = Path(job_dir) / "gcode.txt"
    with open(gcode_save_path, "w") as f:
        f.write(gcode)

    # Extract job_id from job_dir
    job_id = Path(job_dir).name

    # Parse timing from header
    gcode_header = gcode[:5000]

    model_time = re.search(r"model printing time:\s*([0-9hms\s]+)", gcode_header)
    total_time = re.search(r"total estimated time:\s*([0-9hms\s]+)", gcode_header)
    max_z = re.search(r"max_z_height:\s*([0-9.]+)", gcode_header)

    # First layer time
    first_layer_time = None
    for pattern in [
        r"estimated first layer printing time[^=]*=\s*(\d+m\s*\d*s?)",
        r"first_layer_print_min:\s*([0-9.]+)",
    ]:
        first_layer_time = re.search(pattern, gcode_header)
        if first_layer_time:
            break

    model_time_str = model_time.group(1).strip() if model_time else "0m"
    total_time_str = total_time.group(1).strip() if total_time else "0m"
    first_layer_str = first_layer_time.group(1).strip() if first_layer_time else "0m"
    max_z_val = float(max_z.group(1)) if max_z else 0

    return {
        "success": True,
        "job_id": job_id,
        "quality": quality,
        "filament_type": filament_type,
        "filament": {
            "type": filament_data["type"],
            "used_m": round(filament_data["used_m"], 2),
            "used_g": round(filament_data["used_g"], 2)
        },
        "model_time": model_time_str,
        "model_time_in_min": round(_time_to_minutes(model_time_str), 1),
        "total_time": total_time_str,
        "total_time_in_min": round(_time_to_minutes(total_time_str), 1),
        "first_layer_time": first_layer_str,
        "first_layer_time_in_min": round(_time_to_minutes(first_layer_str), 1),
        "max_z": round(max_z_val, 2),
        "original_filename": original_filename,
        "gcode_url": f"/gcode/{job_id}",
        "threemf_url": f"/3mf/{job_id}"
    }


def _time_to_minutes(timestr: str) -> float:
    """Convert time string to minutes"""
    h = m = s = 0
    h_match = re.search(r"(\d+)h", timestr)
    m_match = re.search(r"(\d+)m", timestr)
    s_match = re.search(r"(\d+)s", timestr)

    if h_match:
        h = int(h_match.group(1))
    if m_match:
        m = int(m_match.group(1))
    if s_match:
        s = int(s_match.group(1))

    return h * 60 + m + s / 60.0


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8081)
