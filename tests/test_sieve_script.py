# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""What each SieveScript method sends, and what its models read. No server."""

from collections.abc import Callable

import pytest
from jmapy.orm import GetResponse, QueryResponse, SetResponse, not_
from jmapy.orm.base import DEFAULT
from jmapy.orm.filtering import Filter
from pydantic import TypeAdapter

from jmapy.capability.sieve import SieveScript, SieveScriptValidateResponse


def test_get() -> None:
    (call,) = SieveScript.get(
        ids=["s1"],
        properties=[SieveScript.name, SieveScript.is_active],
    ).calls
    assert call.method_name == "SieveScript/get"
    assert call.resp_cls is GetResponse[SieveScript]
    assert call.args == {
        "accountId": DEFAULT,
        "ids": ["s1"],
        "properties": ["name", "isActive"],
    }


def test_get_every_script() -> None:
    # "The ids argument may be null to fetch all scripts at once" (section 2.3)
    (call,) = SieveScript.get().calls
    assert call.args == {"accountId": DEFAULT, "ids": None}


def test_a_create_sends_only_what_was_given() -> None:
    # The name is optional: the server's default applies (section 2.1)
    unnamed = SieveScript(blob_id="G1")
    named = SieveScript(name="filing", blob_id="G2")
    (call,) = SieveScript.set(create={"a": unnamed, "b": named}).calls
    assert call.method_name == "SieveScript/set"
    assert call.resp_cls is SetResponse[SieveScript]
    assert call.args == {
        "accountId": DEFAULT,
        "create": {
            "a": {"blobId": "G1"},
            "b": {"name": "filing", "blobId": "G2"},
        },
    }


def test_a_null_name_is_sent_as_null() -> None:
    # As the specification's own example sends it (section 2.4.1)
    (call,) = SieveScript.set(create={"a": SieveScript(name=None, blob_id="G1")}).calls
    assert call.args["create"] == {"a": {"name": None, "blobId": "G1"}}


def test_an_update_is_a_patch() -> None:
    (call,) = SieveScript.set(
        if_in_state="7",
        update={"s1": {SieveScript.name: "renamed", SieveScript.blob_id: "#B"}},
        destroy=["s2"],
        account_id="a9",
    ).calls
    assert call.args == {
        "accountId": "a9",
        "ifInState": "7",
        "update": {"s1": {"name": "renamed", "blobId": "#B"}},
        "destroy": ["s2"],
    }


def test_set_activates_a_script() -> None:
    # onSuccessActivateScript: Id (section 2.4)
    (call,) = SieveScript.set(on_success_activate_script="s1").calls
    assert call.args == {"accountId": DEFAULT, "onSuccessActivateScript": "s1"}


def test_set_activates_the_script_it_creates() -> None:
    # "the id will be the creation id prefixed with a #" (section 2.4)
    (call,) = SieveScript.set(
        create={"new": SieveScript(blob_id="G1")},
        on_success_activate_script="#new",
    ).calls
    assert call.args == {
        "accountId": DEFAULT,
        "create": {"new": {"blobId": "G1"}},
        "onSuccessActivateScript": "#new",
    }


def test_set_deactivates() -> None:
    # onSuccessDeactivateScript: Boolean (section 2.4)
    (call,) = SieveScript.set(on_success_deactivate_script=True).calls
    assert call.args == {"accountId": DEFAULT, "onSuccessDeactivateScript": True}


def test_set_sends_both_when_given_both() -> None:
    (call,) = SieveScript.set(
        on_success_activate_script="s2",
        on_success_deactivate_script=False,
    ).calls
    assert call.args == {
        "accountId": DEFAULT,
        "onSuccessActivateScript": "s2",
        "onSuccessDeactivateScript": False,
    }


def test_set_activates_the_script_a_query_found() -> None:
    chain = SieveScript.query(filter=SieveScript.name_contains("filing")).then(
        # jmapy's hints take `ids[0]` for the type of an id, not a reference to one
        lambda found: SieveScript.set(
            on_success_activate_script=found.ids[0]  # pyright: ignore[reportArgumentType]
        )
    )
    query, activate = chain.calls
    assert activate.args == {
        "accountId": DEFAULT,
        "#onSuccessActivateScript": {
            "resultOf": query.call_id,
            "name": "SieveScript/query",
            "path": "/ids/0",
        },
    }


def test_validate() -> None:
    # accountId and blobId (section 2.6)
    (call,) = SieveScript.validate("G1").calls
    assert call.method_name == "SieveScript/validate"
    assert call.resp_cls is SieveScriptValidateResponse
    assert call.args == {"accountId": DEFAULT, "blobId": "G1"}
    (call,) = SieveScript.validate("G1", account_id="a9").calls
    assert call.args == {"accountId": "a9", "blobId": "G1"}


@pytest.mark.parametrize(
    ("build", "sent"),
    [
        # The two conditions of section 2.5
        (lambda: SieveScript.name_contains("spam"), {"name": "spam"}),
        (SieveScript.active, {"isActive": True}),
        (lambda: SieveScript.active(is_active=False), {"isActive": False}),
        (
            lambda: not_(SieveScript.active()),
            {"operator": "NOT", "conditions": [{"isActive": True}]},
        ),
    ],
)
def test_filters(build: Callable[[], Filter], sent: dict[str, object]) -> None:
    (call,) = SieveScript.query(filter=build()).calls
    assert call.method_name == "SieveScript/query"
    assert call.resp_cls is QueryResponse
    assert call.args["filter"] == sent


def test_query_sorts_by_name_and_by_activity() -> None:
    # "The following SieveScript properties MUST be supported for sorting:
    # name, isActive" (section 2.5)
    (call,) = SieveScript.query(
        sort=[SieveScript.is_active, SieveScript.name],
        limit=10,
        calculate_total=True,
    ).calls
    assert call.args == {
        "accountId": DEFAULT,
        "sort": [{"property": "isActive"}, {"property": "name"}],
        "limit": 10,
        "calculateTotal": True,
    }


def test_a_script_reads() -> None:
    # A SieveScript/get of Stalwart 1.3.0, with the ids shortened
    answer = TypeAdapter(GetResponse[SieveScript]).validate_python(
        {
            "accountId": "b",
            "state": "sau",
            "list": [
                {
                    "id": "b",
                    "name": "LLwgO2M5UPy8O0G",
                    "blobId": "cg3nw2pijp1t1o2x",
                    "isActive": False,
                },
                {
                    "id": "f",
                    "name": "viablob",
                    "blobId": "cemkjhol0i7y2gpu",
                    "isActive": True,
                },
            ],
            "notFound": [],
        }
    )
    unnamed, active = answer.list
    assert unnamed.id == "b"
    assert unnamed.name == "LLwgO2M5UPy8O0G"
    assert unnamed.blob_id == "cg3nw2pijp1t1o2x"
    assert unnamed.is_active is False
    assert active.is_active is True


def test_a_script_with_a_null_name_and_more_reads() -> None:
    # The name is String|null (section 2.1), and a property the class doesn't
    # declare is kept
    answer = TypeAdapter(GetResponse[SieveScript]).validate_python(
        {
            "accountId": "b",
            "state": "1",
            "list": [
                {
                    "id": "s1",
                    "name": None,
                    "blobId": "S1",
                    "isActive": False,
                    "size": 49,
                }
            ],
            "notFound": [],
        }
    )
    (script,) = answer.list
    assert script.name is None
    assert script.__dict__["size"] == 49


def test_what_stalwart_says_it_created_reads() -> None:
    # Stalwart 1.3.0 echoes the id and the blob's new id only: the name it chose
    # and isActive are left out, and so are the maps with nothing in them
    answer = TypeAdapter(SetResponse[SieveScript]).validate_python(
        {
            "accountId": "b",
            "oldState": "n",
            "newState": "sae",
            "created": {"A": {"id": "b", "blobId": "cg3nw2pijp1t1o2x"}},
        }
    )
    assert answer.created is not None
    created = answer.created["A"]
    assert created.id == "b"
    assert created.blob_id == "cg3nw2pijp1t1o2x"
    assert created.value_of(SieveScript.name) is None
    assert created.value_of(SieveScript.is_active) is None
    with pytest.raises(TypeError):
        _ = created.is_active
    assert answer.updated is None
    assert answer.not_created is None


def test_an_activation_reads() -> None:
    # What Stalwart 1.3.0 answers when one script takes over from another
    answer = TypeAdapter(SetResponse[SieveScript]).validate_python(
        {
            "accountId": "b",
            "oldState": "say",
            "newState": "sa2",
            "updated": {"d": {"isActive": True}, "f": {"isActive": False}},
        }
    )
    assert answer.updated is not None
    activated, deactivated = answer.updated["d"], answer.updated["f"]
    assert activated is not None
    assert deactivated is not None
    assert activated.is_active is True
    assert deactivated.is_active is False


def test_the_refusals_read() -> None:
    # Stalwart 1.3.0's SetErrors, each as it sent it
    answer = TypeAdapter(SetResponse[SieveScript]).validate_python(
        {
            "accountId": "b",
            "oldState": "sam",
            "newState": "sam",
            "notCreated": {
                "dup": {
                    "type": "alreadyExists",
                    "description": "A sieve script with name 'test1' already exists.",
                    "existingId": "d",
                },
                "bad": {
                    "type": "invalidSieve",
                    "description": (
                        'Expected token "\';\'" but found "keep" at line 3, column 1.'
                    ),
                },
                "big": {
                    "type": "tooLarge",
                    "description": "Sieve script is too large at line 0, column 0.",
                },
                "many": {
                    "type": "overQuota",
                    "description": (
                        "There are too many sieve scripts, please delete some "
                        "before adding a new one."
                    ),
                },
                "blob": {
                    "type": "invalidProperties",
                    "description": "Invalid property or value.",
                    "properties": ["blobId"],
                },
            },
            "notUpdated": {
                "a": {
                    "type": "forbidden",
                    "description": (
                        "The 'managed' script cannot be modified, use "
                        "VacationResponse/set or x:MailRule/set instead."
                    ),
                },
            },
            "notDestroyed": {
                "d": {
                    "type": "sieveIsActive",
                    "description": "Deactivate Sieve script before deletion.",
                },
                # With no description
                "zzz": {"type": "notFound"},
            },
        }
    )
    assert answer.not_created is not None
    assert answer.not_created["dup"].type == "alreadyExists"
    assert answer.not_created["dup"].existing_id == "d"
    assert answer.not_created["bad"].type == "invalidSieve"
    assert "line 3" in (answer.not_created["bad"].description or "")
    assert answer.not_created["big"].type == "tooLarge"
    assert answer.not_created["many"].type == "overQuota"
    assert answer.not_created["blob"].properties == ["blobId"]
    assert answer.not_updated is not None
    assert answer.not_updated["a"].type == "forbidden"
    assert answer.not_destroyed is not None
    assert answer.not_destroyed["d"].type == "sieveIsActive"
    assert answer.not_destroyed["zzz"].type == "notFound"
    assert answer.not_destroyed["zzz"].description is None


def test_a_validation_reads() -> None:
    # "error: SetError|null" (section 2.6), as Stalwart 1.3.0 sent each
    reader = TypeAdapter(SieveScriptValidateResponse)
    valid = reader.validate_python({"accountId": "b", "error": None})
    assert valid.account_id == "b"
    assert valid.error is None

    invalid = reader.validate_python(
        {
            "accountId": "b",
            "error": {
                "type": "invalidSieve",
                "description": (
                    "Capability 'nosuchext' is not supported at line 1, column 10."
                ),
            },
        }
    )
    assert invalid.error is not None
    assert invalid.error.type == "invalidSieve"
    assert invalid.error.description is not None
    assert "nosuchext" in invalid.error.description

    # A blob the server doesn't have: a type the specification doesn't name
    missing = reader.validate_python(
        {"accountId": "b", "error": {"type": "blobNotFound"}}
    )
    assert missing.error is not None
    assert missing.error.type == "blobNotFound"
    assert missing.error.description is None
