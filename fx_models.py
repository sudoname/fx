import hashlib
from pathlib import Path
def artifact_hash(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()
def verify_artifact(path, expected):
    if artifact_hash(path)!=expected: raise ValueError("model hash mismatch")
