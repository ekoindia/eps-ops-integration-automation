"""Gmail adapters: reading approval mail, creating the two drafts, and sending them.

Sending exists here as of the owner's 2026-08-05 reversal of INV-1, and this package is the only
place in the tree allowed to name the Gmail send verb -- a whole-tree test in
``tests/unit/test_invariants.py`` confines ``send_draft`` to ``api.py``, ``ports.py`` and
``drafts.py``.

Two properties survive the reversal, and both are enforced rather than documented: sending only ever
*promotes an existing draft* (``drafts.send``, never ``messages.send``), and every send is gated on
``ALLOW_EMAIL_SEND`` checked in the same function body, one line before the call.
"""

from __future__ import annotations
