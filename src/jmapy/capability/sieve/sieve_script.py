# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

from collections.abc import Iterable, Mapping
from typing import Any, Self, override

from jmapy.models import ID
from jmapy.orm import (
    DataType,
    DictReference,
    GettableData,
    ListReference,
    NullReference,
    QueryableData,
    Reference,
    ResponseType,
    SetError,
    SetResponse,
    SettableData,
)
from jmapy.orm.base import (
    DEFAULT,
    DEFAULT_ACCOUNT,
    MethodCall,
    MethodChain,
    bind_arg,
)
from jmapy.orm.filtering import FilterCondition
from jmapy.orm.set import Patch, resolve_update


class SieveScriptValidateResponse(ResponseType):
    """
    The result of ``SieveScript/validate`` (RFC 9661, section 2.6).

    `error` is None when the script is valid. Otherwise it is a `SetError`
    of type ``invalidSieve``, as a ``SieveScript/set`` with the same content
    would give, whose `description` should name the line of the first mistake.
    """

    account_id: Reference[Self, ID] = Reference(ID)
    # Null if the script content is valid (RFC 9661, section 2.6)
    error: NullReference[Self, SetError] = NullReference(SetError)


class SieveScript(  # pyright: ignore[reportUnsafeMultipleInheritance]
    GettableData, QueryableData, SettableData, DataType
):
    """
    A Sieve script that can filter the account's incoming mail (RFC 9661, 2).

    The script's text isn't a property: it is the blob `blob_id` names. Upload
    it with ``session.upload`` or ``Blob.upload`` before creating the script,
    and read it with ``session.download(script)`` or ``Blob.get``. A script
    without a `name` is given one by the server. Names are unique in an account.

    At most one script of an account is active, and `is_active` can't be set
    as a property: `set` takes ``on_success_activate_script`` and
    ``on_success_deactivate_script`` for that. The server refuses to destroy
    the active script (``sieveIsActive``), and to store one that isn't valid
    Sieve (``invalidSieve``).

    RFC 9661 has no ``SieveScript/changes``, so scripts can't be kept in a
    repository: fetch them again when the type's state changes.
    """

    id: Reference[Self, ID] = Reference(ID, init=False)
    blob_id: Reference[Self, ID] = Reference(ID)
    """
    The blob holding the script's text. ``"#"`` and a creation id names a blob
    that a ``Blob/upload`` made earlier in the request.
    """
    # "optional; default is server dependent" (RFC 9661, section 2.1): left out
    # or sent as null, the server names the script.
    name: NullReference[Self, str] = NullReference(str, default=None)
    # Server-set: only set's on_success_ arguments change it (section 2.4)
    is_active: Reference[Self, bool] = Reference(bool, init=False)

    @override
    @classmethod
    def set(  # pyright: ignore[reportIncompatibleMethodOverride]
        cls,
        if_in_state: str | Reference[Any, str] | None = None,
        create: Mapping[ID, Self] | DictReference[Any, ID, Self] | None = None,
        update: Mapping[ID, Patch[Self]] | None = None,
        destroy: Iterable[ID] | ListReference[Any, ID] | None = None,
        account_id: ID | Reference[Any, ID] | DEFAULT_ACCOUNT = DEFAULT,
        on_success_activate_script: ID | Reference[Any, ID] | None = None,
        on_success_deactivate_script: bool | None = None,
    ) -> MethodChain[SetResponse[Self]]:
        """
        Store, change and remove scripts (``SieveScript/set``, RFC 9661, 2.4).

        ``on_success_activate_script`` is the id of the script to make the active
        one, or ``"#"`` and the creation id of one created here. The script
        that was active stops being so. ``on_success_deactivate_script=True``
        leaves no script active. Both happen only if every create, update and
        destroy of the call succeeded, the deactivation first, and a call may
        hold nothing else. An id the server doesn't know is ignored.

        The response's `updated` has ``is_active`` for each script whose state
        changed, and `created` for a new one made active.
        """
        model_name = getattr(cls, "__data_type_name__", cls.__name__)
        resolved_updates = None if update is None else resolve_update(update)

        return MethodChain(
            [
                MethodCall(
                    f"{model_name}/set",
                    {
                        **bind_arg("accountId", account_id),
                        **bind_arg("ifInState", if_in_state),
                        **bind_arg("create", create),
                        **bind_arg("update", resolved_updates),
                        **bind_arg("destroy", destroy),
                        **bind_arg(
                            "onSuccessActivateScript", on_success_activate_script
                        ),
                        **bind_arg(
                            "onSuccessDeactivateScript", on_success_deactivate_script
                        ),
                    },
                    cls.__new_call_id__(),
                    SetResponse[cls],
                    None,
                )
            ]
        )

    @classmethod
    def validate(
        cls,
        blob_id: ID | Reference[Any, ID],
        account_id: ID | Reference[Any, ID] | DEFAULT_ACCOUNT = DEFAULT,
    ) -> MethodChain[SieveScriptValidateResponse]:
        """
        Check a script without storing it (``SieveScript/validate``, RFC 9661, 2.6).

        `blob_id` is the blob holding the script's text, uploaded beforehand.
        The response's `error` is None if it is valid Sieve that uses only the
        extensions the account has.
        """
        return MethodChain(
            [
                MethodCall(
                    "SieveScript/validate",
                    {
                        **bind_arg("accountId", account_id),
                        **bind_arg("blobId", blob_id),
                    },
                    cls.__new_call_id__(),
                    SieveScriptValidateResponse,
                    None,
                )
            ]
        )

    # The filters of SieveScript/query (RFC 9661, section 2.5). "name" matches a
    # part of the name, which SieveScript.name == text would send too, looking
    # like the whole of it.
    @classmethod
    def name_contains(cls, text: str) -> FilterCondition:
        """Match the scripts with `text` in their name (``name``)."""
        return FilterCondition("name", text)

    @classmethod
    def active(cls, *, is_active: bool = True) -> FilterCondition:
        """Match the active script, or with False the others (``isActive``)."""
        return FilterCondition("isActive", is_active)
