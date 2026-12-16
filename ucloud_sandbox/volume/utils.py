"""
Protocol helpers shared by the sync and async volume clients.

This module is maintained in this repository (not synced from upstream).
Everything here is I/O free: request building, response parsing, and error
mapping for the volume management API (`api.<domain>/volumes`) and the volume
content API (`volumecontent.<domain>`).
"""

import json
from typing import (
    Any,
    AsyncIterator,
    Dict,
    Iterator,
    List,
    Mapping,
    Optional,
    Tuple,
    Type,
)

from dateutil import parser as date_parser

from ucloud_sandbox.api import encode_path_param, handle_api_exception
from ucloud_sandbox.api.metadata import default_headers
from ucloud_sandbox.exceptions import (
    AuthenticationException,
    InvalidArgumentException,
    NotEnoughSpaceException,
    VolumeException,
)
from ucloud_sandbox.volume.connection_config import VolumeConnectionConfig
from ucloud_sandbox.volume.types import VolumeEntryStat, VolumeFileType, VolumeInfo


class DualMethod:
    """Descriptor enabling the same name for a class-level and an instance method.

    Accessed on the class (e.g. ``Volume.get_info``) it returns the class-level
    function; accessed on an instance (e.g. ``vol.get_info``) it returns the
    bound instance method. ``static_fn`` may be a ``classmethod``, in which
    case it is bound to the accessed class so it can read API params bound by
    an :class:`ucloud_sandbox.UCloudSandbox` client.
    """

    def __init__(self, static_fn, instance_fn):
        self._static_fn = static_fn
        self._instance_fn = instance_fn

    def __get__(self, obj, objtype=None):
        if obj is None:
            return self._static_fn.__get__(None, objtype)
        return self._instance_fn.__get__(obj, objtype)


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


def volumes_path() -> str:
    return "/volumes"


def volume_path(volume_id: str) -> str:
    return f"/volumes/{encode_path_param(volume_id)}"


def volume_resize_path(volume_id: str) -> str:
    return f"{volume_path(volume_id)}/resize"


def content_path(volume_id: str, resource: str) -> str:
    """`resource` is one of `directories`, `files`, `paths`, `paths/rename`."""
    return f"/{encode_path_param(volume_id)}/{resource}"


# ---------------------------------------------------------------------------
# Validation and request building
# ---------------------------------------------------------------------------


def validate_size_gib(total_size_gib: Any) -> int:
    if (
        isinstance(total_size_gib, bool)
        or not isinstance(total_size_gib, int)
        or total_size_gib < 1
    ):
        raise InvalidArgumentException(
            f"total_size_gib must be a positive integer, got {total_size_gib!r}"
        )
    return total_size_gib


def new_volume_body(name: str, total_size_gib: Optional[int]) -> Dict[str, Any]:
    body: Dict[str, Any] = {"name": name}
    if total_size_gib is not None:
        body["totalSizeGiB"] = validate_size_gib(total_size_gib)
    return body


def drop_none(values: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in values.items() if v is not None}


def query_params(values: Mapping[str, Any]) -> Dict[str, str]:
    """Drop unset values and serialize booleans the way the server expects."""
    params: Dict[str, str] = {}
    for key, value in values.items():
        if value is None:
            continue
        params[key] = (
            ("true" if value else "false") if isinstance(value, bool) else str(value)
        )
    return params


def metadata_update_body(
    path: str, uid: Optional[int], gid: Optional[int], mode: Optional[int]
) -> Dict[str, Any]:
    if uid is None and gid is None and mode is None:
        raise InvalidArgumentException("At least one of uid, gid, or mode must be set")
    return {"path": path, **drop_none({"uid": uid, "gid": gid, "mode": mode})}


def range_header(offset: Optional[int], length: Optional[int]) -> Optional[str]:
    """Build a single HTTP byte-range header value from `offset` and `length`."""
    if offset is None and length is None:
        return None
    start = 0 if offset is None else offset
    if isinstance(start, bool) or not isinstance(start, int) or start < 0:
        raise InvalidArgumentException(
            f"offset must be a non-negative integer, got {offset!r}"
        )
    if length is None:
        return f"bytes={start}-"
    if isinstance(length, bool) or not isinstance(length, int) or length < 1:
        raise InvalidArgumentException(
            f"length must be a positive integer, got {length!r}"
        )
    return f"bytes={start}-{start + length - 1}"


def range_window(
    offset: Optional[int], length: Optional[int]
) -> Tuple[int, Optional[int]]:
    """`(start, end_exclusive)` of the requested range, used when a server
    answers a range request with the full body (HTTP 200)."""
    start = offset or 0
    return start, (start + length if length is not None else None)


def content_headers(
    config: VolumeConnectionConfig, extra: Mapping[str, str]
) -> Dict[str, str]:
    if not config.api_key:
        raise AuthenticationException(
            "API key is required for volume content operations. "
            "You can either set the environment variable `UCLOUD_SANDBOX_API_KEY` "
            'or you can pass it directly to the method like api_key="..."',
        )
    return {**default_headers, **config.headers, **extra, "X-API-Key": config.api_key}


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------


def _parse_datetime(value: Any):
    if not value:
        return None
    return date_parser.isoparse(value)


def _optional_number(value: Any, cast):
    return cast(value) if value is not None else None


def parse_volume(data: Mapping[str, Any]) -> VolumeInfo:
    return VolumeInfo(
        volume_id=data["volumeID"],
        name=data["name"],
        total_size_gib=_optional_number(data.get("totalSizeGiB"), int),
        used_size_gib=_optional_number(data.get("usedSizeGiB"), float),
        available_size_gib=_optional_number(data.get("availableSizeGiB"), float),
        created_at=_parse_datetime(data.get("createdAt")),
    )


def parse_volumes(data: Any) -> List[VolumeInfo]:
    return [parse_volume(item) for item in (data or [])]


def parse_entry(data: Mapping[str, Any]) -> VolumeEntryStat:
    return VolumeEntryStat(
        name=data["name"],
        type=VolumeFileType(data["type"]),
        path=data["path"],
        size=int(data["size"]),
        mode=int(data["mode"]),
        uid=int(data["uid"]),
        gid=int(data["gid"]),
        mtime=date_parser.isoparse(data["modifiedTime"]),
        atime=_parse_datetime(data.get("accessedTime")),
        ctime=_parse_datetime(data.get("createdTime")),
        target=data.get("symlinkTarget") or None,
    )


def parse_entries(data: Any) -> List[VolumeEntryStat]:
    return [parse_entry(item) for item in (data or [])]


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


def _error_message(content: bytes) -> Optional[str]:
    try:
        body = json.loads(content) if content else None
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(body, dict) and isinstance(body.get("message"), str):
        return body["message"]
    return None


def raise_for_status(
    response,
    not_found_exception: Type[Exception],
    not_found_message: str,
) -> None:
    """Raise the SDK exception matching a non-2xx response.

    `response` must already have its body read (`.content` available).
    """
    status = response.status_code
    if status < 300:
        return

    message = _error_message(response.content)

    if status == 404:
        raise not_found_exception(
            f"{not_found_message}: {message}" if message else not_found_message
        )

    if status == 507:
        raise NotEnoughSpaceException(
            "507: Insufficient storage space" + (f" - {message}" if message else "")
        )

    raise handle_api_exception(response, VolumeException)


def parse_json(response) -> Any:
    try:
        return response.json()
    except ValueError as e:
        raise VolumeException(
            f"{response.status_code}: Invalid JSON response from the volume API"
        ) from e


def slice_chunks(
    chunks: Iterator[bytes], start: int, end: Optional[int]
) -> Iterator[bytes]:
    """Yield only bytes `[start, end)` of a byte stream (sync)."""
    pos = 0
    for chunk in chunks:
        chunk_start, pos = pos, pos + len(chunk)
        if pos <= start:
            continue
        if end is not None and chunk_start >= end:
            break
        lo = max(start - chunk_start, 0)
        hi = len(chunk) if end is None else min(end - chunk_start, len(chunk))
        if hi > lo:
            yield chunk[lo:hi]


async def aslice_chunks(
    chunks: AsyncIterator[bytes], start: int, end: Optional[int]
) -> AsyncIterator[bytes]:
    """Yield only bytes `[start, end)` of a byte stream (async)."""
    pos = 0
    async for chunk in chunks:
        chunk_start, pos = pos, pos + len(chunk)
        if pos <= start:
            continue
        if end is not None and chunk_start >= end:
            break
        lo = max(start - chunk_start, 0)
        hi = len(chunk) if end is None else min(end - chunk_start, len(chunk))
        if hi > lo:
            yield chunk[lo:hi]
