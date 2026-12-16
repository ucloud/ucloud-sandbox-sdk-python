"""
Connection configuration for the UCloud Sandbox Volume Content API.

This module is maintained in this repository (not synced from upstream).
The volume content API lives on its own host, ``volumecontent.<domain>``, and
authenticates with the same API key as the control-plane API.
"""

import logging
import os
from typing import Dict, Optional, TypedDict

from typing_extensions import Unpack

from ucloud_sandbox.api.metadata import package_version
from ucloud_sandbox.connection_config import ApiParams, ProxyTypes
from ucloud_sandbox.domain_config import get_ucloud_sandbox_domain

REQUEST_TIMEOUT: float = 60.0  # 60 seconds

# Timeout for file uploads and non-streamed downloads, which move large bodies
# and so must not inherit the short REQUEST_TIMEOUT.
FILE_TIMEOUT: float = 3600.0  # 1 hour

# Idle bound for every read on the streaming download transport: a transfer is
# aborted when no bytes arrive for this long. It resets on each chunk, so it
# never limits total transfer time. Kept equal to
# `ucloud_sandbox.connection_config.READ_TIMEOUT` so the volume streaming pool
# shares the sandbox filesystem streaming pool.
READ_TIMEOUT: float = 60.0  # 60 seconds

CONTENT_HOST_PREFIX = "volumecontent"
CONTENT_API_URL_ENV_VAR = "UCLOUD_SANDBOX_VOLUME_API_URL"


class VolumeApiParams(TypedDict, total=False):
    """
    Per-call parameters for requests made to the volume content API.
    """

    api_key: Optional[str]
    """API key used for the `X-API-Key` header, defaults to `UCLOUD_SANDBOX_API_KEY`."""

    domain: Optional[str]
    """Domain of the volume content API, defaults to `UCLOUD_SANDBOX_REGION`, `UCLOUD_SANDBOX_DOMAIN`, or the default UCloud Sandbox domain."""

    debug: Optional[bool]
    """Whether to use debug mode, defaults to `UCLOUD_SANDBOX_DEBUG`."""

    insecure_http: Optional[bool]
    """Whether to use HTTP instead of HTTPS, defaults to `UCLOUD_SANDBOX_INSECURE_HTTP`."""

    request_timeout: Optional[float]
    """Timeout for the request in **seconds**. Defaults to 60 seconds for metadata
    operations and 1 hour for file uploads and downloads. Pass `0` to disable."""

    headers: Optional[Dict[str, str]]
    """Additional headers to send with the request."""

    api_url: Optional[str]
    """Base URL of the volume content API, defaults to `UCLOUD_SANDBOX_VOLUME_API_URL` or `<protocol>://volumecontent.<domain>`."""

    proxy: Optional[ProxyTypes]
    """Proxy to use for the request."""

    logger: Optional[logging.Logger]
    """Logger used for request and response logging."""


class VolumeConnectionConfig:
    """
    Configuration for the volume content API (`volumecontent.<domain>`).
    """

    @staticmethod
    def _domain() -> str:
        return get_ucloud_sandbox_domain()

    @staticmethod
    def _debug() -> bool:
        return os.getenv("UCLOUD_SANDBOX_DEBUG", "false").lower() == "true"

    @staticmethod
    def _api_key() -> Optional[str]:
        return os.getenv("UCLOUD_SANDBOX_API_KEY")

    @staticmethod
    def _volume_api_url() -> Optional[str]:
        return os.getenv(CONTENT_API_URL_ENV_VAR)

    @staticmethod
    def _insecure_http() -> bool:
        return os.getenv("UCLOUD_SANDBOX_INSECURE_HTTP", "false").lower() == "true"

    @staticmethod
    def _get_request_timeout(
        default_timeout: Optional[float],
        request_timeout: Optional[float],
    ) -> Optional[float]:
        if request_timeout == 0:
            return None
        elif request_timeout is not None:
            return request_timeout
        else:
            return default_timeout

    def __init__(
        self,
        api_key: Optional[str] = None,
        domain: Optional[str] = None,
        debug: Optional[bool] = None,
        insecure_http: Optional[bool] = None,
        api_url: Optional[str] = None,
        request_timeout: Optional[float] = None,
        headers: Optional[Dict[str, str]] = None,
        proxy: Optional[ProxyTypes] = None,
        logger: Optional[logging.Logger] = None,
    ):
        self.logger = logger
        self.api_key = api_key or self._api_key()
        self.domain = domain or self._domain()
        self.debug = debug if debug is not None else self._debug()
        self.insecure_http = (
            True
            if self.debug
            else (insecure_http if insecure_http is not None else self._insecure_http())
        )
        protocol = "http" if self.insecure_http else "https"

        self.api_url = (
            api_url
            or self._volume_api_url()
            or (
                "http://localhost:8080"
                if self.debug
                else f"{protocol}://{CONTENT_HOST_PREFIX}.{self.domain}"
            )
        )
        self.proxy = proxy

        self.headers = dict(headers) if headers else {}
        self.headers.setdefault("User-Agent", f"ucloud-agentbox-sdk/{package_version}")

        self.request_timeout = self._get_request_timeout(
            REQUEST_TIMEOUT, request_timeout
        )

    @classmethod
    def from_api_params(
        cls, api_params: ApiParams, **opts: Unpack[VolumeApiParams]
    ) -> "VolumeConnectionConfig":
        """
        Build a content API config from control-plane `ApiParams`, overridden by
        per-call `VolumeApiParams`.

        The control-plane `api_url` is intentionally ignored: it points to
        `api.<domain>`, not to the volume content host.

        :meta private:
        """

        def pick(key: str):
            value = opts.get(key)
            return value if value is not None else api_params.get(key)

        headers: Dict[str, str] = {}
        headers.update(api_params.get("headers") or {})
        headers.update(api_params.get("api_headers") or {})
        headers.update(opts.get("headers") or {})

        return cls(
            api_key=pick("api_key"),
            domain=pick("domain"),
            debug=pick("debug"),
            insecure_http=pick("insecure_http"),
            api_url=opts.get("api_url"),
            request_timeout=pick("request_timeout"),
            headers=headers,
            proxy=pick("proxy"),
            logger=opts.get("logger") or api_params.get("logger"),
        )

    def get_request_timeout(
        self, request_timeout: Optional[float] = None
    ) -> Optional[float]:
        return self._get_request_timeout(self.request_timeout, request_timeout)
