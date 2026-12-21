jmapy-sieve
===========

The JMAP Sieve Scripts capability (RFC 9661) for `jmapy
<https://jmapy.github.io/jmapy/>`_, the asyncio JMAP client. It adds the data
type for the Sieve scripts that filter an account's incoming mail,
`.SieveScript`, with its methods, filters and models, typed like the rest of
jmapy.

.. code-block:: python

   async with start_session(
       login,
       SieveCapability
   ) as session:
       uploaded = await session.upload(
           b'require ["fileinto"];\r\nfileinto "Archive";\r\n',
           content_type="application/sieve"
       )
       response = await session.execute(
           SieveScript.set(
               create={
                   "new": SieveScript(
                       name="archive",
                       blob_id=uploaded.blob_id
                   )
               },
               on_success_activate_script="#new"
           )
       )

That stores a script and makes it the one the server runs on incoming mail.

Install
-------

.. code-block:: console

   $ pip install jmapy-sieve

This installs jmapy too, and ``uv add jmapy-sieve`` works the same. It needs
Python 3.12 or later, and installs as ``jmapy.capability.sieve``.

To build scripts in Python with `sievelib
<https://github.com/tonioo/sievelib>`_, install the extra, ``pip install
"jmapy-sieve[sievelib]"``: see :ref:`sievelib`.

.. toctree::
   :maxdepth: 2

   usage
   examples
   api

.. toctree::
   :caption: Other jmapy packages

   jmapy <https://jmapy.github.io/jmapy/>
   jmapy-mail <https://jmapy.github.io/jmapy-mail/>
   jmapy-submission <https://jmapy.github.io/jmapy-submission/>
   jmapy-vacationresponse <https://jmapy.github.io/jmapy-vacationresponse/>
   jmapy-mdn <https://jmapy.github.io/jmapy-mdn/>
   jmapy-quota <https://jmapy.github.io/jmapy-quota/>
   jmapy-contacts <https://jmapy.github.io/jmapy-contacts/>
   jmapy-stalwart <https://jmapy.github.io/jmapy-stalwart/>
