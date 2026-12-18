"""Names and limits shared by upload validation and the sandbox runner."""

import unicodedata


MAX_FILES = 5
MAX_FILE_BYTES = 10 * 1024 * 1024


def attachment_name(name: str) -> str:
    normalized = unicodedata.normalize("NFC", name.strip())
    if (
        normalized in {"", ".", ".."}
        or "/" in normalized or "\\" in normalized
        or not normalized.isprintable()
        or len(normalized.encode("utf-8")) > 240
    ):
        raise ValueError("An attachment has an invalid file name.")
    return normalized
