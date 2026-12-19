import hashlib, os, uuid
from pathlib import Path
from django.conf import settings


class StorageError(Exception):
    pass


def _dir(*parts) -> Path:
    base = Path(settings.PRIVATE_STORAGE_ROOT).resolve()
    target = base.joinpath(*parts).resolve()
    if base not in target.parents and target != base:
        raise StorageError("Path escapes private storage")   # path traversal guard
    target.mkdir(parents=True, exist_ok=True)
    return target


def save_original_eml(uploaded_file):
    """Stream upload to disk under a UUID name; never uses the client filename."""
    email_id = uuid.uuid4()
    dest = _dir("originals", "emails") / f"{email_id}.eml"
    sha = hashlib.sha256()
    size = 0
    try:
        with open(dest, "xb") as fh:          # 'x' = refuse to overwrite
            for chunk in uploaded_file.chunks():
                sha.update(chunk)
                fh.write(chunk)
                size += len(chunk)
        os.chmod(dest, 0o600)
    except OSError as exc:
        dest.unlink(missing_ok=True)
        raise StorageError(f"Could not store EML: {exc}") from exc
    return {"id": email_id, "path": str(dest), "sha256": sha.hexdigest(), "size": size}


def save_original_document(uploaded_file):
    """Store a directly uploaded document as received, under a UUID name (never the client
    filename). This copy is the preserved original; scanning works on a quarantine copy."""
    doc_id = uuid.uuid4()
    dest = _dir("originals", "documents") / f"{doc_id}.bin"
    sha = hashlib.sha256()
    size = 0
    try:
        with open(dest, "xb") as fh:
            for chunk in uploaded_file.chunks():
                sha.update(chunk)
                fh.write(chunk)
                size += len(chunk)
        os.chmod(dest, 0o600)
    except OSError as exc:
        dest.unlink(missing_ok=True)
        raise StorageError(f"Could not store document: {exc}") from exc
    return {"path": str(dest), "sha256": sha.hexdigest(), "size": size}


def save_quarantine_attachment(data: bytes):
    """Write bytes to quarantine under a UUID name. Never overwrites."""
    att_id = uuid.uuid4()
    stored_name = f"{att_id}.bin"
    dest = _dir("quarantine", "attachments") / stored_name
    try:
        with open(dest, "xb") as fh:
            fh.write(data)
        os.chmod(dest, 0o600)
    except OSError as exc:
        dest.unlink(missing_ok=True)
        raise StorageError(f"Could not store attachment: {exc}") from exc
    return {"id": att_id, "stored_name": stored_name, "path": str(dest)}

import shutil


def approve_attachment(quarantine_path, stored_name, expected_sha256):
    """Copy to approved storage, re-verify the copy, then remove the quarantine file."""
    from .integrity_checker import sha256_file
    dest = _dir("approved", "attachments") / stored_name
    try:
        with open(quarantine_path, "rb") as src, open(dest, "xb") as dst:
            shutil.copyfileobj(src, dst)
        os.chmod(dest, 0o600)
        if sha256_file(dest) != expected_sha256:
            dest.unlink(missing_ok=True)
            raise StorageError("Approved copy failed hash verification")
        os.unlink(quarantine_path)
    except OSError as exc:
        dest.unlink(missing_ok=True)
        raise StorageError(f"Could not approve attachment: {exc}") from exc
    return str(dest)
