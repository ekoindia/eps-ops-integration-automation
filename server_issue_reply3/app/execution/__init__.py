"""Calling the EPS API ourselves -- confined, gated, and off by default.

The one package in the system that sends a request to EPS. It exists so an
automated reply can carry the response the *corrected* request actually got,
which is what an operator did by hand in Postman.

The layout is the send path's, deliberately:

    policy.py     the reviewed billing / side-effect policy, one file
    gate.py       `decide` -- the ONE execution authorisation. Pure
    request.py    the canonical request, built from the contract, never a replay
    transport.py  the ONE network call. Host-pinned, capped, no redirects
    outcome.py    what came back, before any business meaning
    runner.py     glue, and the only caller of the transport

**`app/diagnosis/` never imports this package** -- it reads the plain
`ProbeEvidence` handed to it. And nothing here imports a model, a mailbox or the
drafter: whether to call the API is never a model's decision.
"""
