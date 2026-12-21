API reference
=============

The methods every data type gets from jmapy, such as ``SieveScript.get`` and
``SieveScript.query``, are in `jmapy's API reference
<https://jmapy.github.io/jmapy/api/requests.html>`_. This page has what
jmapy-sieve adds.

The capability
--------------

.. automodule:: jmapy.capability.sieve
   :members: SieveCapability, SieveAccountSettings, SieveSessionSettings

SieveScript
-----------

.. automodule:: jmapy.capability.sieve.sieve_script
   :members:

Scripts built with sievelib
---------------------------

This module needs the ``sievelib`` extra: see :ref:`sievelib`.

.. automodule:: jmapy.capability.sieve.sievelib
   :members:
