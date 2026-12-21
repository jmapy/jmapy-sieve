# Copyright (c) 2026 Nathan Zilora
# SPDX-License-Identifier: MIT

"""
A fake JMAP server for the scenario tests, with the Sieve capability.

`FakeSieveServer` keeps one account's Sieve scripts and blobs in memory. `serve`
runs it on 127.0.0.1, so jmapy's own session, request, upload and download code
sends it the requests this library builds, as it would to a real server. Like a
real server it wants basic auth on every endpoint, refuses a method whose
capability the request doesn't name in `using`, and refuses arguments,
properties, filters and sorts it doesn't know, so a misspelt property name
fails a test. It pushes each change of state over its event source.

It answers:

- SieveScript/get, /query, /set and /validate (RFC 9661, sections 2.3 to 2.6),
  with the rules of sections 2.1, 2.2, 2.4 and 4. There is no
  SieveScript/changes or /queryChanges, as the specification has none;
- the upload and download URLs (RFC 8620, sections 6.1 and 6.2), and of the
  blob extension Blob/upload and Blob/get (RFC 9404, sections 4.1 and 4.2), as
  far as scripts need them: a script's text is a blob (RFC 9661, section 2.2).

Whether a script is valid Sieve is sievelib's parser's say, which knows fewer
extensions than a mail server: `sieveExtensions` lists those it does.

Where the specification leaves a choice, it does as Stalwart 1.3 was seen to
(December 2026):

- a script's `blobId` is a new blob's, not the uploaded one's, as in the
  specification's examples too;
- a script left unnamed is given a name, and a null name in an update leaves
  the name as it is;
- the `name` filter and sort disregard case;
- any update of the vacation response's script is `forbidden`, a rename too;
- SieveScript/validate of a blob it doesn't have answers with the error
  `blobNotFound`, and it resolves no "#" creation id;
- SieveScript/query says `canCalculateChanges`, though nothing calculates them.

Where Stalwart departs from the specification, it follows the specification:

- it refuses a name that is empty or has a control character (section 2.1),
  `isActive` in a create or an update (server-set), an empty script (2.2),
  and destroying the vacation response's script (4). Stalwart accepts each;
- `created` has what the server set (RFC 8620, section 5.3): the name it
  chose, and `isActive`. Stalwart sends only `id` and `blobId`, which
  `reports_defaults = False` does;
- a /set that activates or deactivates reports it in `updated` and moves the
  state (section 2.4). Stalwart 0.16 tells it only of a script the same call
  created, which `reports_activation = False` does.
"""

import asyncio
import base64
import binascii
import itertools
import json
import re
from collections.abc import AsyncGenerator, Callable, Collection, Coroutine, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, cast

from aiohttp import encode_basic_auth, web
from aiohttp.test_utils import TestServer
from jmapy.auth import BasicLogin
from jmapy.capability.base import CapabilityType
from jmapy.capability.blob import BLOB_URN
from jmapy.session import JMAPSession, start_session
from sievelib.commands import RequireCommand
from sievelib.parser import Parser

from jmapy.capability.sieve import SieveCapability

type JSON = dict[str, Any]
type SortKey = str | int
type Conditions = Mapping[str, Callable[[JSON, Any], bool]]
"""
The filter conditions of a type's /query, by the name each has in a
FilterCondition: whether an object matches, given the object and the condition's
value. A filter with any other name is refused.
"""
type Sorts = Mapping[str, Callable[[JSON], SortKey]]
"""The properties a type's /query sorts by, each with the key it sorts an object by."""

ACCOUNT = "a1"
EMAIL = "alice@example.com"
PASSWORD = "hunter2"  # noqa: S105
CORE_URN = "urn:ietf:params:jmap:core"
URN = SieveCapability.URN
SIEVE = "application/sieve"
"""The media type of a script (RFC 5228, section 7)."""

CORE_SETTINGS: JSON = {
    "maxSizeUpload": 50_000_000,
    "maxConcurrentUpload": 4,
    "maxSizeRequest": 10_000_000,
    "maxConcurrentRequests": 4,
    "maxCallsInRequest": 16,
    "maxObjectsInGet": 500,
    "maxObjectsInSet": 500,
    "collationAlgorithms": ["i;ascii-casemap"],
}

SESSION_SETTINGS: JSON = {"implementation": "Fake Sieve 1.0"}
"""The capability's object in the session's capabilities (RFC 9661, 1.2.1)."""

ACCOUNT_SETTINGS: JSON = {
    "maxSizeScriptName": 512,
    "maxSizeScript": 524288,
    "maxNumberScripts": 100,
    "maxNumberRedirects": 1,
    # Those sievelib's parser knows the commands of
    "sieveExtensions": [
        "body",
        "copy",
        "date",
        "enotify",
        "envelope",
        "environment",
        "fileinto",
        "imap4flags",
        "reject",
        "relational",
        "vacation",
        "variables",
    ],
    "notificationMethods": ["mailto"],
    "externalLists": None,
}
"""
What an account's accountCapabilities has for the capability at first, with
Stalwart's limits. Each server has a copy, `settings`, for a test to change.
"""

BLOB_ACCOUNT_SETTINGS: JSON = {
    "maxSizeBlobSet": 50_000_000,
    "maxDataSources": 64,
    "supportedTypeNames": ["SieveScript"],
    "supportedDigestAlgorithms": [],
}
"""The blob extension's object in the account's accountCapabilities (RFC 9404)."""

CAPABILITIES: JSON = {CORE_URN: CORE_SETTINGS, URN: SESSION_SETTINGS, BLOB_URN: {}}
"""Every capability the server has, with its object in the session resource."""

TYPES: tuple[str, ...] = ("SieveScript",)
"""The data types the server keeps objects of, by name."""

SCRIPT_PROPERTIES = frozenset({"id", "name", "blobId", "isActive"})
"""The properties of a SieveScript (RFC 9661, section 2.1)."""

SCRIPT_SETTABLE = frozenset({"name", "blobId"})
"""Those a client may set: `id` and `isActive` are server-set."""

# U+0000-U+001F, U+007F-U+009F, U+2028 and U+2029 (RFC 9661, section 2.1)
FORBIDDEN_IN_NAME = re.compile("[\u0000-\u001f\u007f-\u009f\u2028\u2029]")

ACTIVATION_ARGS = frozenset({"onSuccessActivateScript", "onSuccessDeactivateScript"})
"""The arguments RFC 9661 adds to SieveScript/set (section 2.4)."""

# The arguments of the standard methods (RFC 8620, section 5). A method is given
# no others, unless the specification adds some: see `_only`.
GET_ARGS = frozenset({"ids", "properties"})
QUERY_ARGS = frozenset(
    {
        "filter",
        "sort",
        "position",
        "anchor",
        "anchorOffset",
        "limit",
        "calculateTotal",
    },
)
SET_ARGS = frozenset({"ifInState", "create", "update", "destroy"})
COMPARATOR = frozenset({"property", "isAscending", "collation"})
"""The properties of a Comparator (RFC 8620, section 5.5)."""


class MethodError(Exception):
    """A method call's error response (RFC 8620, section 3.6.2)."""

    def __init__(self, kind: str, description: str | None = None) -> None:
        super().__init__(kind)
        self.kind: str = kind
        self.description: str | None = description

    def response(self) -> JSON:
        answer: JSON = {"type": self.kind}
        if self.description is not None:
            answer["description"] = self.description
        return answer


@dataclass
class Call:
    """One method call, as the function that answers it is given it."""

    args: JSON
    """Its arguments, each result reference replaced by the value it names."""
    using: set[str]
    """The capabilities the request names, which an answer may depend on."""
    created_ids: dict[str, str]
    """The server ids of the objects the request has created, by creation id."""


type Method = Callable[[Call], JSON]
"""A method: the call in, its response out. MethodError to refuse it."""


@dataclass
class StoredBlob:
    """A blob of the account: its bytes, and the media type it was given with."""

    data: bytes
    type: str | None


@dataclass
class Upload:
    """A request to the upload URL, as the server got it."""

    path: str
    type: str
    data: bytes


@dataclass
class _Stream:
    """An open event stream: the types it pushes (all if None), and what to send."""

    types: set[str] | None
    close_after_state: bool
    queue: asyncio.Queue[str | None] = field(default_factory=asyncio.Queue)


def _name_contains(script: JSON, text: object) -> bool:
    # "The SieveScript name property contains the given string" (section 2.5)
    if not isinstance(text, str):
        raise MethodError(kind="invalidArguments", description="name")
    return text.casefold() in cast("str", script["name"]).casefold()


def _is_active(script: JSON, active: object) -> bool:
    if not isinstance(active, bool):
        raise MethodError(kind="invalidArguments", description="isActive")
    return script["isActive"] is active


SCRIPT_CONDITIONS: Conditions = {"name": _name_contains, "isActive": _is_active}
"""The filter conditions of SieveScript/query (RFC 9661, section 2.5)."""

SCRIPT_SORTS: Sorts = {
    "name": lambda script: cast("str", script["name"]).casefold(),
    "isActive": lambda script: int(cast("bool", script["isActive"])),
}
"""The properties SieveScript/query must sort by (RFC 9661, section 2.5)."""


class FakeSieveServer:
    """An in-memory JMAP server with the capability, for one account: EMAIL's."""

    def __init__(self, account: str = ACCOUNT) -> None:
        self.account: str = account
        self.settings: JSON = dict(ACCOUNT_SETTINGS)
        """The account's limits and extensions, which a test may change."""
        self.primary_accounts: dict[str, str] = dict.fromkeys(CAPABILITIES, account)
        """
        The account the server uses by default for each capability. It may name
        none for one (RFC 8620, section 2): a test deletes the entry.
        """
        self.objects: dict[str, dict[str, JSON]] = {name: {} for name in TYPES}
        self.states: dict[str, int] = dict.fromkeys(TYPES, 0)
        self.blobs: dict[str, StoredBlob] = {}
        self.vacation_id: str | None = None
        """The script of the account's VacationResponse, if it has one."""
        self.reports_defaults: bool = True
        """
        Whether `created` has the name the server chose and `isActive`, as it
        must (RFC 8620, section 5.3). Stalwart sends only `id` and `blobId`.
        """
        self.reports_activation: bool = True
        """
        Whether a /set that activates or deactivates reports it in `updated` and
        moves the state (RFC 9661, section 2.4). Stalwart 0.16 does neither: it
        tells only of a script the call created, with `isActive` in `created`.
        """
        self.pushes: bool = True
        """Whether the server pushes a type's new state over its event streams."""
        self.api_requests: list[JSON] = []
        """Every API request body, as the server got it."""
        self.event_requests: list[dict[str, str]] = []
        """The query of every request for the event source."""
        self.uploads: list[Upload] = []
        """Every request to the upload URL."""
        self.downloads: list[str] = []
        """The path and query of every request to the download URL."""
        self._ids: itertools.count[int] = itertools.count(1)
        self._streams: list[_Stream] = []

    # What tests stage, and look at.

    @property
    def scripts(self) -> dict[str, JSON]:
        """The account's scripts, by id."""
        return self.objects["SieveScript"]

    @property
    def active(self) -> str | None:
        """The id of the active script, if there is one."""
        return next((i for i, s in self.scripts.items() if s["isActive"]), None)

    def add_blob(self, data: bytes | str, media_type: str | None = SIEVE) -> str:
        """Keep `data` as a blob, as if it had been uploaded, and return its id."""
        blob_id = self._new_id("G")
        content = data.encode() if isinstance(data, str) else data
        self.blobs[blob_id] = StoredBlob(content, media_type)
        return blob_id

    def add_script(self, name: str, text: str, *, active: bool = False) -> str:
        """
        Give the account a script, as another client would have, say by ManageSieve.

        Nothing about it is checked. The one that was active no longer is, if
        this one is.
        """
        if active:
            for script in self.scripts.values():
                script["isActive"] = False
        script_id = self._new_id("s")
        self.scripts[script_id] = {
            "id": script_id,
            "name": name,
            "blobId": self._script_blob(text.encode()),
            "isActive": active,
        }
        self._changed("SieveScript")
        return script_id

    def add_vacation_script(self, *, active: bool = True) -> str:
        """
        Give the account the script of its VacationResponse (RFC 9661, section 4).

        As a server that keeps the vacation response among the user's scripts
        does. It can be activated and deactivated, and nothing else.
        """
        text = 'require ["vacation"];\r\nvacation :subject "Away" "I am away.";\r\n'
        self.vacation_id = self.add_script("vacation", text, active=active)
        return self.vacation_id

    def text_of(self, script_id: str) -> str:
        """Return the text of the script `script_id`."""
        blob_id = cast("str", self.scripts[script_id]["blobId"])
        return self.blobs[blob_id].data.decode()

    def calls(self, method: str) -> list[JSON]:
        """Return the arguments of every call of `method` the server got."""
        return [
            args
            for request in self.api_requests
            for name, args, _ in cast(
                "list[tuple[str, JSON, str]]",
                request["methodCalls"],
            )
            if name == method
        ]

    def hang_up(self) -> None:
        """End every open event stream."""
        for stream in self._streams:
            stream.queue.put_nowait(None)

    def _new_id(self, prefix: str) -> str:
        return f"{prefix}{next(self._ids)}"

    def _script_blob(self, data: bytes) -> str:
        """Keep `data` as a script's own blob, and return its id."""
        blob_id = self._new_id("S")
        self.blobs[blob_id] = StoredBlob(data, SIEVE)
        return blob_id

    def _changed(self, data_type: str) -> None:
        """
        Note a change to an object of `data_type`, once `self.objects` has it.

        The type's state moves on by one, and the new state is pushed to those
        listening for it.
        """
        self.states[data_type] += 1
        if not self.pushes:
            return
        state = str(self.states[data_type])
        change = {"@type": "StateChange", "changed": {self.account: {data_type: state}}}
        for stream in self._streams:
            if stream.types is None or data_type in stream.types:
                stream.queue.put_nowait(json.dumps(change))

    # The endpoints, at the paths of the specification's session (section 1.2.2).

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._auth])
        _ = app.router.add_get("/.well-known/jmap", self._session)
        _ = app.router.add_post("/jmap/", self._api)
        _ = app.router.add_post("/jmap/upload/{account}/", self._upload)
        _ = app.router.add_get(
            "/jmap/download/{account}/{blob}/{name}",
            self._download,
        )
        _ = app.router.add_get("/jmap/eventsource/", self._events)
        return app

    @web.middleware
    async def _auth(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Any],
    ) -> web.StreamResponse:
        if request.headers.get("Authorization") != encode_basic_auth(EMAIL, PASSWORD):
            return web.Response(status=401)
        return cast("web.StreamResponse", await handler(request))

    async def _session(self, request: web.Request) -> web.Response:
        base = f"{request.url.origin()}/jmap"
        return web.json_response(
            {
                "capabilities": CAPABILITIES,
                "accounts": {
                    self.account: {
                        "name": EMAIL,
                        "isPersonal": True,
                        "isReadOnly": False,
                        "accountCapabilities": {
                            CORE_URN: {},
                            URN: self.settings,
                            BLOB_URN: BLOB_ACCOUNT_SETTINGS,
                        },
                    },
                },
                "primaryAccounts": self.primary_accounts,
                "username": EMAIL,
                "apiUrl": f"{base}/",
                "downloadUrl": (
                    f"{base}/download/{{accountId}}/{{blobId}}/{{name}}?accept={{type}}"
                ),
                "uploadUrl": f"{base}/upload/{{accountId}}/",
                "eventSourceUrl": (
                    f"{base}/eventsource/?types={{types}}&closeafter={{closeafter}}"
                    "&ping={ping}"
                ),
                "state": "s1",
            },
        )

    async def _upload(self, request: web.Request) -> web.Response:
        """Keep a file as a blob of the account (RFC 8620, section 6.1)."""
        account = request.match_info["account"]
        if account != self.account:
            return web.Response(status=404)
        data = await request.read()
        self.uploads.append(Upload(request.path, request.content_type, data))
        blob_id = self.add_blob(data, request.content_type)
        return web.json_response(
            {
                "accountId": account,
                "blobId": blob_id,
                "type": request.content_type,
                "size": len(data),
            },
            status=201,
        )

    async def _download(self, request: web.Request) -> web.Response:
        """Send a blob of the account, as the type asked for (RFC 8620, 6.2)."""
        self.downloads.append(request.path_qs)
        blob = self.blobs.get(request.match_info["blob"])
        if blob is None or request.match_info["account"] != self.account:
            return web.Response(status=404)
        name = request.match_info["name"]
        return web.Response(
            body=blob.data,
            content_type=request.query["accept"],
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    async def _api(self, request: web.Request) -> web.Response:
        body = cast("JSON", await request.json())
        self.api_requests.append(body)
        using = set(cast("list[str]", body["using"]))
        if unknown := using - set(CAPABILITIES):
            # The whole request is refused (RFC 8620, section 3.6.1)
            return web.json_response(
                {
                    "type": "urn:ietf:params:jmap:error:unknownCapability",
                    "status": 400,
                    "detail": f"Unknown capabilities: {', '.join(sorted(unknown))}",
                },
                status=400,
                content_type="application/problem+json",
            )
        # The server ids of the objects the request's calls create, by creation id
        created_ids = dict(cast("dict[str, str]", body.get("createdIds") or {}))
        responses: list[list[object]] = []
        for name, args, call_id in cast(
            "list[tuple[str, JSON, str]]",
            body["methodCalls"],
        ):
            try:
                answers = self._call(name, args, responses, using, created_ids)
            except MethodError as error:
                answers = [("error", error.response())]
            responses.extend([answer, data, call_id] for answer, data in answers)
        return web.json_response({"methodResponses": responses, "sessionState": "s1"})

    def _call(
        self,
        name: str,
        args: JSON,
        responses: list[list[object]],
        using: set[str],
        created_ids: dict[str, str],
    ) -> list[tuple[str, JSON]]:
        methods: dict[str, tuple[str, Method]] = {
            "SieveScript/get": (URN, self._get("SieveScript", SCRIPT_PROPERTIES)),
            "SieveScript/query": (
                URN,
                self._query("SieveScript", SCRIPT_CONDITIONS, SCRIPT_SORTS),
            ),
            "SieveScript/set": (URN, self._set_scripts),
            "SieveScript/validate": (URN, self._validate),
            "Blob/upload": (BLOB_URN, self._upload_blobs),
            "Blob/get": (BLOB_URN, self._get_blobs),
        }
        capability, method = methods.get(name, (None, None))
        # Without the method's capability in `using`, the server acts as if it had
        # no such method (RFC 8620, section 1.8)
        if method is None or capability not in using:
            raise MethodError(kind="unknownMethod")
        call = Call(_resolve(args, responses), using, created_ids)
        if call.args.get("accountId") != self.account:
            raise MethodError(kind="accountNotFound")
        return [(name, {"accountId": self.account, **method(call)})]

    # The standard methods, for a type that has them just as RFC 8620 does.

    def _get(self, data_type: str, properties: Collection[str]) -> Method:
        """Answer the /get of `data_type`, which has `properties` (RFC 8620, 5.1)."""

        def get(call: Call) -> JSON:
            return _get_result(
                self.objects[data_type],
                call.args,
                state=self.states[data_type],
                known=properties,
            )

        return get

    def _query(self, data_type: str, conditions: Conditions, sorts: Sorts) -> Method:
        """Answer the /query of `data_type` (RFC 8620, section 5.5)."""

        def query(call: Call) -> JSON:
            ids = _results(self.objects[data_type], call.args, conditions, sorts)
            return _query_result(ids, call.args, state=self.states[data_type])

        return query

    # SieveScript/set (RFC 9661, section 2.4).

    def _set_scripts(self, call: Call) -> JSON:
        args = call.args
        old_state = self.states["SieveScript"]
        _begin_set(args, old_state, extra=ACTIVATION_ARGS)
        deactivate = cast("object", args.get("onSuccessDeactivateScript", False))
        activate = cast("object", args.get("onSuccessActivateScript"))
        if not isinstance(deactivate, bool) or not isinstance(activate, str | None):
            raise MethodError(kind="invalidArguments")
        outcome = SetOutcome()
        creations = cast("dict[str, JSON]", args.get("create") or {})
        for creation_id, props in creations.items():
            try:
                created = self._create_script(props, call.created_ids)
            except Refused as refused:
                outcome.not_created[creation_id] = refused.response()
                continue
            call.created_ids[creation_id] = cast("str", created["id"])
            outcome.created[creation_id] = created
            self._changed("SieveScript")
        patches = cast("dict[str, JSON]", args.get("update") or {})
        for script_id, patch in patches.items():
            try:
                outcome.updated[script_id] = self._update_script(
                    script_id,
                    patch,
                    call.created_ids,
                )
            except Refused as refused:
                outcome.not_updated[script_id] = refused.response()
                continue
            self._changed("SieveScript")
        for script_id in cast("list[str]", args.get("destroy") or []):
            try:
                self._destroy_script(script_id)
            except Refused as refused:
                outcome.not_destroyed[script_id] = refused.response()
                continue
            outcome.destroyed.append(script_id)
            self._changed("SieveScript")
        # "if and only if all of the creations, modifications, and destructions
        # (if any) succeed" (section 2.4)
        if not (outcome.not_created or outcome.not_updated or outcome.not_destroyed):
            target = _created(activate, call.created_ids)
            self._activate(target, outcome, deactivate=deactivate)
        return _set_result(old_state, self.states["SieveScript"], outcome)

    def _activate(
        self,
        target: str,
        outcome: "SetOutcome",
        *,
        deactivate: bool,
    ) -> None:
        """
        Make `target` the active script, after deactivating if asked (section 2.4).

        "onSuccessDeactivateScript MUST be processed first". An id the server
        doesn't have is ignored, and the active script stays as it is.
        """
        before = self.active
        after = None if deactivate else before
        asked = target in self.scripts
        if asked:
            after = target
        if before == after and not asked:
            return
        # Stalwart 0.16 tells it only of a script the call created
        silent = not self.reports_activation
        if before is not None and before != after:
            self.scripts[before]["isActive"] = False
            if not silent:
                # "MUST be reported in the updated argument", with isActive false
                reported = cast("JSON", outcome.updated.get(before) or {})
                outcome.updated[before] = {**reported, "isActive": False}
        if after is not None:
            self.scripts[after]["isActive"] = True
            creation_id = next(
                (c for c, made in outcome.created.items() if made["id"] == after),  # pyright: ignore[reportAny]
                None,
            )
            if creation_id is not None:
                # "in either the created or updated argument", with isActive true
                outcome.created[creation_id]["isActive"] = True
            elif not silent:
                reported = cast("JSON", outcome.updated.get(after) or {})
                outcome.updated[after] = {**reported, "isActive": True}
        if before != after and not silent:
            self._changed("SieveScript")

    def _name(self, value: object, own_id: str | None) -> str | None:
        """Check a name a client gives a script, None for none (section 2.1)."""
        if value is None:
            return None
        if (
            not isinstance(value, str)
            # "at least 1 character in length", and none of these characters
            or not value
            or FORBIDDEN_IN_NAME.search(value)
        ):
            raise Refused(kind="invalidProperties", properties=["name"])
        if len(value.encode()) > cast("int", self.settings["maxSizeScriptName"]):
            raise Refused(
                kind="invalidProperties",
                properties=["name"],
                description="Script name is too long.",
            )
        for script_id, script in self.scripts.items():
            if script["name"] == value and script_id != own_id:
                # "MUST be unique among all SieveScripts within an account"
                raise Refused(
                    kind="alreadyExists",
                    description=f"A sieve script with name '{value}' already exists.",
                    existing_id=script_id,
                )
        return value

    def _content(self, value: object, created_ids: dict[str, str]) -> str:
        """Check the blob a client gives as a script, and return the script's own."""
        blob = self.blobs.get(_created(value, created_ids))
        if blob is None:
            raise Refused(kind="invalidProperties", properties=["blobId"])
        limit = cast("int | None", self.settings["maxSizeScript"])
        if limit is not None and len(blob.data) > limit:
            raise Refused(kind="tooLarge", description="Sieve script is too large.")
        extensions = cast("list[str]", self.settings["sieveExtensions"])
        if (error := _sieve_error(blob.data, extensions)) is not None:
            raise Refused(kind="invalidSieve", description=error)
        return self._script_blob(blob.data)

    def _create_script(self, props: JSON, created_ids: dict[str, str]) -> JSON:
        """Store a new script, and return what the server set on it."""
        script = self._new_script(props, created_ids)
        script_id = cast("str", script["id"])
        self.scripts[script_id] = script
        # What the server set, and so the client doesn't know (RFC 8620, 5.3)
        echo: JSON = {"id": script_id, "blobId": script["blobId"]}
        if self.reports_defaults:
            echo["isActive"] = False
            if props.get("name") is None:
                echo["name"] = script["name"]
        return echo

    def _new_script(self, props: JSON, created_ids: dict[str, str]) -> JSON:
        if unknown := set(props) - SCRIPT_SETTABLE:
            raise Refused(kind="invalidProperties", properties=sorted(unknown))
        limit = cast("int | None", self.settings["maxNumberScripts"])
        if limit is not None and len(self.scripts) >= limit:
            raise Refused(
                kind="overQuota",
                description="There are too many sieve scripts.",
            )
        name = self._name(props.get("name"), None)
        blob_id = self._content(props.get("blobId"), created_ids)
        script_id = self._new_id("s")
        return {
            "id": script_id,
            # "default is server dependent" (section 2.1)
            "name": f"script-{script_id}" if name is None else name,
            "blobId": blob_id,
            "isActive": False,
        }

    def _update_script(
        self,
        script_id: str,
        patch: JSON,
        created_ids: dict[str, str],
    ) -> JSON | None:
        """Apply `patch` to a script, and return what the server set, if anything."""
        script = self.scripts.get(script_id)
        if script is None:
            raise Refused(kind="notFound")
        if script_id == self.vacation_id:
            # Its content "MUST NOT" be updated (section 4); nor is its name, as
            # Stalwart has it
            raise Refused(
                kind="forbidden",
                description="The script can only be modified by VacationResponse/set.",
            )
        if unknown := set(patch) - SCRIPT_SETTABLE:
            raise Refused(kind="invalidProperties", properties=sorted(unknown))
        name = self._name(patch.get("name"), script_id)
        blob_id = (
            self._content(cast("object", patch["blobId"]), created_ids)
            if "blobId" in patch
            else None
        )
        if name is not None:
            script["name"] = name
        if blob_id is None:
            return None
        script["blobId"] = blob_id
        return {"blobId": blob_id}

    def _destroy_script(self, script_id: str) -> None:
        script = self.scripts.get(script_id)
        if script is None:
            raise Refused(kind="notFound")
        if script_id == self.vacation_id:
            # "MUST NOT allow the VacationResponse Sieve script to be destroyed"
            raise Refused(
                kind="forbidden",
                description="The script can only be modified by VacationResponse/set.",
            )
        if script["isActive"]:
            # "The active SieveScript MUST NOT be destroyed unless it is first
            # deactivated in a separate SieveScript/set method call" (2.4)
            raise Refused(
                kind="sieveIsActive",
                description="Deactivate Sieve script before deletion.",
            )
        del self.scripts[script_id]

    # SieveScript/validate (RFC 9661, section 2.6).

    def _validate(self, call: Call) -> JSON:
        _only(call.args, {"blobId"})
        blob = self.blobs.get(cast("str", call.args.get("blobId")))
        if blob is None:
            # The specification doesn't say. This is Stalwart's answer, which it
            # also gives to "#" and a creation id.
            return {"error": {"type": "blobNotFound"}}
        limit = cast("int | None", self.settings["maxSizeScript"])
        extensions = cast("list[str]", self.settings["sieveExtensions"])
        error = (
            "Sieve script is too large."
            if limit is not None and len(blob.data) > limit
            else _sieve_error(blob.data, extensions)
        )
        if error is None:
            return {"error": None}
        return {"error": {"type": "invalidSieve", "description": error}}

    # The blob extension (RFC 9404), as far as a script's text needs it.

    def _upload_blobs(self, call: Call) -> JSON:
        """Answer a Blob/upload of text or base64 (RFC 9404, section 4.1)."""
        _only(call.args, {"create"})
        created: JSON = {}
        not_created: JSON = {}
        uploads = cast("dict[str, JSON]", call.args["create"])
        for creation_id, upload in uploads.items():
            data = _joined(cast("list[JSON]", upload["data"]))
            if data is None:
                not_created[creation_id] = {
                    "type": "invalidProperties",
                    "properties": ["data"],
                }
                continue
            media_type = cast("str | None", upload.get("type"))
            blob_id = self.add_blob(data, media_type)
            # "#" and the creation id names it from now on in the request
            call.created_ids[creation_id] = blob_id
            created[creation_id] = {"id": blob_id, "size": len(data)}
            if media_type is not None:
                created[creation_id]["type"] = media_type
        return {"created": created or None, "notCreated": not_created or None}

    def _get_blobs(self, call: Call) -> JSON:
        """Answer a Blob/get of whole blobs (RFC 9404, section 4.2)."""
        _only(call.args, {"ids", "properties"})
        ids = cast("list[str]", call.args["ids"])
        properties = cast("list[str]", call.args.get("properties") or ["data", "size"])
        known = {"data", "data:asText", "data:asBase64", "size"}
        if unknown := set(properties) - known:
            raise MethodError(
                kind="invalidArguments",
                description=f"Unknown properties: {sorted(unknown)}",
            )
        found: list[JSON] = []
        for blob_id in ids:
            if blob_id not in self.blobs:
                continue
            data = self.blobs[blob_id].data
            entry: JSON = {"id": blob_id}
            for name in properties:
                if name == "size":
                    entry["size"] = len(data)
                elif name == "data:asBase64":
                    entry[name] = base64.b64encode(data).decode()
                else:
                    _blob_text(entry, data, as_text=name == "data:asText")
            found.append(entry)
        return {"list": found, "notFound": [i for i in ids if i not in self.blobs]}

    # The event source, which pushes each change (RFC 8620, section 7.3).

    async def _events(self, request: web.Request) -> web.StreamResponse:
        self.event_requests.append(dict(request.query))
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        _ = await response.prepare(request)
        types = request.query["types"]
        stream = _Stream(
            None if types == "*" else set(types.split(",")),
            close_after_state=request.query["closeafter"] == "state",
        )
        self._streams.append(stream)
        try:
            await _send_events(response, stream, float(request.query["ping"]))
        except ConnectionResetError:
            pass
        finally:
            self._streams.remove(stream)
        return response


async def _send_events(
    response: web.StreamResponse,
    stream: _Stream,
    interval: float,
) -> None:
    """Send `stream`'s changes, and a ping after `interval` s of none, until ended."""
    while True:
        try:
            async with asyncio.timeout(interval or None):
                change = await stream.queue.get()
        except TimeoutError:
            ping = json.dumps({"interval": interval})
            await response.write(f"event: ping\ndata: {ping}\n\n".encode())
            continue
        if change is None:
            return
        await response.write(f"event: state\ndata: {change}\n\n".encode())
        if stream.close_after_state:
            return


@asynccontextmanager
async def serve(server: FakeSieveServer) -> AsyncGenerator[str]:
    """Run `server` on 127.0.0.1 and give the URL of its session resource."""
    async with TestServer(server.app(), host="127.0.0.1") as http:
        try:
            yield str(http.make_url("/.well-known/jmap"))
        finally:
            server.hang_up()


@asynccontextmanager
async def connected(
    server: FakeSieveServer,
    *capabilities: type[CapabilityType[JMAPSession, Any, Any]],
) -> AsyncGenerator[JMAPSession]:
    """
    Start a session on `server`, as an application would.

    With the capability alone, unless `capabilities` are given.
    """
    async with (
        serve(server) as endpoint,
        start_session(
            BasicLogin(EMAIL, PASSWORD),
            *(capabilities or (SieveCapability,)),
            jmap_session_endpoint=endpoint,
        ) as session,
    ):
        yield session


def run(
    server: FakeSieveServer,
    scenario: Callable[[JMAPSession], Coroutine[Any, Any, None]],
    *capabilities: type[CapabilityType[JMAPSession, Any, Any]],
) -> None:
    """Run `scenario` in a session on `server`, served for the while."""

    async def main() -> None:
        async with connected(server, *capabilities) as session:
            await scenario(session)

    asyncio.run(main())


async def eventually(condition: Callable[[], bool]) -> None:
    """Wait up to 5 seconds for `condition`, which jmapy's tasks make true."""
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110  # jmapy's state has no event to wait on
            await asyncio.sleep(0.01)


async def pushing(session: JMAPSession) -> None:
    """
    Wait until the server can push changes to `session`.

    The session connects to the event source once something listens for a
    type's changes. Await this before staging a change that should be pushed.
    """
    await eventually(lambda: session.core.push_connected)


# Sieve, and blobs' data.


def _sieve_error(data: bytes, extensions: Collection[str]) -> str | None:
    """
    Say what is wrong with a script's content, or None (RFC 9661, section 2.2).

    It "MUST be UTF-8 content of at least 1 character in length, subject to the
    syntax of Sieve", and its require statements must name only extensions
    the account has. The message starts with the line, as a SetError's
    description should give (section 2.4).
    """
    try:
        text = data.decode()
    except UnicodeDecodeError:
        return "line 1: the script is not UTF-8"
    if not text:
        return "line 1: the script is empty"
    parser = Parser()
    if not parser.parse(data):
        return parser.error.strip()
    for command in cast("list[object]", parser.result):
        if not isinstance(command, RequireCommand):
            continue
        required = cast("str | list[str]", command.arguments["capabilities"])
        for quoted in [required] if isinstance(required, str) else required:
            if quoted.strip('"') not in extensions:
                line = text[: text.index(quoted)].count("\n") + 1
                return f"line {line}: capability {quoted} is not supported"
    return None


def _joined(sources: list[JSON]) -> bytes | None:
    """Join a blob's data sources, of text or base64; None if one is neither."""
    parts: list[bytes] = []
    for source in sources:
        if isinstance(text := source.get("data:asText"), str):
            parts.append(text.encode())
            continue
        try:
            encoded = cast("str", source["data:asBase64"])
            parts.append(base64.b64decode(encoded, validate=True))
        except (KeyError, binascii.Error):
            return None
    return b"".join(parts)


def _blob_text(entry: JSON, data: bytes, *, as_text: bool) -> None:
    """
    Give `data` as data:asText, or if asked only for "data", base64 if not UTF-8.

    data:asText is null for bytes that aren't UTF-8 (RFC 9404, section 4.2).
    """
    try:
        entry["data:asText"] = data.decode()
    except UnicodeDecodeError:
        entry["isEncodingProblem"] = True
        if as_text:
            entry["data:asText"] = None
        else:
            entry["data:asBase64"] = base64.b64encode(data).decode()


# What any JMAP server does (RFC 8620), for the methods above to answer with.


def _only(args: JSON, known: Collection[str]) -> None:
    """Refuse an argument the method doesn't have (RFC 8620, section 3.6.2)."""
    if unknown := set(args) - set(known) - {"accountId"}:
        raise MethodError(
            kind="invalidArguments",
            description=f"Unknown arguments: {sorted(unknown)}",
        )


def _resolve(args: JSON, responses: list[list[object]]) -> JSON:
    """Replace result references ("#ids": {"resultOf": ...}) with their values."""
    resolved: JSON = {}
    for key, value in args.items():  # pyright: ignore[reportAny]
        if not key.startswith("#"):
            resolved[key] = value
            continue
        reference = cast("dict[str, str]", value)
        result = next(
            (
                response
                for name, response, call_id in responses
                if call_id == reference["resultOf"] and name == reference["name"]
            ),
            None,
        )
        if result is None:
            raise MethodError(kind="invalidResultReference")
        resolved[key[1:]] = _pointer(result, reference["path"].split("/")[1:])
    return resolved


def _pointer(value: object, parts: list[str]) -> object:
    """Evaluate a JSON pointer, where * maps over a list (RFC 8620, 3.7)."""
    if not parts:
        return value
    head, *rest = parts
    head = head.replace("~1", "/").replace("~0", "~")
    if head == "*":
        items = [_pointer(item, rest) for item in cast("list[object]", value)]
        # A list from each item is flattened into one
        return [
            leaf
            for item in items
            for leaf in (
                cast("list[object]", item) if isinstance(item, list) else [item]
            )
        ]
    if isinstance(value, list):
        return _pointer(cast("list[object]", value)[int(head)], rest)
    return _pointer(cast("dict[str, object]", value)[head], rest)


# /get


def _get_result(
    found: dict[str, JSON],
    args: JSON,
    *,
    state: int,
    known: Collection[str],
) -> JSON:
    """
    Answer a /get of `found`, by `ids` (all without) and `properties`.

    `known` are the type's properties: asking for another is invalidArguments.
    """
    _only(args, GET_ARGS)
    ids = cast("list[str] | None", args.get("ids"))
    properties = cast("list[str] | None", args.get("properties"))
    if properties is not None and (unknown := set(properties) - set(known)):
        raise MethodError(
            kind="invalidArguments",
            description=f"Unknown properties: {sorted(unknown)}",
        )
    picked = [found[i] for i in (found if ids is None else ids) if i in found]
    return {
        "state": str(state),
        "list": [
            obj
            if properties is None
            else {k: v for k, v in obj.items() if k in {*properties, "id"}}  # pyright: ignore[reportAny]
            for obj in picked
        ],
        "notFound": [i for i in ids or [] if i not in found],
    }


# /query


def _check_filter(query: JSON, conditions: Conditions) -> None:
    """Refuse a filter with a condition the type doesn't have (RFC 8620, 5.5)."""
    if "operator" in query:
        if query["operator"] not in {"AND", "OR", "NOT"}:
            raise MethodError(kind="invalidArguments", description="operator")
        for condition in cast("list[JSON]", query["conditions"]):
            _check_filter(condition, conditions)
    elif unknown := set(query) - set(conditions):
        raise MethodError(kind="unsupportedFilter", description=str(sorted(unknown)))


def _matches(obj: JSON, query: JSON, conditions: Conditions) -> bool:
    """Whether a filter, a FilterCondition or a FilterOperator, matches `obj`."""
    if "operator" not in query:
        # Every condition given must match
        return all(conditions[name](obj, value) for name, value in query.items())  # pyright: ignore[reportAny]
    results = [
        _matches(obj, condition, conditions)
        for condition in cast("list[JSON]", query["conditions"])
    ]
    match cast("str", query["operator"]):
        case "AND":
            return all(results)
        case "OR":
            return any(results)
        case _:
            return not any(results)


def _results(
    found: dict[str, JSON],
    args: JSON,
    conditions: Conditions,
    sorts: Sorts,
) -> list[str]:
    """
    Return the ids of `found` that a query's `filter` matches, in its `sort` order.

    unsupportedFilter for a condition not in `conditions` and unsupportedSort for
    a property not in `sorts`, before any object is looked at, so that a wrong
    name is refused on an empty server too. A condition's function refuses a
    value the specification doesn't allow, by raising MethodError.
    """
    query = cast("JSON | None", args.get("filter"))
    comparators = cast("list[JSON]", args.get("sort") or [])
    if query is not None:
        _check_filter(query, conditions)
    for comparator in comparators:
        if unknown := set(comparator) - COMPARATOR:
            raise MethodError(
                kind="invalidArguments",
                description=f"Unknown in a Comparator: {sorted(unknown)}",
            )
        if comparator["property"] not in sorts:
            raise MethodError(
                kind="unsupportedSort",
                description=cast("str", comparator["property"]),
            )
    # By id where the comparators don't decide, so that the order is the same
    # each time (RFC 8620, section 5.5)
    items = sorted(
        (
            obj
            for obj in found.values()
            if query is None or _matches(obj, query, conditions)
        ),
        key=lambda obj: cast("str", obj["id"]),
    )
    # By each comparator in turn, the first deciding
    for comparator in reversed(comparators):
        items.sort(
            key=sorts[cast("str", comparator["property"])],
            reverse=not comparator.get("isAscending", True),
        )
    return [cast("str", obj["id"]) for obj in items]


def _query_result(ids: list[str], args: JSON, *, state: int) -> JSON:
    """
    Answer a /query with the window of `ids` it asks for (RFC 8620, section 5.5).

    `ids` are all the results, in order: see `_results`.
    """
    _only(args, QUERY_ARGS)
    position = cast("int", args.get("position", 0))
    limit = cast("int | None", args.get("limit"))
    if limit is not None and limit < 0:
        raise MethodError(kind="invalidArguments", description="limit")
    if (anchor := cast("str | None", args.get("anchor"))) is not None:
        if anchor not in ids:
            raise MethodError(kind="anchorNotFound")
        position = ids.index(anchor) + cast("int", args.get("anchorOffset", 0))
    elif position < 0:
        # From the end of the results
        position += len(ids)
    position = max(position, 0)
    answer: JSON = {
        "queryState": str(state),
        # As Stalwart says, though the type has no /queryChanges to do it with
        "canCalculateChanges": True,
        "position": position,
        "ids": ids[position:] if limit is None else ids[position:][:limit],
    }
    if args.get("calculateTotal"):
        answer["total"] = len(ids)
    return answer


# /set


class Refused(Exception):  # noqa: N818
    """Why a /set refused to create, update or destroy one object (RFC 8620, 5.3)."""

    def __init__(
        self,
        kind: str,
        properties: list[str] | None = None,
        description: str | None = None,
        existing_id: str | None = None,
    ) -> None:
        super().__init__(kind)
        self.kind: str = kind
        self.properties: list[str] | None = properties
        self.description: str | None = description
        self.existing_id: str | None = existing_id
        """The id of the object in the way, for alreadyExists (RFC 9661, 2.4)."""

    def response(self) -> JSON:
        answer: JSON = {"type": self.kind}
        if self.properties is not None:
            answer["properties"] = self.properties
        if self.description is not None:
            answer["description"] = self.description
        if self.existing_id is not None:
            answer["existingId"] = self.existing_id
        return answer


@dataclass
class SetOutcome:
    """What a /set did, by object, to answer with."""

    created: JSON = field(default_factory=dict[str, Any])
    not_created: JSON = field(default_factory=dict[str, Any])
    updated: JSON = field(default_factory=dict[str, Any])
    not_updated: JSON = field(default_factory=dict[str, Any])
    destroyed: list[str] = field(default_factory=list[str])
    not_destroyed: JSON = field(default_factory=dict[str, Any])


def _begin_set(args: JSON, state: int, extra: Collection[str] = ()) -> None:
    """
    Refuse a /set with an unknown argument, or not in the state it expects.

    `extra` are the arguments the specification adds to the method. With
    `ifInState`, nothing is done unless the type is in that state (RFC 8620, 5.3).
    """
    _only(args, SET_ARGS | set(extra))
    expected = cast("object", args.get("ifInState"))
    if expected is not None and expected != str(state):
        raise MethodError(kind="stateMismatch")


def _created(value: object, created_ids: dict[str, str]) -> str:
    """Read an id, which "#" and a creation id stand for (RFC 8620, section 5.3)."""
    if not isinstance(value, str):
        return ""
    return created_ids.get(value[1:], "") if value.startswith("#") else value


def _set_result(old_state: int, new_state: int, outcome: SetOutcome) -> JSON:
    """Answer a /set; each map or list null when empty (RFC 8620, section 5.3)."""
    return {
        "oldState": str(old_state),
        "newState": str(new_state),
        "created": outcome.created or None,
        "updated": outcome.updated or None,
        "destroyed": outcome.destroyed or None,
        "notCreated": outcome.not_created or None,
        "notUpdated": outcome.not_updated or None,
        "notDestroyed": outcome.not_destroyed or None,
    }
