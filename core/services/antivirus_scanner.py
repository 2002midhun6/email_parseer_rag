import logging
import shutil
import subprocess
from datetime import datetime, timezone
from django.conf import settings

logger = logging.getLogger(__name__)
SCANNER_NAME = "ClamAV (clamscan)"


def _binary():
    return settings.CLAMSCAN_PATH or shutil.which("clamscan")


def scanner_version():
    binary = _binary()
    if not binary:
        return "unavailable"
    try:
        out = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=15)
        return out.stdout.strip() or "unknown"
    except Exception:
        return "unknown"


def scan_file(path):
    """status: clean | infected | error | timeout | unavailable.
    Only 'clean' (exit code 0) can lead to approval; everything else fails closed."""
    result = {"scanner": SCANNER_NAME, "version": "unavailable",
              "scanned_at": datetime.now(timezone.utc), "exit_code": None,
              "status": "unavailable", "output": ""}
    binary = _binary()
    if not binary:
        result["output"] = "clamscan binary not found"
        logger.error("ClamAV not found; failing closed")
        return result
    result["version"] = scanner_version()
    try:
        proc = subprocess.run([binary, "--no-summary", "--stdout", path],
                              capture_output=True, text=True,
                              timeout=settings.CLAMAV_TIMEOUT_SECONDS)
    except FileNotFoundError:
        result.update(status="unavailable", output="clamscan binary not found")
        logger.error("ClamAV binary missing at %s; failing closed", binary)
        return result
    except subprocess.TimeoutExpired:
        result.update(status="timeout", output="Scan timed out")
        logger.error("ClamAV timeout on %s", path)
        return result
    except Exception as exc:
        result.update(status="error", output=f"Scanner failed to run: {exc}")
        logger.exception("ClamAV execution error")
        return result
    result["scanned_at"] = datetime.now(timezone.utc)
    result["exit_code"] = proc.returncode
    result["output"] = (proc.stdout + proc.stderr).strip()[:2000]
    if proc.returncode == 0:
        result["status"] = "clean"
    elif proc.returncode == 1:
        result["status"] = "infected"
    else:
        result["status"] = "error"
    return result