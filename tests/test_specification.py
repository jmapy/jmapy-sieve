# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
The examples of RFC 9661, each as a test.

For each request the specification prints, the library builds the same request:
`sent` gives a chain's calls as they go to the server, to compare with the
example's JSON whole. For each response it prints, `read` reads it as the
answers to that chain's calls. The JSON here is copied from the specification,
not written from the library's classes, so a name the library has wrong fails.

The examples are the session object of section 1.2.2, the three of section
2.3.1 (list the scripts, download one, get one with its text) and the six of
section 2.4.1 (upload, create and activate, replace the text, rename and
deactivate, reactivate, deactivate and destroy). The two that are HTTP requests
are compared with what the fake server got from the session. Sections 2.5 and
2.6 print none. Four of them aren't JSON as printed, or don't agree with
themselves: each test says where.
"""

import json
from typing import Any, cast

from jmapy.capability.blob import Blob, BlobCapability, DataSource, UploadObject
from jmapy.capability.core.models import UploadResponse
from jmapy.orm.base import DEFAULT_ACCOUNT, AnyChain, MethodChain
from jmapy.session import JMAPSession
from pydantic import TypeAdapter

from jmapy.capability.sieve import (
    SieveAccountSettings,
    SieveCapability,
    SieveScript,
    SieveSessionSettings,
)
from tests.fakes import SIEVE, FakeSieveServer, StoredBlob, Upload, run

type JSON = dict[str, Any]


def sent(chain: AnyChain, account: str, first: int = 0) -> list[list[object]]:
    """
    Return the calls of `chain` as a request sends them: its methodCalls.

    In `account` where a call names none, as a session fills in. The call ids
    are numbers from `first`, in the result references too, as the examples
    number them through the document: jmapy's own are random, and a client may
    use any (RFC 8620, section 3.2).
    """
    ids = {call.call_id: str(place) for place, call in enumerate(chain.calls, first)}
    return [
        [
            call.method_name,
            {
                # A result reference is the value of an argument named "#..."
                key: {**value, "resultOf": ids[value["resultOf"]]}
                if key.startswith("#")
                else account
                if isinstance(value, DEFAULT_ACCOUNT)
                else value
                for key, value in call.args.items()  # pyright: ignore[reportAny]
            },
            ids[call.call_id],
        ]
        for call in chain.calls
    ]


def read[*Ts](chain: MethodChain[*Ts], responses: list[list[object]]) -> tuple[*Ts]:
    """
    Read an example's responses, its methodResponses, as the answers to `chain`.

    Each is read as the response of the call in its place, so the example must
    answer every call, in order.
    """
    answers: list[object] = []
    for call, response in zip(chain.calls, responses, strict=True):
        name, args, _ = response
        assert name == call.method_name
        answer = cast("object", TypeAdapter(call.resp_cls).validate_python(args))
        answers.append(answer)
    return cast("tuple[*Ts]", tuple(answers))


KEN = "ken"
"""The account of every example."""

TEST1 = "2d647053-dded-418d-917a-63eda3ac8f7b"
"""The script of section 2.3.1."""

TEST1_TEXT = 'require ["fileinto"];\r\nfileinto "INBOX.target";\r\n'
"""Its text, as the download example gives it: 49 octets."""

SCRIPT = "dd1b164f-8cdc-448c-9f54"
"""The script that section 2.4.1 creates, changes and destroys."""

UPLOADED = "Gabcc83e44a6e19991c4568d0b94e1767c83dd123"
"""The blob its text is uploaded as."""

# The answer of both SieveScript/get examples
GOT_TEST1: list[object] = [
    "SieveScript/get",
    {
        "state": "1634915373.240633104-120",
        "list": [
            {
                "id": "2d647053-dded-418d-917a-63eda3ac8f7b",
                "name": "test1",
                "isActive": True,
                "blobId": "S7",
            }
        ],
        "notFound": [],
        "accountId": "ken",
    },
    "0",
]


# Section 1.2.2: the session object.


def test_the_session_object() -> None:
    # As printed it isn't JSON: "..." stands for what is left out, a comma is
    # missing in the blob capability, and one too many follows "externalLists".
    # These are the two objects of urn:ietf:params:jmap:sieve in it, without the
    # "..." that ends "sieveExtensions".
    session = SieveSessionSettings.model_validate(
        {"implementation": "ACME Email Filtering"}
    )
    account = SieveAccountSettings.model_validate(
        {
            "maxSizeScriptName": 512,
            "maxSizeScript": 65536,
            "maxNumberScripts": 5,
            "maxNumberRedirects": None,
            "sieveExtensions": ["fileinto", "imap4flags", "enotify"],
            "notificationMethods": ["mailto"],
            "externalLists": None,
        }
    )

    assert session.implementation == "ACME Email Filtering"
    assert account.max_size_script_name == 512
    assert account.max_size_script == 65536
    assert account.max_number_scripts == 5
    assert account.max_number_redirects is None
    assert account.sieve_extensions == ["fileinto", "imap4flags", "enotify"]
    assert account.notification_methods == ["mailto"]
    assert account.external_lists is None


# Section 2.3.1: SieveScript/get.


def test_list_all_scripts() -> None:
    chain = SieveScript.get()

    ((name, args, call_id),) = sent(chain, KEN)
    # The example leaves "ids" out, and jmapy sends it as null: both ask for
    # every script (RFC 8620, section 5.1). The rest is the example's request.
    assert cast("JSON", args).pop("ids") is None
    assert [name, args, call_id] == ["SieveScript/get", {"accountId": "ken"}, "0"]

    (got,) = read(chain, [GOT_TEST1])
    assert got.account_id == KEN
    assert got.state == "1634915373.240633104-120"
    assert got.not_found == []
    (script,) = got.list
    assert script.id == TEST1
    assert script.name == "test1"
    assert script.is_active is True
    assert script.blob_id == "S7"


def test_download_the_script_content() -> None:
    # GET /jmap/download/ken/S7/test1.siv?accept=application/sieve
    server = FakeSieveServer(account=KEN)
    server.blobs["S7"] = StoredBlob(TEST1_TEXT.encode(), SIEVE)
    ((script,),) = (got.list for got in read(SieveScript.get(), [GOT_TEST1]))

    async def scenario(session: JMAPSession) -> None:
        chunks = [
            chunk
            async for chunk in session.download(
                script,
                name="test1.siv",
                content_type="application/sieve",
            )
        ]
        # Content-Length: 49
        assert b"".join(chunks) == TEST1_TEXT.encode()
        assert len(TEST1_TEXT.encode()) == 49

    run(server, scenario)

    assert server.downloads == [
        "/jmap/download/ken/S7/test1.siv?accept=application/sieve"
    ]


def test_fetch_script_properties_and_content_in_one_request() -> None:
    chain = SieveScript.get(["2d647053-dded-418d-917a-63eda3ac8f7b"]).then(
        # jmapy's hints take `.all.blob_id` for one id, and it is each one
        lambda got: Blob.get(got.list.all.blob_id)  # pyright: ignore[reportArgumentType]
    )

    assert sent(chain, KEN) == [
        [
            "SieveScript/get",
            {
                "accountId": "ken",
                "ids": ["2d647053-dded-418d-917a-63eda3ac8f7b"],
            },
            "0",
        ],
        [
            "Blob/get",
            {
                "accountId": "ken",
                "#ids": {
                    "resultOf": "0",
                    "name": "SieveScript/get",
                    "path": "/list/*/blobId",
                },
            },
            "1",
        ],
    ]

    # The text as the example prints it, in JSON. Its line breaks are escaped
    # twice, so it reads as 53 characters with "\r\n" spelled out, and not the
    # 49 octets that "size" says and the download example sends.
    printed = cast(
        "str",
        json.loads(r'"require [\"fileinto\"];\\r\\nfileinto \"INBOX.target\";\\r\\n"'),
    )
    got, blobs = read(
        chain,
        [
            GOT_TEST1,
            [
                "Blob/get",
                {
                    "list": [{"id": "S7", "data:asText": printed, "size": 49}],
                    "notFound": [],
                    "accountId": "ken",
                },
                "1",
            ],
        ],
    )
    assert [script.blob_id for script in got.list] == ["S7"]
    assert blobs.account_id == KEN
    assert blobs.not_found == []
    (blob,) = blobs.list
    assert blob.id == "S7"
    assert blob.size == 49
    assert blob.data_as_text == printed
    assert len(printed) == 53
    assert printed.replace("\\r\\n", "\r\n") == TEST1_TEXT


# Section 2.4.1: SieveScript/set.


def test_upload_a_script() -> None:
    # POST /jmap/upload/ken/, Content-Type: application/sieve, Content-Length: 98
    #
    # The script requires "imapflags", the name the extension had before
    # RFC 5232 made it "imap4flags", which is what the session object of section
    # 1.2.2 lists. By section 2.2 that server would refuse to store it.
    text = (
        'require "imapflags";\r\n'
        "\r\n"
        'if address :is ["To", "Cc"] "jmap@ietf.org" {\r\n'
        '  setflag "\\\\Flagged";\r\n'
        "}\r\n"
    )
    server = FakeSieveServer(account=KEN)

    async def scenario(session: JMAPSession) -> None:
        uploaded = await session.upload(text.encode(), content_type="application/sieve")
        assert uploaded.account_id == KEN
        assert uploaded.type == "application/sieve"
        assert uploaded.size == 98

    run(server, scenario)

    assert server.uploads == [
        Upload("/jmap/upload/ken/", "application/sieve", text.encode())
    ]
    # The answer, with the comma that is missing after "type" as printed
    answer = UploadResponse.model_validate(
        {
            "accountId": "ken",
            "blobId": "Gabcc83e44a6e19991c4568d0b94e1767c83dd123",
            "type": "application/sieve",
            "size": 98,
        }
    )
    assert answer.account_id == KEN
    assert answer.blob_id == UPLOADED
    assert answer.type == "application/sieve"
    assert answer.size == 98


def test_create_and_activate_a_script() -> None:
    chain = SieveScript.set(
        create={"A": SieveScript(name=None, blob_id=UPLOADED)},
        on_success_activate_script="#A",
    )

    assert sent(chain, KEN) == [
        [
            "SieveScript/set",
            {
                "accountId": "ken",
                "create": {
                    "A": {
                        "name": None,
                        "blobId": "Gabcc83e44a6e19991c4568d0b94e1767c83dd123",
                    }
                },
                "onSuccessActivateScript": "#A",
            },
            "0",
        ]
    ]

    (answer,) = read(
        chain,
        [
            [
                "SieveScript/set",
                {
                    "oldState": "1603741717.50737918-4096",
                    "newState": "1603741751.227268529-4096",
                    "created": {
                        "A": {
                            "id": "dd1b164f-8cdc-448c-9f54",
                            "name": "ken-20201210T171432-0",
                            "blobId": "Sdd1b164f-8cdc-448c-9f54",
                            "isActive": True,
                        }
                    },
                    "updated": {"8abd6f4a-bcb4d-87650-3fcd": {"isActive": False}},
                    "destroyed": None,
                    "notCreated": None,
                    "notUpdated": None,
                    "notDestroyed": None,
                    "accountId": "ken",
                },
                "0",
            ]
        ],
    )
    assert answer.account_id == KEN
    assert answer.old_state == "1603741717.50737918-4096"
    assert answer.new_state == "1603741751.227268529-4096"
    assert answer.created is not None
    created = answer.created["A"]
    assert created.id == SCRIPT
    # The name the server chose, and the script's own blob
    assert created.name == "ken-20201210T171432-0"
    assert created.blob_id == "Sdd1b164f-8cdc-448c-9f54"
    assert created.is_active is True
    # "an existing active script has been deactivated"
    assert answer.updated is not None
    (deactivated,) = answer.updated.values()
    assert list(answer.updated) == ["8abd6f4a-bcb4d-87650-3fcd"]
    assert deactivated is not None
    assert deactivated.is_active is False
    assert answer.destroyed is None
    assert answer.not_created is None
    assert answer.not_updated is None
    assert answer.not_destroyed is None


def test_update_the_script_content_with_blob_upload() -> None:
    chain = Blob.upload(
        {
            "B": UploadObject(
                data=[DataSource.from_text('redirect "ken@example.com"\r\n;')],
                type="application/sieve",
            )
        }
    ).then(SieveScript.set(update={SCRIPT: {SieveScript.blob_id: "#B"}}))

    # As printed, a "{" too many comes before the request's "["
    assert sent(chain, KEN, first=1) == [
        [
            "Blob/upload",
            {
                "accountId": "ken",
                "create": {
                    "B": {
                        "data": [{"data:asText": 'redirect "ken@example.com"\r\n;'}],
                        "type": "application/sieve",
                    }
                },
            },
            "1",
        ],
        [
            "SieveScript/set",
            {
                "accountId": "ken",
                "update": {"dd1b164f-8cdc-448c-9f54": {"blobId": "#B"}},
            },
            "2",
        ],
    ]

    uploaded, answer = read(
        chain,
        [
            [
                "Blob/upload",
                {
                    # RFC 9404's Blob/upload has no states, and its blob no
                    # "blobId": the example has both, and they are passed over
                    "oldState": None,
                    "newState": "1603741700.309607123-0128",
                    "created": {
                        "B": {
                            "id": "G969c83e44a6e10871c4568d0b94e1767c83ddeae",
                            "blobId": "G969c83e44a6e10871c4568d0b94e1767c83ddeae",
                            "type": "application/sieve",
                            "size": 29,
                        }
                    },
                    "notCreated": None,
                    "accountId": "ken",
                },
                "1",
            ],
            [
                "SieveScript/set",
                {
                    "oldState": "1603741751.227268529-4096",
                    "newState": "1603742603.309607868-4096",
                    "created": None,
                    "updated": {"dd1b164f-8cdc-448c-9f54": None},
                    "destroyed": None,
                    "notCreated": None,
                    "notUpdated": None,
                    "notDestroyed": None,
                    "accountId": "ken",
                },
                "2",
            ],
        ],
    )
    assert uploaded.account_id == KEN
    assert uploaded.created is not None
    blob = uploaded.created["B"]
    assert blob.id == "G969c83e44a6e10871c4568d0b94e1767c83ddeae"
    assert blob.type == "application/sieve"
    assert blob.size == len('redirect "ken@example.com"\r\n;') == 29
    assert uploaded.not_created is None
    assert answer.old_state == "1603741751.227268529-4096"
    assert answer.new_state == "1603742603.309607868-4096"
    assert answer.created is None
    assert answer.updated == {SCRIPT: None}


def test_update_the_script_name_and_deactivate_it() -> None:
    chain = SieveScript.set(
        update={SCRIPT: {SieveScript.name: "myscript"}},
        on_success_deactivate_script=True,
    )

    assert sent(chain, KEN, first=3) == [
        [
            "SieveScript/set",
            {
                "accountId": "ken",
                "update": {"dd1b164f-8cdc-448c-9f54": {"name": "myscript"}},
                "onSuccessDeactivateScript": True,
            },
            "3",
        ]
    ]

    (answer,) = read(
        chain,
        [
            [
                "SieveScript/set",
                {
                    "oldState": "1603742603.309607868-4096",
                    "newState": "1603742967.852315428-4096",
                    "created": None,
                    "updated": {"dd1b164f-8cdc-448c-9f54": {"isActive": False}},
                    "destroyed": None,
                    "notCreated": None,
                    "notUpdated": None,
                    "notDestroyed": None,
                    "accountId": "ken",
                },
                "3",
            ]
        ],
    )
    assert answer.old_state == "1603742603.309607868-4096"
    assert answer.new_state == "1603742967.852315428-4096"
    assert answer.updated is not None
    changed = answer.updated[SCRIPT]
    assert changed is not None
    assert changed.is_active is False


def test_reactivate_the_script() -> None:
    chain = SieveScript.set(on_success_activate_script=SCRIPT)

    assert sent(chain, KEN, first=4) == [
        [
            "SieveScript/set",
            {
                "accountId": "ken",
                "onSuccessActivateScript": "dd1b164f-8cdc-448c-9f54",
            },
            "4",
        ]
    ]

    (answer,) = read(
        chain,
        [
            [
                "SieveScript/set",
                {
                    "oldState": "1603742967.852315428-4096",
                    "newState": "1603744460.316617118-4096",
                    "created": None,
                    "updated": {"dd1b164f-8cdc-448c-9f54": {"isActive": True}},
                    "destroyed": None,
                    "notCreated": None,
                    "notUpdated": None,
                    "notDestroyed": None,
                    "accountId": "ken",
                },
                "4",
            ]
        ],
    )
    assert answer.new_state == "1603744460.316617118-4096"
    assert answer.updated is not None
    changed = answer.updated[SCRIPT]
    assert changed is not None
    assert changed.is_active is True


def test_deactivate_and_destroy_the_active_script() -> None:
    # Two calls: an active script can't be destroyed (section 2.4)
    chain = SieveScript.set(on_success_deactivate_script=True).then(
        SieveScript.set(destroy=[SCRIPT])
    )

    assert sent(chain, KEN, first=5) == [
        [
            "SieveScript/set",
            {"accountId": "ken", "onSuccessDeactivateScript": True},
            "5",
        ],
        [
            "SieveScript/set",
            {"accountId": "ken", "destroy": ["dd1b164f-8cdc-448c-9f54"]},
            "6",
        ],
    ]

    deactivated, destroyed = read(
        chain,
        [
            [
                "SieveScript/set",
                {
                    "oldState": "1603744460.316617118-4096",
                    "newState": "1603744637.575375572-4096",
                    "created": None,
                    "updated": {"dd1b164f-8cdc-448c-9f54": {"isActive": False}},
                    "destroyed": None,
                    "notCreated": None,
                    "notUpdated": None,
                    "notDestroyed": None,
                    "accountId": "ken",
                },
                "5",
            ],
            [
                "SieveScript/set",
                {
                    "oldState": "1603744637.575375572-4096",
                    "newState": "1603744637.854390875-4096",
                    "created": None,
                    "updated": None,
                    "destroyed": ["dd1b164f-8cdc-448c-9f54"],
                    "notCreated": None,
                    "notUpdated": None,
                    "notDestroyed": None,
                    "accountId": "ken",
                },
                "6",
            ],
        ],
    )
    assert deactivated.updated is not None
    changed = deactivated.updated[SCRIPT]
    assert changed is not None
    assert changed.is_active is False
    assert deactivated.destroyed is None
    assert destroyed.old_state == deactivated.new_state
    assert destroyed.new_state == "1603744637.854390875-4096"
    assert destroyed.updated is None
    assert destroyed.destroyed == [SCRIPT]
    assert destroyed.not_destroyed is None


def test_the_examples_run_in_a_session_with_both_capabilities() -> None:
    # The requests above are of two capabilities, as their "using" must say
    server = FakeSieveServer(account=KEN)
    script_id = server.add_script("test1", TEST1_TEXT, active=True)

    async def scenario(session: JMAPSession) -> None:
        response = await session.execute(
            SieveScript.get([script_id]).then(
                lambda got: Blob.get(got.list.all.blob_id)  # pyright: ignore[reportArgumentType]
            )
        )
        got, blobs = response.expect_all()
        assert [script.name for script in got.list] == ["test1"]
        assert [blob.content().decode() for blob in blobs.list] == [TEST1_TEXT]

    run(server, scenario, SieveCapability, BlobCapability)

    (request,) = server.api_requests
    assert set(cast("list[str]", request["using"])) >= {
        "urn:ietf:params:jmap:sieve",
        "urn:ietf:params:jmap:blob",
    }
