Using it with jmapy
===================

jmapy-sieve adds only its own data type. The rest is jmapy's: logins,
sessions, method chains and result references, blobs and push. If you are new
to jmapy, its `quickstart <https://jmapy.github.io/jmapy/guide/quickstart.html>`_
explains those. This page covers what jmapy-sieve adds.

Starting a session
------------------

Pass `.SieveCapability` to ``start_session``. A request about a script then
names the capability in its ``using`` by itself.

.. code-block:: python

   import asyncio

   from jmapy.auth import BasicLogin
   from jmapy.session import start_session

   from jmapy.capability.sieve import SieveCapability, SieveScript


   async def main() -> None:
       login = BasicLogin("me@example.com", "secret")
       async with start_session(
           login,
           SieveCapability
       ) as session:
           response = await session.execute(
               SieveScript.get()
           )
           for script in response.expect_first().list:
               print(script.name, "(active)" if script.is_active else "")


   asyncio.run(main())

A script's text is a blob. The session uploads and downloads blobs by itself,
and that is enough for everything here. To send or read the text inside a
request, with ``Blob.upload`` and ``Blob.get`` (RFC 9404), start the session
with jmapy's ``BlobCapability`` as well:

.. code-block:: python

   from jmapy.capability.blob import BlobCapability

   async with start_session(
       login,
       SieveCapability,
       BlobCapability
   ) as session:
       ...

The server's limits for an account are in its `.SieveAccountSettings`, and the
name of its Sieve implementation in the `.SieveSessionSettings`:

.. code-block:: python

   sieve = session.capability(SieveCapability)
   account_id = session.primary_account(SieveCapability)
   assert account_id is not None
   limits = sieve.account_settings(account_id)
   print(sieve.settings.implementation)
   print(limits.max_number_scripts, limits.max_size_script)
   print("fileinto" in limits.sieve_extensions)

``sieve_extensions`` are the names a script may ``require``: the server
refuses a script that requires another. ``max_size_script``,
``max_number_scripts`` and ``max_number_redirects`` are None where the server
sets no limit. ``notification_methods`` and ``external_lists`` are None when
its Sieve engine lacks the ``enotify`` or the ``extlists`` extension.

The data type
-------------

The data type is a class with a class method for each of its JMAP methods:

.. list-table::
   :header-rows: 1

   * - Type
     - Methods
   * - `.SieveScript`
     - ``get``, ``query``, ``set``, ``validate``

A method returns a method chain, which ``.then`` adds calls to and
``session.execute`` sends, as for any jmapy type. The properties are class
attributes in snake_case, such as ``SieveScript.blob_id`` and
``SieveScript.is_active``.

RFC 9661 defines no ``SieveScript/changes`` and no ``/queryChanges``, so the
class has no ``changes`` or ``query_changes``, and a session keeps no
repository of scripts. `Keeping up with changes`_ says what to do instead.

Storing a script
----------------

A `.SieveScript` has a ``name`` and a ``blob_id``, the blob that holds its
text. So storing one takes two steps: upload the text, then create the script
from the blob. The server gives the script a blob of its own, and the script's
``blob_id`` is that one, not the one uploaded.

.. code-block:: python

   text = 'require ["fileinto"];\r\nfileinto "Archive";\r\n'
   uploaded = await session.upload(
       text.encode(),
       content_type="application/sieve"
   )
   response = await session.execute(
       SieveScript.set(
           create={
               "new": SieveScript(
                   name="archive",
                   blob_id=uploaded.blob_id
               )
           }
       )
   )
   script = response.expect_first().created["new"]

The text is UTF-8, at least one character, and its lines end with CRLF, as
RFC 5228 has it. A name is unique in the account, and at most
``max_size_script_name`` bytes. Leave it out and the server chooses one. A new
script is not active: `Choosing the active script`_ activates it, in the same
call if you like.

With ``BlobCapability``, the text can go in the same request. ``"#text"``
stands for the id the blob is given:

.. code-block:: python

   from jmapy.capability.blob import Blob, DataSource, UploadObject

   response = await session.execute(
       Blob.upload(
           {
               "text": UploadObject(
                   data=[DataSource.from_text(text)],
                   type="application/sieve"
               )
           }
       ).then(
           SieveScript.set(
               create={
                   "new": SieveScript(
                       name="archive",
                       blob_id="#text"
                   )
               }
           )
       )
   )

Reading a script's text
-----------------------

``session.download`` takes a script, and gives the bytes of its blob:

.. code-block:: python

   chunks = [
       chunk
       async for chunk in session.download(
           script,
           name="archive.siv",
           content_type="application/sieve"
       )
   ]
   text = b"".join(chunks).decode()

With ``BlobCapability``, one request reads the scripts and the text of each.
``got.list.all.blob_id`` refers to the ``blob_id`` of every script the first
call gives:

.. code-block:: python

   response = await session.execute(
       SieveScript.get().then(
           lambda got: Blob.get(got.list.all.blob_id)
       )
   )
   scripts, blobs = response.expect_all()
   text_of = {blob.id: blob.content().decode() for blob in blobs.list}
   for script in scripts.list:
       print(script.name, text_of[script.blob_id])

Choosing the active script
--------------------------

An account has at most one active script, the one the server runs on incoming
mail. ``is_active`` says which, and only the server sets it: it is not a
property to create or update. Two arguments of ``SieveScript.set`` change it.

``on_success_activate_script`` names the script to activate: by id, or, for
one the same call creates, by its creation id after a ``#``. The script that
was active no longer is.

.. code-block:: python

   response = await session.execute(
       SieveScript.set(
           on_success_activate_script=script_id
       )
   )
   changes = response.expect_first().updated or {}
   for changed_id, changed in changes.items():
       print(changed_id, changed.is_active)

``on_success_deactivate_script=True`` deactivates the active script, and
leaves the account with none: mail is delivered unfiltered.

.. code-block:: python

   response = await session.execute(
       SieveScript.set(
           on_success_deactivate_script=True
       )
   )

Both happen only if every create, update and destroy of the call succeeded. A
call may have neither, and the active script then stays as it is, or only
these arguments, as above. An id the server doesn't have is ignored. The
answer reports each script whose ``is_active`` changed: one the call created
in ``created``, any other in ``updated``.

Renaming a script and replacing its text
----------------------------------------

An update is a patch of ``name``, ``blob_id`` or both. A new ``blob_id``
replaces the text, and the script keeps its id and whether it is active:

.. code-block:: python

   uploaded = await session.upload(
       b'require ["fileinto"];\r\nfileinto "Old mail";\r\n',
       content_type="application/sieve"
   )
   response = await session.execute(
       SieveScript.set(
           update={
               script_id: {
                   SieveScript.name: "old mail",
                   SieveScript.blob_id: uploaded.blob_id
               }
           }
       )
   )

Checking a script before storing it
-----------------------------------

``SieveScript.validate`` has the server check an uploaded blob as it would a
script, without storing anything. The answer's ``error`` is None for a script
the server would take, and a SetError of type ``invalidSieve`` otherwise,
whose ``description`` says what is wrong and on which line.

.. code-block:: python

   uploaded = await session.upload(
       text.encode(),
       content_type="application/sieve"
   )
   response = await session.execute(
       SieveScript.validate(uploaded.blob_id)
   )
   error = response.expect_first().error
   if error is not None:
       print(error.description)

Removing a script
-----------------

``destroy`` removes scripts, but never the active one: the server refuses with
``sieveIsActive``. Deactivate it first, in a call of its own, which can be in
the same request:

.. code-block:: python

   response = await session.execute(
       SieveScript.set(
           on_success_deactivate_script=True
       ).then(
           SieveScript.set(
               destroy=[script_id]
           )
       )
   )

Filters and sorting
-------------------

RFC 9661 has two filter conditions, both class methods.
``SieveScript.name_contains(text)`` matches the scripts whose name contains
``text``. ``SieveScript.active()`` matches the active script, and
``SieveScript.active(is_active=False)`` the others. ``and_``, ``or_`` and
``not_`` from ``jmapy.orm`` combine them.

.. code-block:: python

   response = await session.execute(
       SieveScript.query(
           filter=SieveScript.active()
       ).then(
           lambda found: SieveScript.get(found.ids)
       )
   )
   _, active = response.expect_all()

A query sorts by ``name`` or ``is_active``: ``sort=[SieveScript.name]``, or
``Comparator("isActive", is_ascending=False)`` from ``jmapy.orm.filtering`` to
put the active script first.

When the server refuses
-----------------------

When the server refuses a ``set`` for one script, ``not_created``,
``not_updated`` or ``not_destroyed`` gives the reason, by id, as a SetError. Its
``type`` is one of RFC 8620's, such as ``invalidProperties`` for a name the
server won't have, or one of these:

.. list-table::
   :header-rows: 1

   * - Type
     - When
   * - ``invalidSieve``
     - The text isn't valid Sieve, or requires an extension that isn't in the
       account's ``sieve_extensions``. The ``description`` has the line of the
       first error.
   * - ``alreadyExists``
     - Another script has the name. ``existing_id`` is that script's id.
   * - ``tooLarge``
     - The text is longer than the account's ``max_size_script``.
   * - ``overQuota``
     - The account has ``max_number_scripts`` scripts already, or no room left.
   * - ``sieveIsActive``
     - The script to destroy is the active one.
   * - ``forbidden``
     - The script belongs to the vacation response. See below.

A name with a control character is refused too, and a server may refuse
others, such as one with a slash.

The vacation response's script
------------------------------

A server may keep an account's vacation response (RFC 8621, section 8) as a
Sieve script among the others. ``SieveScript.get`` then lists it, and
``on_success_activate_script`` and ``on_success_deactivate_script`` turn it on
and off like any script. Its text is the server's: an update of its
``blob_id``, or destroying it, is refused with ``forbidden``. Change it with
``VacationResponse/set``, which `jmapy-vacationresponse
<https://github.com/jmapy/jmapy-vacationresponse>`_ has.

Keeping up with changes
-----------------------

``session.state_changes(SieveScript)`` tells you when the account's scripts
change, such as when another client activates one:

.. code-block:: python

   async with session.state_changes(SieveScript) as changes:
       async for change in changes:
           response = await session.execute(
               SieveScript.get()
           )

There is no ``SieveScript/changes`` to ask what changed, so fetch the scripts
again: an account has few. The ``state`` of a ``get`` and the ``new_state`` of
a ``set`` tell two moments apart, and ``if_in_state`` makes a ``set`` fail with
``stateMismatch`` if the scripts changed since. jmapy's guide to `push
<https://jmapy.github.io/jmapy/guide/push.html>`_ has the details.

.. _sievelib:

Scripts built with sievelib
---------------------------

`sievelib <https://github.com/tonioo/sievelib>`_ builds a Sieve script in
Python: a ``FiltersSet`` is a list of rules, each with conditions and actions.
The module `jmapy.capability.sieve.sievelib` sends one to the server as a
script, and reads a script back into one. It needs the extra:

.. code-block:: console

   $ pip install "jmapy-sieve[sievelib]"

``create_script`` stores a set as a new script, in one request: a
``Blob/upload`` of its text and the ``SieveScript/set`` that creates the script
from it. So the session needs ``BlobCapability`` too. The script takes the
set's name, unless you give another, and ``activate=True`` makes it the active
one.

.. code-block:: python

   from sievelib.factory import FiltersSet

   from jmapy.capability.sieve.sievelib import create_script

   filters = FiltersSet("lists")
   filters.addfilter(
       "jmap",
       [("List-Id", ":contains", "jmap.ietf.org")],
       [("fileinto", "Lists")]
   )
   response = await session.execute(
       create_script(
           filters,
           activate=True
       )
   )
   _, stored = response.expect_all()
   script = stored.created["script"]

The new script's creation id is ``"script"``, and its blob's
``"script-blob"``. Creation ids are shared by a whole request, so to store
several sets in one, give each its own: ``create_script(filters,
creation_id="lists")``.

``replace_script(script_id, filters)`` replaces a script's text the same way,
and the script keeps its id, its name and whether it is active.
``download_script`` reads a script the server has into a ``FiltersSet``, to
change and send back:

.. code-block:: python

   from jmapy.capability.sieve.sievelib import download_script, replace_script

   filters = await download_script(session, script)
   filters.addfilter(
       "offers",
       [("Subject", ":contains", "offer")],
       [("discard",)]
   )
   response = await session.execute(
       replace_script(
           script.id,
           filters
       )
   )

On a server without the blob extension, ``upload_script(session, filters)``
sends the text over the upload URL and returns the blob, for
``SieveScript.set`` or ``SieveScript.validate`` to use. ``script_text(filters)``
is the text itself, with Sieve's CRLF line breaks, and ``parse_script(text)``
reads text into a ``FiltersSet``.

Three things to know:

- sievelib reads a script as a list of rules, each named by a ``# Filter:``
  comment as it writes them. A script written by hand reads too, but its rules
  come back named ``Unnamed rule 1`` and so on, and its other comments are not
  kept.
- sievelib knows its own list of extensions, which is not the server's.
  ``parse_script`` and ``download_script`` raise ValueError for a script
  sievelib can't read, though the server runs it. The server, for its part,
  refuses a set that needs an extension it lacks, with ``invalidSieve``.
- A set with no rule has no text, and a script can't be empty: ``script_text``
  and the functions that send a set raise ValueError for one.

On Stalwart
-----------

Stalwart serves all of RFC 9661. These are the places where its answers differ
from the specification, as seen on versions 1.3.0 and 0.16.27:

- **What a create reports.** ``created`` has the new script's ``id`` and
  ``blob_id``, and ``is_active`` if the call activated it, but not the name the
  server chose, which reads as None. Get the script to learn its name.
- **Activation on 0.16.** Stalwart 1.3.0 reports each script it activated or
  deactivated, as the specification requires. Stalwart 0.16 reports only a
  script the same call created: ``updated`` has no ``is_active``, and a call
  that only activates or deactivates leaves the state as it was and pushes
  nothing. There, ask which script is active, with
  ``SieveScript.query(filter=SieveScript.active())``.
- **Error types on 0.16.** Stalwart 0.16 names two errors differently:
  ``invalidScript`` for ``invalidSieve``, and ``scriptIsActive`` for
  ``sieveIsActive``. Stalwart 1.3.0 uses the specification's names. Code that
  must run on both compares with both.
- **Blobs of the same request.** ``"#text"`` works as the ``blob_id`` of a
  script, as above. ``SieveScript.validate`` doesn't take it, nor a reference
  to an earlier call's result: its answer's ``error`` then has the type
  ``blobNotFound``. Upload the text first, with ``session.upload``.
- **Activating by reference.** ``on_success_activate_script`` takes an id or a
  ``#`` creation id. Given a reference to an earlier call's result, such as
  ``found.ids[0]``, Stalwart ignores it and activates nothing.
- **Names.** Stalwart accepts a control character in a name, which the
  specification forbids, and gives a script a random name for an empty one.
  Names differing only in case are the same name on 1.3.0, and two names on
  0.16.
- **Leniency.** An empty script and one with bare LF line breaks are both
  accepted. ``is_active`` in an update's patch is accepted and acted on: don't
  rely on it, as another server refuses it.
- **The vacation response.** Its script is named ``managed`` on 1.3.0 and
  ``vacation`` on 0.16. Updating it is ``forbidden``, as specified. Destroying
  it, once it is deactivated, is allowed: it resets the vacation response.
- **Changes.** A query's ``can_calculate_changes`` is True, but there is no
  ``SieveScript/queryChanges`` to ask, nor ``SieveScript/changes``.
- **The implementation.** `.SieveSessionSettings.implementation` reads
  ``Stalwart v1.0.0`` on both versions.
