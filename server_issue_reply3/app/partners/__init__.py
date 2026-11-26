"""Who is this partner, and what are their production credentials?

Staging needs none of this -- its credentials are constants shared by every UAT
partner. Production credentials are issued per partner, so a comparison is only
meaningful once the partner is known, and comparing against the *wrong* partner
produces a confident, specific, wrong answer.

The package boundary matters: everything that touches a file, a database or a
credential store lives here, and the diagnosis engine imports only
:mod:`app.partners.models` -- plain frozen data with no I/O behind it. That is
what keeps the engine deterministic and the whole rule set testable offline.
``tests/unit/test_import_boundary.py`` enforces it.
"""
