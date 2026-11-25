"""JSON file storage for the Smart Pill Dispenser.

Safe writes: temp file + fsync + atomic ``os.replace``, guarded by a re-entrant
lock so read-modify-write cycles are atomic within this process.

Corrupted files are NEVER silently replaced: a copy is preserved next to the
original (``data.json.corrupt-<timestamp>``) and ``StorageCorruptedError`` is raised.

Data path: ``SPD_DATA_FILE`` env var, otherwise ``backend/storage/data.json``
(resolved relative to this file, not the working directory).
"""
from __future__ import annotations

import copy
import json
import logging
import os
import shutil
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Set, Tuple, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

ENV_DATA_FILE = "SPD_DATA_FILE"
DEFAULT_DATA_PATH = Path(__file__).resolve().parent / "data.json"
COLLECTIONS = ("medications", "schedules", "dose_logs")
DEVICE_STATUSES = ("idle", "moving", "dispensing", "error", "offline")


class StorageError(Exception):
    """Base storage error."""


class StorageCorruptedError(StorageError):
    """data.json is unreadable or has an invalid structure."""


class InvalidCollectionError(StorageError, ValueError):
    """Unknown collection name."""


def default_data() -> Dict[str, Any]:
    """Fresh copy of the shared default schema."""
    return {
        "medications": [],
        "schedules": [],
        "dose_logs": [],
        "device": {"status": "idle", "current_slot": None, "last_operation": None},
    }


def _configured_path() -> Path:
    env = os.environ.get(ENV_DATA_FILE)
    return Path(env) if env else DEFAULT_DATA_PATH


_lock = threading.RLock()
_data_path: Path = _configured_path()
_quarantined: Set[Tuple[str, int, int]] = set()


def set_data_path(path: "os.PathLike[str] | str") -> None:
    """Override the data file location (used by tests / configuration)."""
    global _data_path
    with _lock:
        _data_path = Path(path)


def reset_data_path() -> None:
    """Restore the default (env var or backend/storage/data.json)."""
    global _data_path
    with _lock:
        _data_path = _configured_path()


def get_data_path() -> Path:
    return _data_path


def _check_collection(collection: str) -> None:
    if collection not in COLLECTIONS:
        raise InvalidCollectionError(f"Invalid collection {collection!r}; valid: {', '.join(COLLECTIONS)}")


def _write_unlocked(data: Dict[str, Any]) -> None:
    path = _data_path
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _quarantine(path: Path) -> Optional[Path]:
    """Preserve a copy of a corrupted file (once per distinct file state)."""
    try:
        st = path.stat()
        marker = (str(path), st.st_mtime_ns, st.st_size)
        if marker in _quarantined:
            return None
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = path.with_name(f"{path.name}.corrupt-{stamp}")
        shutil.copy2(path, backup)
        _quarantined.add(marker)
        return backup
    except OSError:
        logger.exception("Could not preserve corrupted data file %s", path)
        return None


def _read_unlocked() -> Dict[str, Any]:
    path = _data_path
    if not path.exists():
        data = default_data()
        _write_unlocked(data)
        logger.info("Initialized new data file at %s", path)
        return data
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        backup = _quarantine(path)
        logger.error("Corrupted JSON in %s (%s); copy preserved at %s", path, exc, backup)
        raise StorageCorruptedError(
            f"{path} is not valid JSON ({exc}). The file was NOT modified; a copy was kept at {backup}."
        ) from exc
    if not isinstance(data, dict):
        _quarantine(path)
        raise StorageCorruptedError(f"{path}: root must be a JSON object")
    for key in COLLECTIONS:
        if not isinstance(data.get(key), list):
            _quarantine(path)
            raise StorageCorruptedError(f"{path}: missing or invalid collection {key!r}")
    if not isinstance(data.get("device"), dict):
        _quarantine(path)
        raise StorageCorruptedError(f"{path}: missing or invalid 'device' object")
    for key, value in default_data()["device"].items():
        data["device"].setdefault(key, value)
    return data


def update_data(mutator: Callable[[Dict[str, Any]], T]) -> T:
    """Atomic read-modify-write. ``mutator`` edits the data dict in place.

    Nothing is written if ``mutator`` raises.
    """
    with _lock:
        data = _read_unlocked()
        result = mutator(data)
        _write_unlocked(data)
        return result


def load_data() -> dict:
    """Return a deep copy of the complete data dictionary (initializes file if missing)."""
    with _lock:
        return copy.deepcopy(_read_unlocked())


def get_all(collection: str) -> list:
    _check_collection(collection)
    with _lock:
        return copy.deepcopy(_read_unlocked()[collection])


def get_by_id(collection: str, item_id: str) -> Optional[dict]:
    _check_collection(collection)
    with _lock:
        for item in _read_unlocked()[collection]:
            if item.get("id") == item_id:
                return copy.deepcopy(item)
    return None


def create_item(collection: str, item: dict) -> dict:
    """Store ``item`` (UUID generated if no id) and return the stored copy."""
    _check_collection(collection)
    new_item = copy.deepcopy(item)
    if not new_item.get("id"):
        new_item["id"] = str(uuid.uuid4())

    def _create(data: Dict[str, Any]) -> dict:
        if any(existing.get("id") == new_item["id"] for existing in data[collection]):
            raise ValueError(f"Item with id {new_item['id']!r} already exists in {collection}")
        data[collection].append(new_item)
        return copy.deepcopy(new_item)

    return update_data(_create)


def update_item(collection: str, item_id: str, updates: dict) -> Optional[dict]:
    """Apply only the given fields; the id is preserved. Returns None if not found."""
    _check_collection(collection)
    safe_updates = {k: copy.deepcopy(v) for k, v in updates.items() if k != "id"}

    def _update(data: Dict[str, Any]) -> Optional[dict]:
        for item in data[collection]:
            if item.get("id") == item_id:
                item.update(safe_updates)
                return copy.deepcopy(item)
        return None

    return update_data(_update)


def delete_item(collection: str, item_id: str) -> bool:
    _check_collection(collection)

    def _delete(data: Dict[str, Any]) -> bool:
        items = data[collection]
        for index, item in enumerate(items):
            if item.get("id") == item_id:
                del items[index]
                return True
        return False

    return update_data(_delete)


def get_device() -> dict:
    """Return the device state dictionary."""
    with _lock:
        return copy.deepcopy(_read_unlocked()["device"])


def update_device(updates: dict) -> dict:
    """Merge ``updates`` into the device dict and return it. Status must be allowed."""
    if "status" in updates and updates["status"] not in DEVICE_STATUSES:
        raise ValueError(f"Invalid device status {updates['status']!r}; allowed: {DEVICE_STATUSES}")
    safe_updates = copy.deepcopy(updates)

    def _update(data: Dict[str, Any]) -> dict:
        data["device"].update(safe_updates)
        return copy.deepcopy(data["device"])

    return update_data(_update)
