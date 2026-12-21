# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""What a program does with Sieve scripts, end to end, through the fake server."""

import asyncio
from typing import cast

import pytest
from jmapy.capability.blob import Blob, BlobCapability, DataSource, UploadObject
from jmapy.errors import JMAPYError, JMAPYMethodError
from jmapy.orm import and_, not_
from jmapy.orm.filtering import Comparator, Filter
from jmapy.session import JMAPSession

from jmapy.capability.sieve import SieveCapability, SieveScript
from tests.fakes import ACCOUNT, SIEVE, FakeSieveServer, pushing, run

BOTH = (SieveCapability, BlobCapability)
"""The session a program that sends or reads a script's text in a request has."""

FILING = 'require ["fileinto"];\r\nfileinto "INBOX.target";\r\n'
REDIRECT = 'redirect "ken@example.com"\r\n;'
KEEP = "keep;\r\n"
# No semicolon after the second command
BROKEN = 'require ["fileinto"];\r\nfileinto "INBOX.target"\r\nkeep;\r\n'


def test_upload_a_script_and_make_it_the_active_one(server: FakeSieveServer) -> None:
    # What most programs do: upload the text, then store and activate it
    async def scenario(session: JMAPSession) -> None:
        uploaded = await session.upload(FILING.encode(), content_type=SIEVE)
        assert uploaded.blob_id is not None
        response = await session.execute(
            SieveScript.set(
                create={"new": SieveScript(name="filing", blob_id=uploaded.blob_id)},
                on_success_activate_script="#new",
            )
        )
        answer = response.expect_first()
        assert answer.created is not None
        script = answer.created["new"]
        # "MUST be reported in either the created or updated argument ...
        # including a value of true for the isActive property" (section 2.4)
        assert script.is_active is True
        # The script has a blob of its own
        assert script.blob_id != uploaded.blob_id

        assert server.active == script.id
        assert server.scripts[script.id]["name"] == "filing"
        assert server.text_of(script.id) == FILING
        (upload,) = server.uploads
        assert upload.type == SIEVE
        assert upload.data == FILING.encode()

    run(server, scenario)


def test_store_a_script_in_one_request(server: FakeSieveServer) -> None:
    # With the blob extension the text goes in the same request (section 2.2)
    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            Blob.upload(
                {
                    "text": UploadObject(
                        data=[DataSource.from_text(REDIRECT)],
                        type=SIEVE,
                    )
                }
            ).then(
                SieveScript.set(
                    create={"new": SieveScript(name="forward", blob_id="#text")},
                )
            )
        )
        uploaded, answer = response.expect_all()
        assert uploaded.created is not None
        assert uploaded.created["text"].size == 29
        assert answer.created is not None
        script = answer.created["new"]
        assert script.is_active is False
        assert server.text_of(script.id) == REDIRECT
        assert server.active is None
        assert server.api_requests[-1]["using"] == [
            "urn:ietf:params:jmap:blob",
            "urn:ietf:params:jmap:core",
            "urn:ietf:params:jmap:sieve",
        ]

    run(server, scenario, *BOTH)


def test_blob_methods_need_the_blob_capability(server: FakeSieveServer) -> None:
    # A session started with SieveCapability alone can't send Blob/upload
    async def scenario(session: JMAPSession) -> None:
        chain = Blob.upload({"text": UploadObject(data=[DataSource.from_text(KEEP)])})
        with pytest.raises(JMAPYError, match="wasn't started with"):
            _ = await session.execute(chain)
        assert server.api_requests == []

    run(server, scenario)


def test_the_server_names_a_script_left_unnamed(server: FakeSieveServer) -> None:
    # "optional; default is server dependent" (section 2.1)
    async def scenario(session: JMAPSession) -> None:
        blob_id = server.add_blob(KEEP)
        response = await session.execute(
            SieveScript.set(
                create={
                    "a": SieveScript(blob_id=blob_id),
                    "b": SieveScript(name=None, blob_id=blob_id),
                }
            )
        )
        created = response.expect_first().created
        assert created is not None
        # The server says what it set (RFC 8620, section 5.3)
        assert created["a"].name == server.scripts[created["a"].id]["name"]
        assert created["b"].name == server.scripts[created["b"].id]["name"]
        assert created["a"].name != created["b"].name
        assert server.calls("SieveScript/set")[0]["create"] == {
            "a": {"blobId": blob_id},
            "b": {"name": None, "blobId": blob_id},
        }

    run(server, scenario)


def test_stalwart_says_only_the_id_and_blob_of_a_new_script(
    server: FakeSieveServer,
) -> None:
    # Stalwart leaves the name it chose and isActive out of `created`, so they
    # are read with a get
    server.reports_defaults = False

    async def scenario(session: JMAPSession) -> None:
        blob_id = server.add_blob(KEEP)
        response = await session.execute(
            SieveScript.set(create={"a": SieveScript(blob_id=blob_id)})
        )
        answer = response.expect_first()
        assert answer.created is not None
        created = answer.created["a"]
        assert created.value_of(SieveScript.name) is None
        assert created.value_of(SieveScript.is_active) is None

        response = await session.execute(SieveScript.get([created.id]))
        (script,) = response.expect_first().list
        assert script.name == server.scripts[created.id]["name"]
        assert script.is_active is False

    run(server, scenario)


def test_list_the_scripts_with_their_text(server: FakeSieveServer) -> None:
    # The specification's own example of reading it all in one request (2.3.1)
    filing = server.add_script("filing", FILING, active=True)
    forward = server.add_script("forward", REDIRECT)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.get().then(
                # jmapy's hints take `.all.blob_id` for one id, and it is each one
                lambda got: Blob.get(got.list.all.blob_id)  # pyright: ignore[reportArgumentType]
            )
        )
        got, blobs = response.expect_all()
        assert [(s.id, s.name, s.is_active) for s in got.list] == [
            (filing, "filing", True),
            (forward, "forward", False),
        ]
        text = {blob.id: blob.content().decode() for blob in blobs.list}
        assert [text[script.blob_id] for script in got.list] == [FILING, REDIRECT]
        assert blobs.list[0].size == 49

    run(server, scenario, *BOTH)


def test_download_a_script(server: FakeSieveServer) -> None:
    # The download URL gives what ManageSieve's GETSCRIPT does (section 2.2)
    script_id = server.add_script("filing", FILING)

    async def scenario(session: JMAPSession) -> None:
        (script,) = (
            (await session.execute(SieveScript.get([script_id]))).expect_first().list
        )
        chunks = [
            chunk
            async for chunk in session.download(
                script,
                name="filing.siv",
                content_type=SIEVE,
            )
        ]
        assert b"".join(chunks).decode() == FILING
        (path,) = server.downloads
        assert path.startswith(f"/jmap/download/{ACCOUNT}/{script.blob_id}/filing.siv")

    run(server, scenario)


def test_activating_a_script_deactivates_the_other(server: FakeSieveServer) -> None:
    # "The currently active SieveScript (if any) will be deactivated before
    # activating the specified SieveScript" (section 2.4)
    old = server.add_script("old", KEEP, active=True)
    new = server.add_script("new", FILING)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.set(on_success_activate_script=new)
        )
        answer = response.expect_first()
        assert answer.old_state != answer.new_state
        assert answer.updated is not None
        activated, deactivated = answer.updated[new], answer.updated[old]
        assert activated is not None
        assert deactivated is not None
        assert activated.is_active is True
        assert deactivated.is_active is False
        assert server.active == new
        assert server.calls("SieveScript/set") == [
            {"accountId": ACCOUNT, "onSuccessActivateScript": new}
        ]

    run(server, scenario)


def test_activating_the_active_script_changes_nothing(server: FakeSieveServer) -> None:
    script_id = server.add_script("only", KEEP, active=True)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.set(on_success_activate_script=script_id)
        )
        answer = response.expect_first()
        assert answer.old_state == answer.new_state
        assert answer.updated is not None
        reported = answer.updated[script_id]
        assert reported is not None
        assert reported.is_active is True
        assert server.active == script_id

    run(server, scenario)


def test_deactivate_the_active_script(server: FakeSieveServer) -> None:
    # Sieve processing is off when no script is active (section 2.1)
    script_id = server.add_script("only", KEEP, active=True)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.set(on_success_deactivate_script=True)
        )
        answer = response.expect_first()
        assert answer.updated is not None
        reported = answer.updated[script_id]
        assert reported is not None
        assert reported.is_active is False
        assert server.active is None

        # With none active, and with False, nothing happens
        for deactivate in (True, False):
            response = await session.execute(
                SieveScript.set(on_success_deactivate_script=deactivate)
            )
            answer = response.expect_first()
            assert answer.updated is None
            assert answer.old_state == answer.new_state

    run(server, scenario)


def test_deactivating_comes_before_activating(server: FakeSieveServer) -> None:
    # "If both ... are present in the request, then onSuccessDeactivateScript
    # MUST be processed first" (section 2.4): the script asked for ends active
    old = server.add_script("old", KEEP, active=True)
    new = server.add_script("new", FILING)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.set(
                on_success_activate_script=new,
                on_success_deactivate_script=True,
            )
        )
        updated = response.expect_first().updated
        assert updated is not None
        assert set(updated) == {old, new}
        assert server.active == new

    run(server, scenario)


def test_a_script_the_server_lacks_is_not_activated(server: FakeSieveServer) -> None:
    # "if the id is either invalid or nonexistent, it MUST be ignored, and the
    # currently active SieveScript (if any) will remain as such" (section 2.4)
    script_id = server.add_script("only", KEEP, active=True)

    async def scenario(session: JMAPSession) -> None:
        for unknown in ("nope", "#nope"):
            response = await session.execute(
                SieveScript.set(on_success_activate_script=unknown)
            )
            answer = response.expect_first()
            assert answer.updated is None
            assert answer.old_state == answer.new_state
        assert server.active == script_id

    run(server, scenario)


def test_nothing_is_activated_when_a_change_fails(server: FakeSieveServer) -> None:
    # "if and only if all of the creations, modifications, and destructions
    # (if any) succeed" (section 2.4)
    old = server.add_script("old", KEEP, active=True)
    new = server.add_script("new", FILING)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.set(
                destroy=["nope"],
                on_success_activate_script=new,
            )
        )
        answer = response.expect_first()
        assert answer.not_destroyed is not None
        assert answer.not_destroyed["nope"].type == "notFound"
        assert answer.updated is None
        assert server.active == old

        response = await session.execute(
            SieveScript.set(
                update={"nope": {SieveScript.name: "x"}},
                on_success_deactivate_script=True,
            )
        )
        answer = response.expect_first()
        assert answer.not_updated is not None
        assert answer.not_updated["nope"].type == "notFound"
        assert server.active == old

    run(server, scenario)


def test_stalwart_016_activates_without_saying_so(server: FakeSieveServer) -> None:
    # On Stalwart 0.16 a set that activates reports nothing of it in `updated`
    # and keeps the state, so a program asks which script is active
    server.reports_activation = False
    old = server.add_script("old", KEEP, active=True)
    new = server.add_script("new", FILING)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.set(on_success_activate_script=new).then(
                SieveScript.query(filter=SieveScript.active())
            )
        )
        answer, found = response.expect_all()
        assert answer.updated is None
        assert answer.old_state == answer.new_state
        assert found.ids == [new]
        assert server.scripts[old]["isActive"] is False

        # With a change in the same call, that is all `updated` tells
        response = await session.execute(
            SieveScript.set(
                update={new: {SieveScript.name: "newer"}},
                on_success_activate_script=old,
            )
        )
        assert response.expect_first().updated == {new: None}
        assert server.active == old

        # A script the call creates is told as active, and the other isn't told
        response = await session.execute(
            SieveScript.set(
                create={"a": SieveScript(blob_id=server.add_blob(KEEP))},
                on_success_activate_script="#a",
            )
        )
        answer = response.expect_first()
        assert answer.created is not None
        assert answer.created["a"].is_active is True
        assert answer.updated is None
        assert server.active == answer.created["a"].id

    run(server, scenario)


def test_rename_a_script(server: FakeSieveServer) -> None:
    script_id = server.add_script("old name", KEEP, active=True)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.set(update={script_id: {SieveScript.name: "new name"}})
        )
        answer = response.expect_first()
        assert answer.updated is not None
        # Nothing the server set: the id maps to null (RFC 8620, section 5.3)
        assert answer.updated[script_id] is None
        assert server.scripts[script_id]["name"] == "new name"
        assert server.active == script_id

        # A null name leaves the name alone, as Stalwart has it
        response = await session.execute(
            SieveScript.set(update={script_id: {SieveScript.name: None}})
        )
        assert response.expect_first().updated == {script_id: None}
        assert server.scripts[script_id]["name"] == "new name"

    run(server, scenario)


def test_replace_the_text_of_a_script(server: FakeSieveServer) -> None:
    # The specification's own example, with Blob/upload (section 2.4.1)
    script_id = server.add_script("filing", FILING, active=True)

    async def scenario(session: JMAPSession) -> None:
        old_blob = cast("str", server.scripts[script_id]["blobId"])
        response = await session.execute(
            Blob.upload(
                {"B": UploadObject(data=[DataSource.from_text(REDIRECT)], type=SIEVE)}
            ).then(SieveScript.set(update={script_id: {SieveScript.blob_id: "#B"}}))
        )
        _, answer = response.expect_all()
        assert answer.updated is not None
        updated = answer.updated[script_id]
        # The script's new blob, which the server chose
        assert updated is not None
        assert updated.blob_id == server.scripts[script_id]["blobId"]
        assert updated.blob_id != old_blob
        assert server.text_of(script_id) == REDIRECT
        # Still the active one
        assert server.active == script_id

    run(server, scenario, *BOTH)


def test_a_name_in_use_is_refused(server: FakeSieveServer) -> None:
    # "the server MUST reject the request with an alreadyExists SetError. An
    # existingId property ... MUST be included" (section 2.4)
    taken = server.add_script("filing", FILING)
    other = server.add_script("other", KEEP)

    async def scenario(session: JMAPSession) -> None:
        blob_id = server.add_blob(KEEP)
        response = await session.execute(
            SieveScript.set(
                create={"new": SieveScript(name="filing", blob_id=blob_id)},
                update={
                    other: {SieveScript.name: "filing"},
                    # Its own name is no clash
                    taken: {SieveScript.name: "filing"},
                },
            )
        )
        answer = response.expect_first()
        assert answer.not_created is not None
        assert answer.not_created["new"].type == "alreadyExists"
        assert answer.not_created["new"].existing_id == taken
        assert answer.not_updated is not None
        assert answer.not_updated[other].type == "alreadyExists"
        assert answer.not_updated[other].existing_id == taken
        assert answer.updated == {taken: None}
        assert len(server.scripts) == 2

    run(server, scenario)


@pytest.mark.parametrize(
    "name",
    [
        # "at least 1 character in length" (section 2.1)
        "",
        # "servers MUST reject names that contain any of the following Unicode
        # characters: U+0000-U+001F, U+007F-U+009F, U+2028, or U+2029"
        "a\u0000b",
        "tab\there",
        "a\u007fb",
        "a\u0085b",
        "a\u2028b",
        "a\u2029b",
        # "subject to the maximum size given in the capability object", in
        # octets: 257 characters of two
        "é" * 257,
    ],
)
def test_a_name_the_server_cannot_keep_is_refused(
    server: FakeSieveServer,
    name: str,
) -> None:
    script_id = server.add_script("fine", KEEP)

    async def scenario(session: JMAPSession) -> None:
        blob_id = server.add_blob(KEEP)
        response = await session.execute(
            SieveScript.set(
                create={"new": SieveScript(name=name, blob_id=blob_id)},
                update={script_id: {SieveScript.name: name}},
            )
        )
        answer = response.expect_first()
        assert answer.not_created is not None
        assert answer.not_created["new"].type == "invalidProperties"
        assert answer.not_created["new"].properties == ["name"]
        assert answer.not_updated is not None
        assert answer.not_updated[script_id].properties == ["name"]
        assert [s["name"] for s in server.scripts.values()] == ["fine"]

    run(server, scenario)


def test_the_longest_name_is_kept(server: FakeSieveServer) -> None:
    async def scenario(session: JMAPSession) -> None:
        limit = session.capability(SieveCapability).account_settings(ACCOUNT)
        name = "n" * limit.max_size_script_name
        blob_id = server.add_blob(KEEP)
        response = await session.execute(
            SieveScript.set(create={"new": SieveScript(name=name, blob_id=blob_id)})
        )
        assert response.expect_first().created is not None
        assert [s["name"] for s in server.scripts.values()] == [name]

    run(server, scenario)


def test_text_that_is_not_sieve_is_refused(server: FakeSieveServer) -> None:
    # invalidSieve, for create and update, whose description "SHOULD contain a
    # specific error message giving at least the line number of the first
    # error" (section 2.4)
    script_id = server.add_script("filing", FILING)

    async def scenario(session: JMAPSession) -> None:
        blob_id = server.add_blob(BROKEN)
        response = await session.execute(
            SieveScript.set(
                create={"new": SieveScript(name="broken", blob_id=blob_id)},
                update={script_id: {SieveScript.blob_id: blob_id}},
            )
        )
        answer = response.expect_first()
        assert answer.not_created is not None
        refused = answer.not_created["new"]
        assert refused.type == "invalidSieve"
        assert refused.description is not None
        assert refused.description.startswith("line 3:")
        assert answer.not_updated is not None
        assert answer.not_updated[script_id].type == "invalidSieve"
        assert list(server.scripts) == [script_id]
        assert server.text_of(script_id) == FILING

    run(server, scenario)


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        # "A script MUST NOT contain any require statement(s) mentioning Sieve
        # capability strings not present in the capability object" (section 2.2)
        (b'require ["fileinto", "nosuchext"];\r\nkeep;\r\n', '"nosuchext"'),
        (b'keep;\r\nrequire "nosuchext";\r\n', "line 2"),
        # A command of an extension the script doesn't require
        (b'fileinto "INBOX.target";\r\n', "fileinto"),
        # "A script MUST be UTF-8 content of at least 1 character" (section 2.2)
        (b"", "empty"),
        (b"\xff\xfe keep;", "UTF-8"),
    ],
)
def test_content_the_server_cannot_run_is_refused(
    server: FakeSieveServer,
    content: bytes,
    problem: str,
) -> None:
    async def scenario(session: JMAPSession) -> None:
        blob_id = server.add_blob(content)
        response = await session.execute(
            SieveScript.set(create={"new": SieveScript(blob_id=blob_id)}).then(
                SieveScript.validate(blob_id)
            )
        )
        answer, validation = response.expect_all()
        assert answer.not_created is not None
        refused = answer.not_created["new"]
        assert refused.type == "invalidSieve"
        assert problem in (refused.description or "")
        # SieveScript/validate says the same of it (section 2.6)
        assert validation.error is not None
        assert validation.error.type == "invalidSieve"
        assert validation.error.description == refused.description
        assert server.scripts == {}

    run(server, scenario)


def test_a_script_over_the_size_limit_is_refused(server: FakeSieveServer) -> None:
    # "its size exceeds the maxSizeScript limit ... a tooLarge SetError", for
    # create and update (section 2.4)
    server.settings["maxSizeScript"] = len(FILING)
    script_id = server.add_script("filing", FILING)

    async def scenario(session: JMAPSession) -> None:
        limit = session.capability(SieveCapability).account_settings(ACCOUNT)
        assert limit.max_size_script == 49
        fits = server.add_blob(FILING)
        too_big = server.add_blob(FILING + KEEP)
        response = await session.execute(
            SieveScript.set(
                create={
                    "fits": SieveScript(name="fits", blob_id=fits),
                    "big": SieveScript(name="big", blob_id=too_big),
                },
                update={script_id: {SieveScript.blob_id: too_big}},
            ).then(SieveScript.validate(too_big))
        )
        answer, validation = response.expect_all()
        assert answer.created is not None
        assert set(answer.created) == {"fits"}
        assert answer.not_created is not None
        assert answer.not_created["big"].type == "tooLarge"
        assert answer.not_updated is not None
        assert answer.not_updated[script_id].type == "tooLarge"
        assert server.text_of(script_id) == FILING
        # As Stalwart answers a validate of one
        assert validation.error is not None
        assert validation.error.type == "invalidSieve"

    run(server, scenario)


def test_a_script_too_many_is_refused(server: FakeSieveServer) -> None:
    # "it would exceed the maxNumberScripts limit ... an overQuota SetError"
    # (section 2.4)
    server.settings["maxNumberScripts"] = 2
    _ = server.add_script("first", KEEP)

    async def scenario(session: JMAPSession) -> None:
        blob_id = server.add_blob(KEEP)
        response = await session.execute(
            SieveScript.set(
                create={
                    "second": SieveScript(name="second", blob_id=blob_id),
                    "third": SieveScript(name="third", blob_id=blob_id),
                }
            )
        )
        answer = response.expect_first()
        assert answer.created is not None
        assert set(answer.created) == {"second"}
        assert answer.not_created is not None
        assert answer.not_created["third"].type == "overQuota"
        assert len(server.scripts) == 2

    run(server, scenario)


def test_an_account_without_limits_takes_any_script(server: FakeSieveServer) -> None:
    # "or null for no limit" (section 1.2.1)
    server.settings["maxSizeScript"] = None
    server.settings["maxNumberScripts"] = None

    async def scenario(session: JMAPSession) -> None:
        limit = session.capability(SieveCapability).account_settings(ACCOUNT)
        assert limit.max_size_script is None
        assert limit.max_number_scripts is None
        blob_id = server.add_blob("# a long comment\r\n" * 40_000 + KEEP)
        response = await session.execute(
            SieveScript.set(
                create={"big": SieveScript(name="big", blob_id=blob_id)}
            ).then(SieveScript.validate(blob_id))
        )
        answer, validation = response.expect_all()
        assert answer.created is not None
        assert validation.error is None

    run(server, scenario)


def test_a_blob_the_server_lacks_is_refused(server: FakeSieveServer) -> None:
    # "Script content must first be uploaded" (section 2.4)
    script_id = server.add_script("filing", FILING)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.set(
                create={"new": SieveScript(name="new", blob_id="nope")},
                update={script_id: {SieveScript.blob_id: "#nope"}},
            )
        )
        answer = response.expect_first()
        assert answer.not_created is not None
        assert answer.not_created["new"].type == "invalidProperties"
        assert answer.not_created["new"].properties == ["blobId"]
        assert answer.not_updated is not None
        assert answer.not_updated[script_id].properties == ["blobId"]

    run(server, scenario)


def test_is_active_cannot_be_set_as_a_property(server: FakeSieveServer) -> None:
    # isActive is server-set (section 2.1): only the on_success_ arguments
    # change it. Stalwart acts on such a patch; another server needn't.
    script_id = server.add_script("filing", FILING)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.set(update={script_id: {"isActive": True}})
        )
        answer = response.expect_first()
        assert answer.not_updated is not None
        assert answer.not_updated[script_id].type == "invalidProperties"
        assert answer.not_updated[script_id].properties == ["isActive"]
        assert server.active is None

    run(server, scenario)


def test_the_active_script_cannot_be_destroyed(server: FakeSieveServer) -> None:
    # "The active SieveScript MUST NOT be destroyed unless it is first
    # deactivated in a separate SieveScript/set method call" (section 2.4)
    active = server.add_script("active", FILING, active=True)
    idle = server.add_script("idle", KEEP)

    async def scenario(session: JMAPSession) -> None:
        # Not even with the deactivation in the same call
        response = await session.execute(
            SieveScript.set(
                destroy=[active],
                on_success_deactivate_script=True,
            )
        )
        answer = response.expect_first()
        assert answer.not_destroyed is not None
        assert answer.not_destroyed[active].type == "sieveIsActive"
        assert answer.destroyed is None
        assert server.active == active

        # Two calls, which one request may hold (section 2.4.1)
        response = await session.execute(
            SieveScript.set(on_success_deactivate_script=True).then(
                SieveScript.set(destroy=[active, idle])
            )
        )
        deactivated, destroyed = response.expect_all()
        assert deactivated.updated is not None
        assert destroyed.destroyed == [active, idle]
        assert server.scripts == {}

    run(server, scenario)


def test_a_set_in_another_state_does_nothing(server: FakeSieveServer) -> None:
    script_id = server.add_script("filing", FILING)

    async def scenario(session: JMAPSession) -> None:
        state = (await session.execute(SieveScript.get())).expect_first().state
        _ = server.add_script("another", KEEP)
        response = await session.execute(
            SieveScript.set(
                if_in_state=state,
                destroy=[script_id],
                on_success_activate_script=script_id,
            )
        )
        with pytest.raises(JMAPYMethodError) as error:
            _ = response.expect_first()
        assert error.value.type == "stateMismatch"
        assert script_id in server.scripts
        assert server.active is None

    run(server, scenario)


def test_check_a_script_before_storing_it(server: FakeSieveServer) -> None:
    # SieveScript/validate, as ManageSieve's CHECKSCRIPT (section 2.6)
    async def scenario(session: JMAPSession) -> None:
        good = await session.upload(FILING.encode(), content_type=SIEVE)
        bad = await session.upload(BROKEN.encode(), content_type=SIEVE)
        assert good.blob_id is not None
        assert bad.blob_id is not None
        response = await session.execute(
            SieveScript.validate(good.blob_id).then(SieveScript.validate(bad.blob_id))
        )
        valid, invalid = response.expect_all()
        assert valid.account_id == ACCOUNT
        assert valid.error is None
        assert invalid.error is not None
        assert invalid.error.type == "invalidSieve"
        assert invalid.error.description is not None
        assert invalid.error.description.startswith("line 3:")
        # Nothing was stored
        assert server.scripts == {}
        assert server.calls("SieveScript/validate") == [
            {"accountId": ACCOUNT, "blobId": good.blob_id},
            {"accountId": ACCOUNT, "blobId": bad.blob_id},
        ]

    run(server, scenario)


def test_validate_needs_a_blob_the_server_has(server: FakeSieveServer) -> None:
    # Stalwart answers a blob it can't find with an error of its own, and takes
    # no "#" creation id here: the blob is uploaded in an earlier request
    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            Blob.upload(
                {"B": UploadObject(data=[DataSource.from_text(KEEP)], type=SIEVE)}
            ).then(SieveScript.validate("#B"))
        )
        uploaded, validation = response.expect_all()
        assert validation.error is not None
        assert validation.error.type == "blobNotFound"

        assert uploaded.created is not None
        response = await session.execute(SieveScript.validate(uploaded.created["B"].id))
        assert response.expect_first().error is None

    run(server, scenario, *BOTH)


def test_find_scripts(server: FakeSieveServer) -> None:
    # The filters and sorts of SieveScript/query (section 2.5)
    spam = server.add_script("Spam rules", KEEP)
    lists = server.add_script("lists", FILING, active=True)
    work = server.add_script("work rules", REDIRECT)

    async def scenario(session: JMAPSession) -> None:
        async def find(
            condition: Filter | None = None,
            sort: list[Comparator] | None = None,
        ) -> list[str]:
            chain = SieveScript.query(filter=condition, sort=sort)
            return (await session.execute(chain)).expect_first().ids

        # "The SieveScript name property contains the given string"
        assert await find(SieveScript.name_contains("rules")) == [spam, work]
        assert await find(SieveScript.name_contains("ist")) == [lists]
        assert await find(SieveScript.name_contains("nothing")) == []
        # "must be identical to the value given"
        assert await find(SieveScript.active()) == [lists]
        assert await find(SieveScript.active(is_active=False)) == [spam, work]
        assert await find(not_(SieveScript.name_contains("rules"))) == [lists]
        assert await find(
            and_(SieveScript.name_contains("s"), SieveScript.active(is_active=False))
        ) == [spam, work]
        # "The following SieveScript properties MUST be supported for sorting"
        assert await find(sort=[Comparator("name")]) == [lists, spam, work]
        assert await find(sort=[Comparator("name", is_ascending=False)]) == [
            work,
            spam,
            lists,
        ]
        assert await find(sort=[Comparator("isActive"), Comparator("name")]) == [
            spam,
            work,
            lists,
        ]

        response = await session.execute(
            SieveScript.query(
                sort=[SieveScript.name],
                position=1,
                limit=1,
                calculate_total=True,
            )
        )
        page = response.expect_first()
        assert page.ids == [spam]
        assert page.position == 1
        assert page.total == 3

    run(server, scenario)


def test_what_the_query_does_not_support_is_refused(server: FakeSieveServer) -> None:
    async def scenario(session: JMAPSession) -> None:
        # Only name and isActive filter and sort (section 2.5)
        response = await session.execute(
            SieveScript.query(filter=SieveScript.blob_id == "S1")
        )
        with pytest.raises(JMAPYMethodError) as error:
            _ = response.expect_first()
        assert error.value.type == "unsupportedFilter"

        response = await session.execute(SieveScript.query(sort=[Comparator("blobId")]))
        with pytest.raises(JMAPYMethodError) as error:
            _ = response.expect_first()
        assert error.value.type == "unsupportedSort"

    run(server, scenario)


def test_the_vacation_response_is_a_script_of_its_own(server: FakeSieveServer) -> None:
    # A server that keeps the VacationResponse among the scripts lets it be
    # fetched and activated, not changed or destroyed (section 4)
    vacation = server.add_vacation_script(active=False)
    filing = server.add_script("filing", FILING, active=True)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(SieveScript.get([vacation]))
        (script,) = response.expect_first().list
        assert script.name == "vacation"
        assert script.is_active is False

        # "MUST allow ... to be activated or deactivated via the
        # onSuccessActivateScript argument"
        response = await session.execute(
            SieveScript.set(on_success_activate_script=vacation)
        )
        assert set(response.expect_first().updated or {}) == {vacation, filing}
        assert server.active == vacation

        # "MUST NOT allow ... to be destroyed or have its content updated ...
        # Any such request MUST be rejected with a forbidden SetError"
        blob_id = server.add_blob(KEEP)
        response = await session.execute(
            SieveScript.set(
                on_success_deactivate_script=True,
            ).then(
                SieveScript.set(
                    update={vacation: {SieveScript.blob_id: blob_id}},
                    destroy=[vacation],
                )
            )
        )
        _, answer = response.expect_all()
        assert answer.not_updated is not None
        assert answer.not_updated[vacation].type == "forbidden"
        assert "VacationResponse/set" in (
            answer.not_updated[vacation].description or ""
        )
        assert answer.not_destroyed is not None
        assert answer.not_destroyed[vacation].type == "forbidden"
        assert vacation in server.scripts
        assert "vacation" in server.text_of(vacation)

    run(server, scenario)


def test_hear_of_a_change_another_client_makes(server: FakeSieveServer) -> None:
    # SieveScript is a type that sends state changes (section 6.2). There is no
    # SieveScript/changes to ask what changed, so the scripts are fetched again.
    first = server.add_script("first", KEEP, active=True)

    async def scenario(session: JMAPSession) -> None:
        async with session.state_changes(SieveScript) as changes:
            await pushing(session)
            second = server.add_script("second", FILING)
            async with asyncio.timeout(5):
                change = await anext(changes)
            assert change.changed == {ACCOUNT: {"SieveScript": "2"}}
            response = await session.execute(SieveScript.get())
            got = response.expect_first()
            assert got.state == "2"
            assert [script.id for script in got.list] == [first, second]
        assert server.event_requests[0]["types"] == "SieveScript"

    run(server, scenario)


def test_a_method_the_specification_lacks_is_unknown(server: FakeSieveServer) -> None:
    # RFC 9661 defines no SieveScript/changes, and jmapy-sieve offers none
    assert not hasattr(SieveScript, "changes")
    assert not hasattr(SieveScript, "query_changes")
    assert not hasattr(SieveScript, "copy")
    assert server.scripts == {}
