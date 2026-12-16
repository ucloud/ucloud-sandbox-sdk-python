"""
Asynchronous UCloud Sandbox volume client.

This module is maintained in this repository (not synced from upstream).
Volume management goes to `api.<domain>/volumes`; file and directory
operations go to the volume content API at `volumecontent.<domain>`. Both
authenticate with the API key.
"""

import asyncio
from typing import (
    IO,
    Any,
    AsyncIterator,
    Dict,
    List,
    Literal,
    Mapping,
    Optional,
    Union,
    overload,
)

import httpx
from typing_extensions import Self, Unpack

from ucloud_sandbox.api import make_async_logging_event_hooks, proxy_to_config
from ucloud_sandbox.api import client_async as core_client_async
from ucloud_sandbox.connection_config import (
    ApiParams,
    ClientFactory,
    ConnectionConfig,
    merge_api_params,
)
from ucloud_sandbox.exceptions import (
    NotFoundException,
    VolumeNotFoundException,
    VolumePathNotFoundException,
)
from ucloud_sandbox.io_utils import aiter_io_chunks
from ucloud_sandbox.volume import utils
from ucloud_sandbox.volume.connection_config import (
    FILE_TIMEOUT,
    READ_TIMEOUT,
    VolumeApiParams,
    VolumeConnectionConfig,
)
from ucloud_sandbox.volume.types import VolumeEntryStat, VolumeInfo
from ucloud_sandbox.volume.utils import DualMethod


class AsyncVolume(ClientFactory):
    """UCloud Sandbox volume: persistent storage with a capacity limit that can be
    mounted to sandboxes, and whose files can be managed without a sandbox."""

    def __init__(
        self,
        volume_id: str,
        name: str,
        info: Optional[VolumeInfo] = None,
        **opts: Unpack[ApiParams],
    ):
        """
        Usually obtained from :meth:`AsyncVolume.create` or :meth:`AsyncVolume.connect`.

        :param volume_id: Volume ID
        :param name: Volume name
        :param info: Volume information (capacity and usage), if already known
        :param opts: Connection options used for later requests on this volume
        """
        self._info = info or VolumeInfo(volume_id=volume_id, name=name)
        self._api_params: ApiParams = type(self)._resolve_api_params(**opts)

    @property
    def volume_id(self) -> str:
        return self._info.volume_id

    @property
    def name(self) -> str:
        return self._info.name

    @property
    def info(self) -> VolumeInfo:
        """Volume information as of the last create, connect, or resize call."""
        return self._info

    @property
    def total_size_gib(self) -> Optional[int]:
        return self._info.total_size_gib

    @property
    def used_size_gib(self) -> Optional[float]:
        return self._info.used_size_gib

    @property
    def available_size_gib(self) -> Optional[float]:
        return self._info.available_size_gib

    # ------------------------------------------------------------------
    # Volume management API (api.<domain>)
    # ------------------------------------------------------------------

    @staticmethod
    async def _management_request(
        params: ApiParams,
        method: str,
        url: str,
        not_found_message: str,
        json: Optional[Dict[str, Any]] = None,
    ) -> httpx.Response:
        config = ConnectionConfig(**params)
        client = core_client_async.get_api_client(config).get_async_httpx_client()
        response = await client.request(method, url, json=json)
        utils.raise_for_status(response, VolumeNotFoundException, not_found_message)
        return response

    @classmethod
    async def create(
        cls,
        name: str,
        total_size_gib: Optional[int] = None,
        **opts: Unpack[ApiParams],
    ) -> Self:
        """
        Create a new volume.

        :param name: Name of the volume (letters, digits, `_` and `-`)
        :param total_size_gib: Capacity in whole GiB, defaults to 1 GiB on the server
        :param opts: Connection options

        :return: An AsyncVolume instance for the new volume
        """
        params = cls._resolve_api_params(**opts)
        response = await cls._management_request(
            params,
            "POST",
            utils.volumes_path(),
            "Volume API not found",
            json=utils.new_volume_body(name, total_size_gib),
        )
        info = utils.parse_volume(utils.parse_json(response))
        return cls(info.volume_id, info.name, info=info, **params)

    @classmethod
    async def connect(cls, volume_id: str, **opts: Unpack[ApiParams]) -> Self:
        """
        Connect to an existing volume by ID.

        :param volume_id: Volume ID
        :param opts: Connection options

        :return: An AsyncVolume instance for the existing volume
        """
        params = cls._resolve_api_params(**opts)
        info = await cls._class_get_info(volume_id, **params)
        return cls(info.volume_id, info.name, info=info, **params)

    @classmethod
    async def _class_get_info(
        cls, volume_id: str, **opts: Unpack[ApiParams]
    ) -> VolumeInfo:
        """
        Get information about a volume, including capacity and usage.

        :param volume_id: Volume ID
        :param opts: Connection options

        :return: Volume information
        """
        response = await cls._management_request(
            cls._resolve_api_params(**opts),
            "GET",
            utils.volume_path(volume_id),
            f"Volume {volume_id} not found",
        )
        return utils.parse_volume(utils.parse_json(response))

    @classmethod
    async def _class_list(cls, **opts: Unpack[ApiParams]) -> List[VolumeInfo]:
        """
        List all volumes of the team.

        :param opts: Connection options

        :return: List of volumes
        """
        response = await cls._management_request(
            cls._resolve_api_params(**opts),
            "GET",
            utils.volumes_path(),
            "Volume API not found",
        )
        return utils.parse_volumes(utils.parse_json(response))

    @classmethod
    async def destroy(cls, volume_id: str, **opts: Unpack[ApiParams]) -> bool:
        """
        Destroy a volume and its data. A volume mounted by a running or paused
        sandbox cannot be destroyed.

        :param volume_id: Volume ID
        :param opts: Connection options

        :return: `True` if the volume was destroyed, `False` if it did not exist
        """
        try:
            await cls._management_request(
                cls._resolve_api_params(**opts),
                "DELETE",
                utils.volume_path(volume_id),
                f"Volume {volume_id} not found",
            )
        except VolumeNotFoundException:
            return False
        return True

    @classmethod
    async def _class_resize(
        cls, volume_id: str, total_size_gib: int, **opts: Unpack[ApiParams]
    ) -> VolumeInfo:
        """
        Expand a volume. The new size must be greater than the current size.

        :param volume_id: Volume ID
        :param total_size_gib: New total capacity in whole GiB
        :param opts: Connection options

        :return: Updated volume information
        """
        response = await cls._management_request(
            cls._resolve_api_params(**opts),
            "POST",
            utils.volume_resize_path(volume_id),
            f"Volume {volume_id} not found",
            json={"totalSizeGiB": utils.validate_size_gib(total_size_gib)},
        )
        return utils.parse_volume(utils.parse_json(response))

    async def _instance_resize(
        self, total_size_gib: int, **opts: Unpack[ApiParams]
    ) -> VolumeInfo:
        """
        Expand this volume. The new size must be greater than the current size.

        :param total_size_gib: New total capacity in whole GiB
        :param opts: Connection options

        :return: Updated volume information
        """
        params = merge_api_params(self._api_params, opts)
        self._info = await type(self)._class_resize(
            self.volume_id, total_size_gib, **params
        )
        return self._info

    # ------------------------------------------------------------------
    # Volume content API (volumecontent.<domain>)
    # ------------------------------------------------------------------

    def _content_config(self, opts: Mapping[str, Any]) -> VolumeConnectionConfig:
        return VolumeConnectionConfig.from_api_params(self._api_params, **opts)

    @staticmethod
    def _content_client(
        config: VolumeConnectionConfig,
        timeout: Optional[float],
        streaming: bool = False,
    ) -> httpx.AsyncClient:
        headers = utils.content_headers(config, {})
        transport = core_client_async.get_httpx_transport(
            proxy_to_config(config.proxy), READ_TIMEOUT if streaming else None
        )
        return httpx.AsyncClient(
            base_url=config.api_url,
            headers=headers,
            timeout=httpx.Timeout(timeout),
            transport=transport,
            event_hooks=make_async_logging_event_hooks(config.logger),
        )

    async def _content_request(
        self,
        method: str,
        resource: str,
        opts: Mapping[str, Any],
        not_found_message: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json: Optional[Dict[str, Any]] = None,
        content: Any = None,
        headers: Optional[Dict[str, str]] = None,
        file_transfer: bool = False,
    ) -> httpx.Response:
        config = self._content_config(opts)
        timeout = (
            VolumeConnectionConfig._get_request_timeout(
                FILE_TIMEOUT, opts.get("request_timeout")
            )
            if file_transfer
            else config.request_timeout
        )
        async with self._content_client(config, timeout) as client:
            response = await client.request(
                method,
                utils.content_path(self.volume_id, resource),
                params=utils.query_params(params or {}),
                json=json,
                content=content,
                headers=headers,
            )
        utils.raise_for_status(response, VolumePathNotFoundException, not_found_message)
        return response

    async def _instance_list(
        self,
        path: str = ".",
        depth: Optional[int] = None,
        limit: Optional[int] = None,
        **opts: Unpack[VolumeApiParams],
    ) -> List[VolumeEntryStat]:
        """
        List directory contents. Directory symlinks are not followed.

        :param path: Directory to list, defaults to the volume root
        :param depth: Recursion depth (1-10), defaults to 1 (immediate children)
        :param limit: Maximum number of entries (1-10000), defaults to 1000 on the server;
            listing more entries than the limit fails
        :param opts: Connection options

        :return: Entries in the directory
        """
        response = await self._content_request(
            "GET",
            "directories",
            opts,
            f"Path {path} not found",
            params={"path": path, "depth": depth, "limit": limit},
        )
        return utils.parse_entries(utils.parse_json(response))

    async def make_dir(
        self,
        path: str,
        uid: Optional[int] = None,
        gid: Optional[int] = None,
        mode: Optional[int] = None,
        force: Optional[bool] = None,
        create_parents: Optional[bool] = None,
        **opts: Unpack[VolumeApiParams],
    ) -> VolumeEntryStat:
        """
        Create a directory.

        :param path: Path of the directory to create
        :param uid: Owner user ID, defaults to 9090 on the server
        :param gid: Owner group ID, defaults to 9090 on the server
        :param mode: Directory mode, defaults to `0o777` on the server
        :param force: Alias of `create_parents`, kept for backward compatibility
        :param create_parents: Create missing parent directories; an existing
            directory then succeeds without changing its metadata
        :param opts: Connection options

        :return: Information about the directory
        """
        parents = create_parents if create_parents is not None else force
        response = await self._content_request(
            "POST",
            "directories",
            opts,
            f"Parent of {path} not found",
            json={
                "path": path,
                **utils.drop_none(
                    {"createParents": parents, "mode": mode, "uid": uid, "gid": gid}
                ),
            },
        )
        return utils.parse_entry(utils.parse_json(response))

    async def exists(self, path: str, **opts: Unpack[VolumeApiParams]) -> bool:
        """
        Check whether a path exists in the volume.

        :param path: Path to check
        :param opts: Connection options

        :return: `True` if the path exists, `False` otherwise
        """
        try:
            await self._instance_get_info(path, **opts)
            return True
        except NotFoundException:
            return False

    async def _instance_get_info(
        self,
        path: str,
        follow_symlinks: Optional[bool] = None,
        **opts: Unpack[VolumeApiParams],
    ) -> VolumeEntryStat:
        """
        Get metadata of a file, directory, or symlink. Use `.` or `/` for the volume root.

        :param path: Path to inspect
        :param follow_symlinks: Inspect the symlink target instead of the link itself
        :param opts: Connection options

        :return: Entry metadata
        """
        response = await self._content_request(
            "GET",
            "paths",
            opts,
            f"Path {path} not found",
            params={"path": path, "followSymlinks": follow_symlinks},
        )
        return utils.parse_entry(utils.parse_json(response))

    get_info = DualMethod(_class_get_info, _instance_get_info)
    list = DualMethod(_class_list, _instance_list)
    resize = DualMethod(_class_resize, _instance_resize)

    async def update_metadata(
        self,
        path: str,
        uid: Optional[int] = None,
        gid: Optional[int] = None,
        mode: Optional[int] = None,
        **opts: Unpack[VolumeApiParams],
    ) -> VolumeEntryStat:
        """
        Update the owner or mode of an entry. At least one of `uid`, `gid`, or `mode` is required.

        :param path: Path of the entry
        :param uid: New owner user ID
        :param gid: New owner group ID
        :param mode: New mode
        :param opts: Connection options

        :return: Updated entry metadata
        """
        response = await self._content_request(
            "PATCH",
            "paths",
            opts,
            f"Path {path} not found",
            json=utils.metadata_update_body(path, uid, gid, mode),
        )
        return utils.parse_entry(utils.parse_json(response))

    async def rename(
        self,
        source_path: str,
        destination_path: str,
        **opts: Unpack[VolumeApiParams],
    ) -> VolumeEntryStat:
        """
        Rename or move an entry within the volume. The destination parent must
        exist and the destination itself must not.

        :param source_path: Current path
        :param destination_path: New path
        :param opts: Connection options

        :return: Metadata of the renamed entry
        """
        response = await self._content_request(
            "POST",
            "paths/rename",
            opts,
            f"Path {source_path} or parent of {destination_path} not found",
            json={"sourcePath": source_path, "destinationPath": destination_path},
        )
        return utils.parse_entry(utils.parse_json(response))

    async def remove(self, path: str, **opts: Unpack[VolumeApiParams]) -> None:
        """
        Remove a file, symlink, or directory (recursively). The volume root cannot be removed.

        :param path: Path to remove
        :param opts: Connection options
        """
        await self._content_request(
            "DELETE", "paths", opts, f"Path {path} not found", params={"path": path}
        )

    @overload
    async def read_file(
        self,
        path: str,
        format: Literal["text"] = "text",
        stream_idle_timeout: Optional[float] = None,
        offset: Optional[int] = None,
        length: Optional[int] = None,
        **opts: Unpack[VolumeApiParams],
    ) -> str: ...

    @overload
    async def read_file(
        self,
        path: str,
        format: Literal["bytes"],
        stream_idle_timeout: Optional[float] = None,
        offset: Optional[int] = None,
        length: Optional[int] = None,
        **opts: Unpack[VolumeApiParams],
    ) -> bytes: ...

    @overload
    async def read_file(
        self,
        path: str,
        format: Literal["stream"],
        stream_idle_timeout: Optional[float] = None,
        offset: Optional[int] = None,
        length: Optional[int] = None,
        **opts: Unpack[VolumeApiParams],
    ) -> AsyncIterator[bytes]: ...

    async def read_file(
        self,
        path: str,
        format: Literal["text", "bytes", "stream"] = "text",
        stream_idle_timeout: Optional[float] = None,
        offset: Optional[int] = None,
        length: Optional[int] = None,
        **opts: Unpack[VolumeApiParams],
    ) -> Union[str, bytes, AsyncIterator[bytes]]:
        """
        Read file content, optionally only a byte range of it.

        :param path: Path to the file
        :param format: `text` (default), `bytes`, or `stream` (async iterator of byte chunks)
        :param stream_idle_timeout: Idle timeout in **seconds** for `format="stream"`:
            abort with `httpx.ReadTimeout` when the response head or the next chunk
            does not arrive in time. Resets on every chunk. Defaults to the
            transport-wide idle read timeout (60 seconds); pass `0` to disable.
        :param offset: First byte to read, defaults to 0
        :param length: Number of bytes to read, defaults to the rest of the file
        :param opts: Connection options

        :return: File content as string, bytes, or async iterator of bytes
        """
        range_value = utils.range_header(offset, length)
        start, end = utils.range_window(offset, length)
        headers = {"Range": range_value} if range_value else None
        params = {"path": path}
        not_found = f"Path {path} not found"

        if format == "stream":
            config = self._content_config(opts)
            # A per-request timeout is a whole-request deadline through the
            # pyqwest adapter, so streamed reads only get one when the caller
            # set `request_timeout` explicitly.
            stream_timeout = VolumeConnectionConfig._get_request_timeout(
                None, opts.get("request_timeout")
            )
            # By default a stalled stream is bounded by the streaming
            # transport's idle read timeout. An explicit `stream_idle_timeout`
            # is applied per read with `wait_for` on the regular transport, so
            # larger values are not capped by the transport bound and `0`
            # disables idle bounding.
            client = self._content_client(
                config, stream_timeout, streaming=stream_idle_timeout is None
            )
            url = utils.content_path(self.volume_id, "files")

            async def read_bounded(awaitable):
                if not stream_idle_timeout:
                    return await awaitable
                return await asyncio.wait_for(awaitable, stream_idle_timeout)

            async def raw_chunks(response: httpx.Response) -> AsyncIterator[bytes]:
                iterator = response.aiter_bytes()
                while True:
                    try:
                        yield await read_bounded(iterator.__anext__())
                    except StopAsyncIteration:
                        return

            async def stream_file() -> AsyncIterator[bytes]:
                try:
                    async with client:
                        request = client.build_request(
                            "GET", url, params=params, headers=headers
                        )
                        response = await read_bounded(client.send(request, stream=True))
                        try:
                            if response.status_code >= 300:
                                await response.aread()
                                utils.raise_for_status(
                                    response, VolumePathNotFoundException, not_found
                                )
                            chunks: AsyncIterator[bytes] = raw_chunks(response)
                            if range_value and response.status_code == 200:
                                chunks = utils.aslice_chunks(chunks, start, end)
                            async for chunk in chunks:
                                yield chunk
                        finally:
                            await response.aclose()
                except asyncio.TimeoutError as e:
                    raise httpx.ReadTimeout(str(e)) from e

            return stream_file()

        response = await self._content_request(
            "GET",
            "files",
            opts,
            not_found,
            params=params,
            headers=headers,
            file_transfer=True,
        )
        body = response.content
        if range_value and response.status_code == 200:
            # The server ignored the Range header and sent the whole file.
            body = body[start:end]

        if format == "bytes":
            return body
        return body.decode("utf-8", errors="replace")

    async def write_file(
        self,
        path: str,
        data: Union[str, bytes, IO],
        uid: Optional[int] = None,
        gid: Optional[int] = None,
        mode: Optional[int] = None,
        force: Optional[bool] = None,
        **opts: Unpack[VolumeApiParams],
    ) -> VolumeEntryStat:
        """
        Upload a file.

        Without `force`, writing to an existing path or into a missing parent
        directory fails. A failed upload leaves an existing file unchanged.
        Directories and symlinks are never overwritten.

        :param path: Path to the file
        :param data: Content as string, bytes, or a file-like object (streamed in chunks)
        :param uid: Owner user ID, defaults to 9090 on the server
        :param gid: Owner group ID, defaults to 9090 on the server
        :param mode: File mode, defaults to `0o666` on the server
        :param force: Create missing parent directories and replace an existing regular file
        :param opts: Connection options

        :return: Metadata of the written file
        """
        content: Union[bytes, AsyncIterator[bytes]]
        if isinstance(data, str):
            content = data.encode("utf-8")
        elif isinstance(data, bytes):
            content = data
        elif hasattr(data, "read"):
            # Async httpx requires an async iterable request body.
            content = aiter_io_chunks(data)
        else:
            raise ValueError(f"Unsupported data type: {type(data)}")

        response = await self._content_request(
            "PUT",
            "files",
            opts,
            f"Parent of {path} not found",
            params={"path": path, "force": force, "mode": mode, "uid": uid, "gid": gid},
            content=content,
            headers={"Content-Type": "application/octet-stream"},
            file_transfer=True,
        )
        return utils.parse_entry(utils.parse_json(response))
