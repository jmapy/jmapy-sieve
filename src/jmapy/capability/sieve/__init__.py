# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from typing import ClassVar

from jmapy.capability.base import CapabilityType
from jmapy.orm import DataType
from jmapy.session import JMAPSession
from pydantic import BaseModel
from pydantic.alias_generators import to_camel

from jmapy.capability.sieve.sieve_script import (
    SieveScript,
    SieveScriptValidateResponse,
)

__all__ = (
    "SieveAccountSettings",
    "SieveCapability",
    "SieveScript",
    "SieveScriptValidateResponse",
    "SieveSessionSettings",
)


class SieveSessionSettings(BaseModel):
    """Its object in the session's capabilities (RFC 9661, section 1.2.1)."""

    model_config = {"alias_generator": to_camel}  # pyright: ignore[reportUnannotatedClassAttribute]

    implementation: str
    """The name and version of the server's Sieve implementation."""


class SieveAccountSettings(BaseModel):
    """
    Its object in an account's accountCapabilities (RFC 9661, section 1.2.1).

    The limits are None where the server has none.
    """

    model_config = {"alias_generator": to_camel}  # pyright: ignore[reportUnannotatedClassAttribute]

    max_size_script_name: int
    """The longest name a script may have, in bytes of UTF-8: 512 at least."""
    max_size_script: int | None
    """The largest script the server stores, in bytes."""
    max_number_scripts: int | None
    """How many scripts the account may hold."""
    max_number_redirects: int | None
    """How many ``redirect`` actions one run of a script may perform."""
    sieve_extensions: list[str]
    """
    The Sieve extensions a script may name in ``require``, such as
    ``"fileinto"``. A script that requires another is ``invalidSieve``.
    """
    notification_methods: list[str] | None
    """
    The URI schemes the ``enotify`` extension can notify by, such as
    ``"mailto"``, or None if the server lacks the extension.
    """
    external_lists: list[str] | None
    """
    The URI schemes of the lists the ``extlists`` extension can look in, or
    None if the server lacks the extension.
    """


class SieveCapability[S: JMAPSession](
    CapabilityType[
        S,
        SieveSessionSettings,
        SieveAccountSettings,
    ]
):
    """
    The JMAP Sieve Scripts capability (RFC 9661).

    Its URN is ``urn:ietf:params:jmap:sieve``.

    A session started with it can store, list, check and activate
    `SieveScript` objects. A script's text is a blob, so start the session
    with jmapy's `~jmapy.capability.blob.BlobCapability` too, to send or read
    the text in the same request as the script.

    ``account_settings(account_id)`` gives the account's limits (the longest
    name, the largest script, how many scripts) and `sieve_extensions`, the
    Sieve extensions its scripts may require.
    """

    URN: ClassVar[str] = "urn:ietf:params:jmap:sieve"
    SessionInformation: ClassVar[type[BaseModel]] = SieveSessionSettings
    AccountInformation: ClassVar[type[BaseModel]] = SieveAccountSettings
    # Each type the session sends a request about names this capability in it.
    DATA_TYPES: Sequence[type[DataType]] = (SieveScript,)

    def __init__(self, session: S) -> None:  # pyright: ignore[reportMissingSuperCall]
        self.session: S = session

    @asynccontextmanager
    async def lifespan(self) -> AsyncGenerator[None]:
        yield
