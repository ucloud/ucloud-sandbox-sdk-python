"""
Public data types for UCloud Sandbox volumes.

This module is maintained in this repository (not synced from upstream).
"""

import datetime
from dataclasses import dataclass
from enum import Enum
from typing import Optional


class VolumeFileType(str, Enum):
    """Type of an entry stored in a volume."""

    FILE = "file"
    DIRECTORY = "directory"
    SYMLINK = "symlink"
    OTHER = "other"
    UNKNOWN = "other"
    """Alias of `OTHER`, kept for backward compatibility."""

    def __str__(self) -> str:
        return str(self.value)

    @classmethod
    def _missing_(cls, value):
        # Unknown entry types from newer servers degrade to OTHER.
        return cls.OTHER


@dataclass
class VolumeInfo:
    """Information about a volume."""

    volume_id: str
    """Volume ID."""
    name: str
    """Volume name."""
    total_size_gib: Optional[int] = None
    """Total capacity in whole GiB. `None` for legacy volumes without a capacity limit."""
    used_size_gib: Optional[float] = None
    """Used capacity in GiB. `None` for legacy volumes."""
    available_size_gib: Optional[float] = None
    """Available capacity in GiB. `None` for legacy volumes."""
    created_at: Optional[datetime.datetime] = None
    """Volume creation time, when available."""


VolumeAndToken = VolumeInfo
"""Deprecated alias of :class:`VolumeInfo`.

Volume content requests now authenticate with the API key, so volumes no
longer carry a separate content token."""


@dataclass
class VolumeEntryStat:
    """Metadata of a file, directory, or symlink inside a volume."""

    name: str
    """Entry basename; `.` denotes the volume root."""
    type: VolumeFileType
    """Entry type."""
    path: str
    """Normalized path relative to the volume root."""
    size: int
    """Entry size in bytes. A directory's size excludes its contents."""
    mode: int
    """POSIX permission bits."""
    uid: int
    """Owner user ID."""
    gid: int
    """Owner group ID."""
    mtime: datetime.datetime
    """Modification time."""
    atime: Optional[datetime.datetime] = None
    """Last access time, when available."""
    ctime: Optional[datetime.datetime] = None
    """Creation time, only when supported by the filesystem."""
    target: Optional[str] = None
    """Symlink target, when inspecting the link itself."""


__all__ = [
    "VolumeInfo",
    "VolumeAndToken",
    "VolumeEntryStat",
    "VolumeFileType",
]
