Examples
========

Each example runs in a session started as in :doc:`usage`, with both
``SieveCapability`` and ``BlobCapability``, and with these imports. The last
two examples need the ``sievelib`` extra.

.. code-block:: python

   from jmapy.capability.blob import Blob, DataSource, UploadObject
   from jmapy.orm.filtering import Comparator
   from sievelib.factory import FiltersSet

   from jmapy.capability.sieve import SieveScript
   from jmapy.capability.sieve.sievelib import (
       create_script,
       download_script,
       replace_script
   )

Store a script and make it the active one
-----------------------------------------

.. code-block:: python

   text = (
       'require ["fileinto"];\r\n'
       'if header :contains "List-Id" "jmap.ietf.org" {\r\n'
       '    fileinto "Lists";\r\n'
       "}\r\n"
   )
   uploaded = await session.upload(
       text.encode(),
       content_type="application/sieve"
   )
   response = await session.execute(
       SieveScript.set(
           create={
               "new": SieveScript(
                   name="lists",
                   blob_id=uploaded.blob_id
               )
           },
           on_success_activate_script="#new"
       )
   )
   stored = response.expect_first()
   script_id = stored.created["new"].id

A script's text is a blob, uploaded first. ``"#new"`` stands for the id the
script is given, so the call that stores it also makes it the one the server
runs on incoming mail. Had the server refused the script,
``stored.not_created["new"]`` would say why. The other examples use
``script_id``.

List the scripts with their text
--------------------------------

.. code-block:: python

   response = await session.execute(
       SieveScript.get().then(
           lambda got: Blob.get(got.list.all.blob_id)
       )
   )
   scripts, blobs = response.expect_all()
   text_of = {blob.id: blob.content().decode() for blob in blobs.list}
   for script in scripts.list:
       print(script.name, "(active)" if script.is_active else "")
       print(text_of[script.blob_id])

``SieveScript.get()`` with no ids gives every script of the account. The second
call reads the blob of each, in the same request: ``got.list.all.blob_id``
refers to the ``blob_id`` of every script the first call gives.

Download a script
-----------------

.. code-block:: python

   response = await session.execute(
       SieveScript.get([script_id])
   )
   script = response.expect_first().list[0]
   chunks = [
       chunk
       async for chunk in session.download(
           script,
           name="lists.siv",
           content_type="application/sieve"
       )
   ]
   downloaded = b"".join(chunks).decode()

``session.download`` needs no blob extension. It takes the script, for its
``blob_id``, and the name and type the server should send the file with.

Check a script before storing it
--------------------------------

.. code-block:: python

   broken = 'require ["fileinto"];\r\nfileinto "Lists"\r\nkeep;\r\n'
   uploaded = await session.upload(
       broken.encode(),
       content_type="application/sieve"
   )
   response = await session.execute(
       SieveScript.validate(uploaded.blob_id)
   )
   error = response.expect_first().error
   if error is not None:
       print(error.type, error.description)

The second line of ``broken`` lacks its semicolon. The server checks the blob
as it would a script and stores nothing: ``error`` is None for a script it
would take, and otherwise says what is wrong, and on which line.

Replace a script's text
-----------------------

.. code-block:: python

   response = await session.execute(
       Blob.upload(
           {
               "text": UploadObject(
                   data=[DataSource.from_text('redirect "me@example.org";\r\n')],
                   type="application/sieve"
               )
           }
       ).then(
           SieveScript.set(
               update={
                   script_id: {
                       SieveScript.blob_id: "#text"
                   }
               }
           )
       )
   )


With the blob extension the new text goes in the same request, and ``"#text"``
stands for the id its blob is given. The script keeps its id and its name, and
stays the active one.

Rename a script
---------------

.. code-block:: python

   response = await session.execute(
       SieveScript.set(
           update={
               script_id: {
                   SieveScript.name: "forward"
               }
           }
       )
   )
   renamed = response.expect_first()
   if renamed.not_updated:
       error = renamed.not_updated[script_id]
       print(error.type, error.existing_id)

Names are unique in an account. If another script has the name, the error's
type is ``alreadyExists`` and its ``existing_id`` is that script's id.

Find the active script
----------------------

.. code-block:: python

   response = await session.execute(
       SieveScript.query(
           filter=SieveScript.active()
       ).then(
           lambda found: SieveScript.get(found.ids)
       )
   )
   _, got = response.expect_all()
   active = got.list[0] if got.list else None

An account has at most one active script, and may have none.

List the scripts, the active one first
--------------------------------------

.. code-block:: python

   response = await session.execute(
       SieveScript.query(
           sort=[
               Comparator("isActive", is_ascending=False),
               SieveScript.name
           ]
       ).then(
           lambda found: SieveScript.get(found.ids)
       )
   )
   found, got = response.expect_all()
   by_id = {script.id: script for script in got.list}
   ordered = [by_id[found_id] for found_id in found.ids]

A query sorts by ``name`` and ``is_active``. A ``get`` gives the scripts in the
order the server likes, so they are put back in the query's.

Turn filtering off, and on again
--------------------------------

.. code-block:: python

   response = await session.execute(
       SieveScript.set(
           on_success_deactivate_script=True
       )
   )

No script is active now, and mail is delivered unfiltered. The scripts are all
still there, and activating one turns filtering back on:

.. code-block:: python

   response = await session.execute(
       SieveScript.set(
           on_success_activate_script=script_id
       )
   )
   changes = response.expect_first().updated or {}

``changes`` has each script whose ``is_active`` changed, by id.

Build a script with sievelib
----------------------------

.. code-block:: python

   filters = FiltersSet("rules")
   filters.addfilter(
       "jmap",
       [("List-Id", ":contains", "jmap.ietf.org")],
       [("fileinto", "Lists")]
   )
   filters.addfilter(
       "offers",
       [("Subject", ":contains", "special offer")],
       [("discard",)]
   )
   response = await session.execute(
       create_script(
           filters,
           activate=True
       )
   )
   _, stored = response.expect_all()
   rules_id = stored.created["script"].id

A ``FiltersSet`` is a list of rules, each with its conditions and actions.
``create_script`` sends its text and stores it as a script named as the set
is, in one request, and ``activate=True`` makes it the active one in place of
the script that was.

Change a script with sievelib
-----------------------------

.. code-block:: python

   response = await session.execute(
       SieveScript.get([rules_id])
   )
   script = response.expect_first().list[0]
   filters = await download_script(session, script)
   filters.addfilter(
       "boss",
       [("From", ":is", "boss@example.com")],
       [("fileinto", "Urgent")]
   )
   response = await session.execute(
       replace_script(
           script.id,
           filters
       )
   )

``download_script`` reads the script's text back into a ``FiltersSet``, with
the rules it had. ``replace_script`` sends the changed set as the script's new
text.

Remove a script
---------------

.. code-block:: python

   response = await session.execute(
       SieveScript.set(
           on_success_deactivate_script=True
       ).then(
           SieveScript.set(
               destroy=[rules_id]
           )
       )
   )
   _, removed = response.expect_all()

The server refuses to destroy the active script, with ``sieveIsActive``, so the
first call deactivates it. ``removed.destroyed`` has the id of the script that
is gone.
