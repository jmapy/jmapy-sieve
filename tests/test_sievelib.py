# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""Scripts built with sievelib: what is sent for one, and what the server keeps."""

from typing import cast

import pytest
from jmapy.capability.blob import BlobCapability
from jmapy.orm.base import DEFAULT
from jmapy.session import JMAPSession
from sievelib.factory import FiltersSet

from jmapy.capability.sieve import SieveCapability, SieveScript
from jmapy.capability.sieve.sievelib import (
    SIEVE_TYPE,
    create_script,
    download_script,
    parse_script,
    replace_script,
    script_blob,
    script_text,
    upload_script,
)
from tests.fakes import ACCOUNT, FakeSieveServer, run

BOTH = (SieveCapability, BlobCapability)

# What sievelib writes for `filing()`, with the line breaks of RFC 5228
FILING = (
    'require ["fileinto"];\r\n'
    "\r\n"
    "# Filter: lists\r\n"
    'if anyof (header :contains "List-Id" "jmap") {\r\n'
    '    fileinto "Lists";\r\n'
    "}\r\n"
)
# The blob Blob/upload is asked to make of it (RFC 9404, section 4.1)
FILING_BLOB = {"data": [{"data:asText": FILING}], "type": "application/sieve"}


def add_rule(
    filters: FiltersSet,
    name: str,
    condition: tuple[str, ...],
    action: tuple[str, ...],
) -> None:
    """Add the rule `name` to `filters`: one condition, one action."""
    # sievelib's hints don't say what the tuples hold
    filters.addfilter(name, [condition], [action])  # pyright: ignore[reportUnknownMemberType]


def filing(name: str = "filing") -> FiltersSet:
    """Give a set of one rule, that files a mailing list's messages."""
    filters = FiltersSet(name)
    add_rule(filters, "lists", ("List-Id", ":contains", "jmap"), ("fileinto", "Lists"))
    return filters


def discarding() -> FiltersSet:
    """Give a set of one rule that needs no extension."""
    filters = FiltersSet("quiet")
    add_rule(filters, "offers", ("Subject", ":contains", "offer"), ("discard",))
    return filters


# The script's text.


def test_the_text_has_the_line_breaks_of_sieve() -> None:
    # sievelib ends its lines with LF, and Sieve's end with CRLF (RFC 5228, 2.2)
    assert "\r" not in str(filing())
    assert script_text(filing()) == FILING


def test_an_empty_set_is_no_script() -> None:
    # "MUST contain at least one character" (RFC 9661, section 2.2)
    with pytest.raises(ValueError, match="'nothing' is empty"):
        _ = script_text(FiltersSet("nothing"))


def test_the_blob_is_of_the_sieve_type() -> None:
    assert SIEVE_TYPE == "application/sieve"
    assert script_blob(filing()).to_dict() == FILING_BLOB


# What is sent.


def test_create_script_sends_the_text_and_the_script_together() -> None:
    upload, create = create_script(filing()).calls

    assert upload.method_name == "Blob/upload"
    assert upload.args == {
        "accountId": DEFAULT,
        "create": {"script-blob": FILING_BLOB},
    }
    assert create.method_name == "SieveScript/set"
    assert create.args == {
        "accountId": DEFAULT,
        # Named as the set is, from the blob of the call before
        "create": {"script": {"name": "filing", "blobId": "#script-blob"}},
    }


def test_create_script_takes_a_name_of_its_own() -> None:
    _, create = create_script(filing(), "lists").calls

    assert create.args["create"] == {
        "script": {"name": "lists", "blobId": "#script-blob"}
    }


def test_create_script_leaves_an_unnamed_set_for_the_server_to_name() -> None:
    # "If not, the server MUST assign a name" (RFC 9661, section 2.1)
    _, create = create_script(filing("")).calls

    assert create.args["create"] == {"script": {"name": None, "blobId": "#script-blob"}}


def test_create_script_activates_what_it_creates() -> None:
    upload, create = create_script(
        filing(),
        activate=True,
        creation_id="mine",
        account_id="a2",
    ).calls

    assert upload.args == {"accountId": "a2", "create": {"mine-blob": FILING_BLOB}}
    assert create.args == {
        "accountId": "a2",
        "create": {"mine": {"name": "filing", "blobId": "#mine-blob"}},
        # A creation id, with "#" before it (RFC 9661, section 2.4)
        "onSuccessActivateScript": "#mine",
    }


def test_replace_script_sends_the_text_and_the_update_together() -> None:
    upload, update = replace_script("s1", filing()).calls

    assert upload.method_name == "Blob/upload"
    assert upload.args == {
        "accountId": DEFAULT,
        "create": {"script-blob": FILING_BLOB},
    }
    assert update.method_name == "SieveScript/set"
    assert update.args == {
        "accountId": DEFAULT,
        "update": {"s1": {"blobId": "#script-blob"}},
    }


def test_replace_script_in_an_account_with_ids_of_its_own() -> None:
    upload, update = replace_script(
        "s1",
        filing(),
        creation_id="mine",
        account_id="a2",
    ).calls

    assert upload.args == {"accountId": "a2", "create": {"mine-blob": FILING_BLOB}}
    assert update.args == {
        "accountId": "a2",
        "update": {"s1": {"blobId": "#mine-blob"}},
    }


# Through the server.


def test_store_a_set_and_make_it_the_active_script(server: FakeSieveServer) -> None:
    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(create_script(filing(), activate=True))
        blobs, scripts = response.expect_all()
        assert blobs.created is not None
        assert blobs.created["script-blob"].type == SIEVE_TYPE
        assert scripts.created is not None
        script = scripts.created["script"]
        assert script.is_active is True

        assert server.active == script.id
        assert server.scripts[script.id]["name"] == "filing"
        assert server.text_of(script.id) == FILING

    run(server, scenario, *BOTH)


def test_store_two_sets_in_one_request(server: FakeSieveServer) -> None:
    # Creation ids are the whole request's (RFC 8620, section 5.3)
    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            create_script(filing(), creation_id="filing").then(
                create_script(discarding(), creation_id="quiet")
            )
        )
        _, first, _, second = response.expect_all()
        assert first.created is not None
        assert second.created is not None

        assert {
            server.scripts[created.id]["name"]: server.text_of(created.id)
            for created in (first.created["filing"], second.created["quiet"])
        } == {"filing": FILING, "quiet": script_text(discarding())}

    run(server, scenario, *BOTH)


def test_a_set_that_needs_what_the_server_lacks(server: FakeSieveServer) -> None:
    # sievelib knows more extensions than this server: it is the server that says
    server.settings["sieveExtensions"] = ["envelope"]

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(create_script(filing()))
        _, scripts = response.expect_all()
        assert scripts.created is None
        assert scripts.not_created is not None
        error = scripts.not_created["script"]
        assert error.type == "invalidSieve"
        assert error.description is not None
        assert "fileinto" in error.description
        assert server.scripts == {}

    run(server, scenario, *BOTH)


def test_replace_the_text_of_a_script_with_a_set(server: FakeSieveServer) -> None:
    script_id = server.add_script("filing", "keep;\r\n", active=True)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(replace_script(script_id, filing()))
        _, scripts = response.expect_all()
        assert scripts.updated is not None
        assert script_id in scripts.updated

        # The same script, with the new text
        assert server.text_of(script_id) == FILING
        assert server.scripts[script_id]["name"] == "filing"
        assert server.active == script_id

    run(server, scenario, *BOTH)


def test_upload_a_set_and_have_the_server_check_it(server: FakeSieveServer) -> None:
    # The upload URL needs no blob extension (RFC 8620, section 6.1)
    async def scenario(session: JMAPSession) -> None:
        uploaded = await upload_script(session, filing())
        assert uploaded.blob_id is not None
        assert uploaded.type == SIEVE_TYPE
        (upload,) = server.uploads
        assert upload.path == f"/jmap/upload/{ACCOUNT}/"
        assert upload.type == SIEVE_TYPE
        assert upload.data == FILING.encode()

        response = await session.execute(SieveScript.validate(uploaded.blob_id))
        assert response.expect_first().error is None
        # Checked, and not stored (RFC 9661, section 2.6)
        assert server.scripts == {}

    run(server, scenario)


def test_upload_a_set_to_an_account_named(server: FakeSieveServer) -> None:
    # The session names no account for Sieve, and the program does
    del server.primary_accounts[SieveCapability.URN]

    async def scenario(session: JMAPSession) -> None:
        with pytest.raises(ValueError, match="no primary account for Sieve"):
            _ = await upload_script(session, filing())
        assert server.uploads == []

        uploaded = await upload_script(session, filing(), ACCOUNT)
        assert uploaded.account_id == ACCOUNT
        assert [upload.data for upload in server.uploads] == [FILING.encode()]

    run(server, scenario)


# From a script back to a set.


@pytest.mark.parametrize("content", [FILING, FILING.encode()])
def test_parse_a_script_into_a_set(content: bytes | str) -> None:
    filters = parse_script(content, "filing")

    assert filters.name == "filing"
    assert [rule["name"] for rule in filters.filters] == ["lists"]
    assert script_text(filters) == FILING


def test_a_parsed_script_is_unnamed_unless_named() -> None:
    assert parse_script("keep;\r\n").name == ""


def test_a_script_sievelib_cannot_read() -> None:
    # No semicolon after the first command
    with pytest.raises(ValueError, match="can't read the script: line 2: "):
        _ = parse_script('redirect "ken@example.com"\r\nkeep;\r\n')


def test_change_a_script_the_server_has(server: FakeSieveServer) -> None:
    script_id = server.add_script("filing", FILING, active=True)

    async def scenario(session: JMAPSession) -> None:
        got = (await session.execute(SieveScript.get([script_id]))).expect_first()
        (script,) = got.list
        filters = await download_script(session, script)
        assert filters.name == "filing"
        assert script_text(filters) == FILING
        blob_id = cast("str", server.scripts[script_id]["blobId"])
        assert server.downloads == [
            f"/jmap/download/{ACCOUNT}/{blob_id}/{blob_id}?accept=application/sieve"
        ]

        add_rule(filters, "offers", ("Subject", ":contains", "offer"), ("discard",))
        response = await session.execute(replace_script(script.id, filters))
        _ = response.expect_all()

        assert server.text_of(script_id) == (
            f"{FILING}"
            "# Filter: offers\r\n"
            'if anyof (header :contains "Subject" "offer") {\r\n'
            "    discard;\r\n"
            "}\r\n"
        )
        assert server.active == script_id

    run(server, scenario, *BOTH)


def test_download_a_script_whose_name_was_not_asked_for(
    server: FakeSieveServer,
) -> None:
    script_id = server.add_script("filing", FILING)

    async def scenario(session: JMAPSession) -> None:
        got = (
            await session.execute(
                SieveScript.get([script_id], properties=[SieveScript.blob_id])
            )
        ).expect_first()
        (script,) = got.list
        filters = await download_script(session, script, ACCOUNT)

        assert filters.name == ""
        assert script_text(filters) == FILING

    run(server, scenario)
