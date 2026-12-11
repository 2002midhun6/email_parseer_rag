import hashlib


def sha256_file(path, chunk=1024 * 1024):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def verify_file(path, expected_sha256, expected_size):
    """Return (ok, detail). Re-reads the stored bytes from disk."""
    try:
        actual = sha256_file(path)
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
    except OSError as exc:
        return False, f"Cannot read stored file: {exc}"
    if size != expected_size:
        return False, f"Size mismatch: expected {expected_size}, found {size}"
    if actual != expected_sha256:
        return False, "SHA-256 mismatch"
    return True, "SHA-256 and size verified"
