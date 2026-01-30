"""
POD21 Slicing Service
OrcaSlicer integration for 3D model processing
"""
import asyncio
import subprocess
import os
import re
import json
import math
import shutil
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional, Dict, Any, Tuple
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor
import logging
import hashlib

from config import settings

logger = logging.getLogger(__name__)

# Thread pool for blocking slicing operations
_executor = ThreadPoolExecutor(max_workers=settings.max_concurrent_slicing)


class SlicingService:
    """OrcaSlicer integration service"""

    def __init__(self):
        self.temp_dir = Path(settings.temp_dir)
        self.exports_dir = Path(settings.exports_dir)
        self.quarantine_dir = Path(settings.quarantine_dir)

        # Ensure directories exist
        self.temp_dir.mkdir(exist_ok=True)
        self.exports_dir.mkdir(exist_ok=True)
        self.quarantine_dir.mkdir(exist_ok=True)

    async def process_file(
        self,
        file_path: str,
        quality: str,
        filament_type: str,
        original_filename: str
    ) -> Dict[str, Any]:
        """
        Process a 3D file through OrcaSlicer.
        Returns slicing results including cost calculation.
        """
        # Run slicing in thread pool to not block
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(
            _executor,
            self._slice_sync,
            file_path,
            quality,
            filament_type,
            original_filename
        )
        return result

    def _slice_sync(
        self,
        file_path: str,
        quality: str,
        filament_type: str,
        original_filename: str
    ) -> Dict[str, Any]:
        """Synchronous slicing operation"""
        try:
            # Run OrcaSlicer
            success = self._run_orcaslicer(file_path, quality, filament_type, original_filename)

            if not success:
                return {"success": False, "error": "Slicing failed"}

            # Parse results
            result = self._parse_slicing_results(quality, filament_type, original_filename)

            # Export processed file
            export_path = self._export_processed_file(original_filename, quality, filament_type)
            if export_path:
                result["export_filename"] = export_path.name

            return result

        except Exception as e:
            logger.error(f"Slicing error: {e}")
            return {"success": False, "error": str(e)}

    def _run_orcaslicer(
        self,
        input_file: str,
        quality: str,
        filament_type: str,
        original_filename: str
    ) -> bool:
        """Run OrcaSlicer CLI"""
        app_dir = os.path.dirname(os.path.abspath(__file__))
        base_dir = os.path.dirname(app_dir)

        # Select filament profile
        if filament_type == "PLA":
            filament_file = "files/filament/Bambu PLA Basic @BBL X1C.json"
        else:
            filament_file = "files/filament/Bambu PETG Basic @BBL X1C.json"

        # Find quality profile
        process_dir = Path(base_dir) / "files/process"
        process_file = None

        for file in process_dir.rglob("*.json"):
            name = file.stem
            clean_name = name.split("@")[0].strip() if "@" in name else name.strip()
            if clean_name == quality:
                process_file = str(file)
                break

        if not process_file:
            logger.error(f"Quality profile not found: {quality}")
            return False

        machine_file = "files/printers/Bambu Lab P1S 0.4 nozzle.json"

        # Export filename
        safe_name = re.sub(r"[^\w\.-]", "_", original_filename)
        export_base = os.path.splitext(safe_name)[0]
        export_filename = f"{export_base}_processed.3mf"

        # Try different arrange/orient combinations
        attempts = [
            ("1", "1"),
            ("0", "1"),
            ("1", "0"),
            ("0", "0")
        ]

        for arrange, orient in attempts:
            # Use xvfb-run for headless operation
            cmd = [
                "xvfb-run", "-a",
                "/opt/orcaslicer/bin/orca-slicer",
                "--load-settings", f"{machine_file};{process_file}",
                "--load-filaments", filament_file,
                "--arrange", arrange,
                "--orient", orient,
                "--ensure-on-bed",
                "--allow-multicolor-oneplate",
                "--allow-newer-file",
                "--allow-rotations",
                "--export-slicedata", "./temp",
                "--slice", "0",
                "--debug", "4",
                "--export-3mf", f"./temp/{export_filename}",
                "--pipe", "pipename",
                "--no-check",
                input_file
            ]

            logger.info(f"Running OrcaSlicer: arrange={arrange}, orient={orient}")
            logger.debug(f"Command: {' '.join(cmd)}")

            try:
                result = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    cwd=base_dir,
                    timeout=settings.slicing_timeout
                )

                logger.info(f"OrcaSlicer return code: {result.returncode}")
                if result.returncode != 0:
                    if result.stdout:
                        logger.error(f"OrcaSlicer stdout: {result.stdout[:1000]}")
                    if result.stderr:
                        logger.error(f"OrcaSlicer stderr: {result.stderr[:1000]}")
                else:
                    if result.stdout:
                        logger.debug(f"OrcaSlicer stdout: {result.stdout[:500]}")

                if result.returncode == 0:
                    output_3mf = Path(base_dir) / "temp" / export_filename
                    if output_3mf.exists():
                        # Copy to standard name for compatibility
                        shutil.copy(output_3mf, Path(base_dir) / "temp/output.3mf")
                        logger.info(f"Slicing successful: {export_filename}")
                        return True
                    else:
                        logger.warning(f"Output file not found: {output_3mf}")

            except subprocess.TimeoutExpired:
                logger.error("OrcaSlicer timeout")
                continue
            except Exception as e:
                logger.error(f"OrcaSlicer error: {e}")
                continue

        logger.error("All OrcaSlicer attempts failed")
        return False

    def _parse_slicing_results(
        self,
        quality: str,
        filament_type: str,
        original_filename: str
    ) -> Dict[str, Any]:
        """Parse slicing results and calculate costs"""
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

        # Check for result.json
        result_path = Path(base_dir) / "result.json"
        if result_path.exists():
            with open(result_path) as f:
                result_data = json.load(f)
                if result_data.get("return_code"):
                    return {
                        "success": False,
                        "error": result_data.get("error_string", "Unknown error")
                    }

        # Extract 3MF and parse slice info
        output_zip = Path(base_dir) / "temp/output.zip"
        output_3mf = Path(base_dir) / "temp/output.3mf"

        if output_3mf.exists():
            shutil.copy(output_3mf, output_zip)

        if not output_zip.exists():
            return {"success": False, "error": "Output file not found"}

        output_dir = Path(base_dir) / "temp/output"
        output_dir.mkdir(exist_ok=True)

        with zipfile.ZipFile(output_zip, "r") as zip_ref:
            zip_ref.extractall(output_dir)

        # Parse slice_info.config
        slice_info_path = output_dir / "Metadata/slice_info.config"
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

        # Parse G-code for timing
        gcode_path = output_dir / "Metadata/plate_1.gcode"
        if not gcode_path.exists():
            return {"success": False, "error": "G-code not found"}

        with open(gcode_path) as f:
            gcode = f.read()

        # Extract times from header - only first 5000 chars for speed
        gcode_header = gcode[:5000]

        # Log first 500 chars to see what we're parsing
        logger.info(f"Gcode header (first 500 chars): {gcode_header[:500]}")

        model_time = re.search(r"model printing time:\s*([0-9hms\s]+)", gcode_header)
        total_time = re.search(r"total estimated time:\s*([0-9hms\s]+)", gcode_header)

        # Try multiple patterns for first layer time (different OrcaSlicer versions)
        first_layer_time = None
        first_layer_patterns = [
            r"estimated first layer printing time[^=]*=\s*(\d+m\s*\d*s?)",  # v2.3+ format
            r"first_layer_print_min:\s*([0-9.]+)",  # older format (minutes)
            r"; first layer time:\s*([0-9hms\s]+)",  # alternative format
        ]
        for pattern in first_layer_patterns:
            first_layer_time = re.search(pattern, gcode_header)
            if first_layer_time:
                logger.info(f"First layer matched pattern: {pattern}")
                break

        max_z = re.search(r"max_z_height:\s*([0-9.]+)", gcode_header)

        # Debug logging
        logger.info(f"Parsed model_time: {model_time.group(1) if model_time else 'NOT FOUND'}")
        logger.info(f"Parsed total_time: {total_time.group(1) if total_time else 'NOT FOUND'}")
        logger.info(f"Parsed first_layer_time: {first_layer_time.group(1) if first_layer_time else 'NOT FOUND'}")

        model_time_str = model_time.group(1).strip() if model_time else "0m"
        total_time_str = total_time.group(1).strip() if total_time else "0m"
        first_layer_str = first_layer_time.group(1).strip() if first_layer_time else "0m"
        max_z_val = float(max_z.group(1)) if max_z else 0

        model_time_min = self._time_to_minutes(model_time_str)
        total_time_min = self._time_to_minutes(total_time_str)
        first_layer_min = self._time_to_minutes(first_layer_str)

        logger.info(f"First layer: str='{first_layer_str}', min={first_layer_min}")

        # Calculate costs
        costs = self._calculate_costs(
            filament_used_g=filament_data["used_g"],
            print_time_min=total_time_min,
            filament_type=filament_type
        )

        return {
            "success": True,
            "quality": quality,
            "filament_type": filament_type,
            "filament_used_g": filament_data["used_g"],
            "filament_used_m": filament_data["used_m"],
            "print_time_minutes": total_time_min,
            "model_time_str": model_time_str,
            "model_time_min": round(model_time_min, 1),
            "total_time_str": total_time_str,
            "first_layer_str": first_layer_str,
            "first_layer_min": round(first_layer_min, 1),
            "max_z_height": max_z_val,
            "original_filename": original_filename,
            **costs
        }

    def _time_to_minutes(self, timestr: str) -> float:
        """Convert time string (e.g., '1h 30m 45s') to minutes"""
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

    def _calculate_costs(
        self,
        filament_used_g: float,
        print_time_min: float,
        filament_type: str
    ) -> Dict[str, Any]:
        """Calculate printing costs"""
        # Material cost
        if filament_type == "PLA":
            material_cost_cents = settings.price_pla_filament * filament_used_g
        else:
            material_cost_cents = settings.price_petg_filament * filament_used_g

        # Electricity cost
        electricity_cost_cents = (
            settings.price_electricity *
            (print_time_min / 60) *
            settings.printer_power_consumption /
            (100 * 60)
        )

        # Maintenance cost
        maintenance_cost_cents = (
            settings.maintenance_cost / settings.maintenance_every
        ) * print_time_min

        # Printer depreciation
        printer_cost_cents = settings.printer_cost_per_hour * (print_time_min / 60)

        # Total
        total_cost_cents = (
            material_cost_cents +
            electricity_cost_cents +
            maintenance_cost_cents +
            printer_cost_cents +
            settings.minimum_price
        )

        # Convert to EUR
        def cents_to_eur(cents: float) -> float:
            return math.ceil(cents) / 100

        total_eur = cents_to_eur(total_cost_cents)

        # Note: total_cost_sats is set to 0 here - the actual conversion
        # happens in the async layer using BTCPay Server rates (see routers/slicing.py)
        return {
            "material_cost_eur": cents_to_eur(material_cost_cents),
            "electricity_cost_eur": cents_to_eur(electricity_cost_cents),
            "maintenance_cost_eur": cents_to_eur(maintenance_cost_cents),
            "printer_cost_eur": cents_to_eur(printer_cost_cents),
            "minimum_price_eur": cents_to_eur(settings.minimum_price),
            "total_cost_eur": total_eur,
            "total_cost_sats": 0  # Calculated async via BTCPay rates
        }

    def _export_processed_file(
        self,
        original_filename: str,
        quality: str,
        filament_type: str
    ) -> Optional[Path]:
        """Export processed file for service provider"""
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        output_3mf = Path(base_dir) / "temp/output.3mf"

        if not output_3mf.exists():
            return None

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_name = re.sub(r"[^\w\.-]", "_", original_filename)
        base_name = os.path.splitext(safe_name)[0]
        export_filename = f"{timestamp}_{base_name}_{quality}_{filament_type}.3mf"
        export_path = self.exports_dir / export_filename

        shutil.copy(output_3mf, export_path)

        # Create order info JSON
        info_path = self.exports_dir / f"{timestamp}_{base_name}.json"
        with open(info_path, "w") as f:
            json.dump({
                "timestamp": timestamp,
                "original_filename": original_filename,
                "export_filename": export_filename,
                "quality": quality,
                "filament_type": filament_type
            }, f, indent=2)

        logger.info(f"Exported processed file: {export_filename}")
        return export_path

    # ============================================
    # Security Validation
    # ============================================

    def validate_file(self, file_path: str, original_filename: str) -> Tuple[bool, str]:
        """Validate uploaded file for security"""
        path = Path(file_path)

        # Check file size
        file_size = path.stat().st_size
        if file_size > settings.max_file_size:
            return False, "File too large"
        if file_size == 0:
            return False, "Empty file"

        # Read magic bytes
        with open(path, "rb") as f:
            magic_bytes = f.read(100)

        filename_lower = original_filename.lower()

        # Validate by extension
        if filename_lower.endswith(".3mf"):
            return self._validate_3mf(path, magic_bytes)
        elif filename_lower.endswith(".stl"):
            return self._validate_stl(magic_bytes)
        elif filename_lower.endswith((".step", ".stp")):
            return True, "OK"  # STEP files are text-based
        elif filename_lower.endswith(".obj"):
            return True, "OK"  # OBJ files are text-based
        else:
            return False, "Unsupported file type"

    def _validate_3mf(self, file_path: Path, magic_bytes: bytes) -> Tuple[bool, str]:
        """Validate 3MF file"""
        # Check ZIP signature
        if len(magic_bytes) < 2 or magic_bytes[0] != 0x50 or magic_bytes[1] != 0x4B:
            return False, "Invalid 3MF file - not a ZIP archive"

        try:
            with zipfile.ZipFile(file_path, "r") as zip_file:
                entries = zip_file.infolist()

                # Check entry count
                if len(entries) > 100:
                    return False, "Too many files in 3MF archive"

                for entry in entries:
                    # Path traversal check
                    if ".." in entry.filename or entry.filename.startswith("/"):
                        return False, "Path traversal attempt"

                    # Executable check
                    dangerous_ext = [
                        ".exe", ".bat", ".cmd", ".com", ".pif", ".scr",
                        ".jar", ".sh", ".bash", ".ps1", ".vbs", ".js", ".py"
                    ]
                    if any(entry.filename.lower().endswith(ext) for ext in dangerous_ext):
                        return False, "Executable file in archive"

                    # ZIP bomb check
                    if entry.compress_size > 0:
                        ratio = entry.file_size / entry.compress_size
                        if ratio > 100:
                            return False, "Suspicious compression ratio"

            return True, "OK"

        except zipfile.BadZipFile:
            return False, "Corrupted 3MF/ZIP file"

    def _validate_stl(self, magic_bytes: bytes) -> Tuple[bool, str]:
        """Validate STL file"""
        if len(magic_bytes) < 5:
            return False, "STL file too small"

        # Check for ASCII STL
        try:
            ascii_start = magic_bytes[:5].decode("ascii", errors="ignore")
            if not ascii_start.startswith("solid") and len(magic_bytes) < 80:
                return False, "Invalid STL format"
        except:
            if len(magic_bytes) < 80:
                return False, "Invalid binary STL format"

        return True, "OK"

    def quarantine_file(self, file_path: str, original_filename: str, reason: str):
        """Move suspicious file to quarantine"""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        quarantine_name = f"{timestamp}_{original_filename}"
        quarantine_path = self.quarantine_dir / quarantine_name

        shutil.move(file_path, quarantine_path)

        # Log quarantine event
        log_path = self.quarantine_dir / "quarantine.log"
        with open(log_path, "a") as f:
            f.write(f"{timestamp}: {original_filename} -> {reason}\n")

        logger.warning(f"File quarantined: {original_filename} - {reason}")


# Global slicing service instance
slicing_service = SlicingService()
