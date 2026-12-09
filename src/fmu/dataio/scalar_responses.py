"""Post and retrieve scalar responses to and from a running ERT server.

A forward model step can post named scalar values (e.g. a misfit score) to the
ERT server with :func:`add_scalar`. ERT provides the environment variables
``_ERT_ENSEMBLE_ID``, ``_ERT_REALIZATION_NUMBER`` and
``_ERT_SERVER_CONNECTION_FILE`` to the step, which is all that is needed::

    from fmu.dataio import add_scalar

    add_scalar("score", 1.5)

The posted values can later be retrieved with :func:`get_scalars`, typically from
an ERT workflow running after the simulations have finished.

Only the Python standard library is used so that forward models stay lightweight.
"""

from __future__ import annotations

import base64
import json
import math
import os
import ssl
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Self, TypedDict
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ERT_SERVER_CONNECTION_FILE_ENV: Final = "_ERT_SERVER_CONNECTION_FILE"
ERT_ENSEMBLE_ID_ENV: Final = "_ERT_ENSEMBLE_ID"
ERT_REALIZATION_NUMBER_ENV: Final = "_ERT_REALIZATION_NUMBER"

DEFAULT_TIMEOUT: Final = 10.0


class ScalarResponse(TypedDict):
    """A single scalar response as returned by the ERT server."""

    realization: int
    name: str
    value: float


@dataclass(frozen=True)
class ErtServerConnection:
    """Connection details for a running ERT server.

    The connection file written by ERT contains a secret token. Never log or print
    instances of this class.
    """

    urls: tuple[str, ...]
    authtoken: str
    cert: str | None = None

    def __repr__(self) -> str:
        return f"{type(self).__name__}(urls={self.urls!r}, authtoken='***')"

    @classmethod
    def from_file(cls, path: str | Path) -> Self:
        """Read the connection details from an ERT server connection file."""
        info = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            urls=tuple(info["urls"]),
            authtoken=info["authtoken"],
            cert=info.get("cert") or None,
        )

    @classmethod
    def from_env(cls) -> Self:
        """Read the connection file pointed to by ``_ERT_SERVER_CONNECTION_FILE``."""
        path = os.environ.get(ERT_SERVER_CONNECTION_FILE_ENV)
        if not path:
            raise RuntimeError(
                f"The environment variable {ERT_SERVER_CONNECTION_FILE_ENV} is not "
                "set. Scalar responses can only be posted from a forward model step "
                "running in ERT."
            )
        return cls.from_file(path)

    def _auth_header(self) -> str:
        credentials = base64.b64encode(f"__token__:{self.authtoken}".encode()).decode()
        return f"Basic {credentials}"

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> tuple[int, bytes]:
        """Send a request to the first reachable server URL.

        Returns:
            The HTTP status code and the raw response body.

        Raises:
            urllib.error.HTTPError: If the server responded with an error status.
            RuntimeError: If none of the server URLs could be reached.
        """
        headers = {"Authorization": self._auth_header()}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"

        tls = ssl.create_default_context(cafile=self.cert)

        for url in self.urls:
            request = Request(url + path, data=data, headers=headers, method=method)
            try:
                with urlopen(request, context=tls, timeout=timeout) as result:
                    return result.status, result.read()
            except HTTPError:
                raise
            except OSError:  # URLError, TimeoutError, SSLError, ...
                continue

        raise RuntimeError("Could not reach the ERT server")


def _validate_scalar(name: str, value: float) -> float:
    if not isinstance(name, str) or not name:
        raise ValueError("The scalar response 'name' must be a nonempty string.")
    if isinstance(value, bool):
        raise ValueError("The scalar response 'value' must be a number, not a bool.")
    try:
        value = float(value)
    except (TypeError, ValueError) as err:
        raise ValueError(
            f"The scalar response 'value' must be a number, got {value!r}."
        ) from err
    if not math.isfinite(value):
        raise ValueError(
            f"The scalar response 'value' must be finite, got {value!r}."
        )
    return value


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(
            f"The environment variable {name} is not set. Provide the value "
            "explicitly or run from within an ERT forward model step."
        )
    return value


def add_scalar(
    name: str,
    value: float,
    *,
    ensemble_id: str | None = None,
    realization: int | None = None,
    connection: ErtServerConnection | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> None:
    """Post a named scalar value for the current realization to the ERT server.

    Posting the same name again for the same realization replaces its previous
    value. The value is not registered as a configured ERT response and cannot be
    used for data assimilation.

    Args:
        name: Nonempty name of the scalar response, e.g. ``"score"``.
        value: A finite number.
        ensemble_id: ERT ensemble id. Defaults to ``_ERT_ENSEMBLE_ID``.
        realization: Realization number. Defaults to ``_ERT_REALIZATION_NUMBER``.
        connection: Server connection. Defaults to reading the file given by
            ``_ERT_SERVER_CONNECTION_FILE``.
        timeout: Timeout in seconds per server URL attempted.

    Raises:
        ValueError: If the name is empty or the value is not a finite number.
        RuntimeError: If the server cannot be reached or required environment
            variables are missing.
    """
    value = _validate_scalar(name, value)

    ensemble_id = ensemble_id or _require_env(ERT_ENSEMBLE_ID_ENV)
    if realization is None:
        realization = int(_require_env(ERT_REALIZATION_NUMBER_ENV))
    connection = connection or ErtServerConnection.from_env()

    status, _ = connection.request(
        "POST",
        f"/ensembles/{ensemble_id}/scalar-responses/{realization}",
        {"name": name, "value": value},
        timeout=timeout,
    )
    if status != 204:
        raise RuntimeError(
            f"Unexpected status {status} when posting scalar response '{name}'."
        )


def get_scalars(
    ensemble_id: str | None = None,
    *,
    connection: ErtServerConnection | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[ScalarResponse]:
    """Retrieve all scalar responses posted for an ensemble.

    Args:
        ensemble_id: ERT ensemble id. Defaults to ``_ERT_ENSEMBLE_ID``.
        connection: Server connection. Defaults to reading the file given by
            ``_ERT_SERVER_CONNECTION_FILE``.
        timeout: Timeout in seconds per server URL attempted.

    Returns:
        A list of scalar responses, each with ``realization``, ``name`` and
        ``value``. Empty if nothing has been posted.
    """
    ensemble_id = ensemble_id or _require_env(ERT_ENSEMBLE_ID_ENV)
    connection = connection or ErtServerConnection.from_env()

    _, body = connection.request(
        "GET", f"/ensembles/{ensemble_id}/scalar-responses", timeout=timeout
    )
    raw = json.loads(body) if body else []
    if not isinstance(raw, list):
        raise RuntimeError(
            "Unexpected response from the ERT server when fetching scalar responses."
        )
    return [
        ScalarResponse(
            realization=int(item["realization"]),
            name=str(item["name"]),
            value=float(item["value"]),
        )
        for item in raw
    ]
