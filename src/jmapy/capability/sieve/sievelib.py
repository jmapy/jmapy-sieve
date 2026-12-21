# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
Scripts built in Python with sievelib, stored as `SieveScript` objects.

`sievelib <https://github.com/tonioo/sievelib>`_ builds a Sieve script from
conditions and actions, as a ``FiltersSet``. `create_script` and
`replace_script` send one to the server in a single request, with
``Blob/upload`` (RFC 9404). `upload_script` sends it over the session's upload
URL instead, for a server without the blob extension or to have a blob to
validate. `download_script` and `parse_script` go the other way, to change a
script the server has.

This module needs sievelib, which jmapy-sieve installs only with its extra:
``pip install "jmapy-sieve[sievelib]"``. Nothing else in the package imports it.
"""

import re
from typing import Any

from jmapy.capability.blob import Blob, BlobUploadResponse, DataSource, UploadObject
from jmapy.capability.core.models import UploadResponse
from jmapy.models import ID
from jmapy.orm import Reference, SetResponse
from jmapy.orm.base import DEFAULT, DEFAULT_ACCOUNT, MethodChain
from jmapy.session import JMAPSession
from sievelib.factory import FiltersSet
from sievelib.parser import Parser

from jmapy.capability.sieve import SieveCapability, SieveScript

__all__ = (
    "SIEVE_TYPE",
    "create_script",
    "download_script",
    "parse_script",
    "replace_script",
    "script_blob",
    "script_text",
    "upload_script",
)

SIEVE_TYPE = "application/sieve"
"""The media type of a Sieve script (RFC 5228, section 7)."""

_LINE_BREAK = re.compile(r"\r?\n")


def script_text(filters: FiltersSet) -> str:
    """
    Return the Sieve script of `filters`, as a server stores it.

    sievelib ends lines with LF, and Sieve's line break is CRLF (RFC 5228,
    section 2.2), so each is written as that. ValueError if `filters` has no
    rule and requires nothing: a script can't be empty (RFC 9661, section 2.2).
    """
    text = str(filters)
    if not text:
        msg = (
            f"The filters set {filters.name!r} is empty, and a Sieve script must "
            "have at least one character (RFC 9661, section 2.2)"
        )
        raise ValueError(msg)
    return _LINE_BREAK.sub("\r\n", text)


def script_blob(filters: FiltersSet) -> UploadObject:
    """Return the script of `filters` as a blob for ``Blob.upload`` to make."""
    return UploadObject(
        data=[DataSource.from_text(script_text(filters))],
        type=SIEVE_TYPE,
    )


def create_script(
    filters: FiltersSet,
    name: str | None = None,
    *,
    activate: bool = False,
    creation_id: ID = "script",
    account_id: ID | Reference[Any, ID] | DEFAULT_ACCOUNT = DEFAULT,
) -> MethodChain[BlobUploadResponse, SetResponse[SieveScript]]:
    """
    Store `filters` as a new script, in one request.

    The calls are a ``Blob/upload`` of the script's text and the
    ``SieveScript/set`` that creates the script from it, so the session needs
    `~jmapy.capability.blob.BlobCapability` too. The script is named `name`,
    or as `filters` is, and with ``activate=True`` becomes the active one.

    The second response's ``created[creation_id]`` is the new script. Creation
    ids are shared by a whole request (RFC 8620, section 5.3): to store several
    sets in one, give each its own `creation_id`. The blob's is that with
    ``-blob`` after it.
    """
    blob = f"{creation_id}-blob"
    if name is None:
        # Unnamed, the server chooses (RFC 9661, section 2.1)
        name = filters.name or None
    return Blob.upload({blob: script_blob(filters)}, account_id).then(
        SieveScript.set(
            create={creation_id: SieveScript(name=name, blob_id=f"#{blob}")},
            on_success_activate_script=f"#{creation_id}" if activate else None,
            account_id=account_id,
        )
    )


def replace_script(
    script_id: ID,
    filters: FiltersSet,
    *,
    creation_id: ID = "script",
    account_id: ID | Reference[Any, ID] | DEFAULT_ACCOUNT = DEFAULT,
) -> MethodChain[BlobUploadResponse, SetResponse[SieveScript]]:
    """
    Replace the text of the script `script_id` with `filters`, in one request.

    The calls are a ``Blob/upload`` of the new text and the ``SieveScript/set``
    that updates the script's `blob_id` to it. The script keeps its id, its
    name and whether it is active. The blob's creation id is `creation_id`
    with ``-blob`` after it, as in `create_script`.
    """
    blob = f"{creation_id}-blob"
    return Blob.upload({blob: script_blob(filters)}, account_id).then(
        SieveScript.set(
            update={script_id: {SieveScript.blob_id: f"#{blob}"}},
            account_id=account_id,
        )
    )


def _account(session: JMAPSession, account_id: ID | DEFAULT_ACCOUNT) -> ID:
    """Return `account_id`, or by default the account the server uses for Sieve."""
    if not isinstance(account_id, DEFAULT_ACCOUNT):
        return account_id
    primary = session.primary_account(SieveCapability.URN)
    if primary is None:
        msg = "The server names no primary account for Sieve: give an account_id"
        raise ValueError(msg)
    return primary


async def upload_script(
    session: JMAPSession,
    filters: FiltersSet,
    account_id: ID | DEFAULT_ACCOUNT = DEFAULT,
) -> UploadResponse:
    """
    Upload the script of `filters` as a blob, and return what the server made.

    This uses the session's upload URL (RFC 8620, section 6.1), which every
    server has. The response's `blob_id` is what `SieveScript.validate` and a
    new `SieveScript` take. The account is the one the server uses for Sieve,
    unless given.
    """
    return await session.upload(
        script_text(filters).encode(),
        _account(session, account_id),
        content_type=SIEVE_TYPE,
    )


def parse_script(content: bytes | str, name: str | None = None) -> FiltersSet:
    """
    Read the Sieve script `content` into a ``FiltersSet`` named `name`.

    Each rule becomes a filter, named by the ``# Filter:`` comment before it if
    there is one, as sievelib writes them. The script's other comments are not
    kept. ValueError if sievelib can't read the script: its parser knows the
    extensions sievelib lists, which may be fewer than the server's.
    """
    parser = Parser()
    if not parser.parse(content.encode() if isinstance(content, str) else content):
        msg = f"sievelib can't read the script: {parser.error.strip()}"
        raise ValueError(msg)
    filters = FiltersSet(name or "")
    filters.from_parser_result(parser)
    return filters


async def download_script(
    session: JMAPSession,
    script: SieveScript,
    account_id: ID | DEFAULT_ACCOUNT = DEFAULT,
) -> FiltersSet:
    """
    Download the text of `script` and read it into a ``FiltersSet``.

    The set has the script's name, so `replace_script` or `create_script` can
    send it back once changed. `script` needs its `blob_id`, and the account is
    the one the server uses for Sieve, unless given. ValueError as for
    `parse_script`.
    """
    chunks = [
        chunk
        async for chunk in session.download(
            script,
            _account(session, account_id),
            content_type=SIEVE_TYPE,
        )
    ]
    return parse_script(b"".join(chunks), script.value_of(SieveScript.name))
