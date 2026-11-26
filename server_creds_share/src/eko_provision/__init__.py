"""Eko API credential provisioning agent.

Turns an onboarding-approval email into LIVE Eko API credentials sitting in an unsent Gmail
draft.  See ``docs/PLAN.md`` for the pipeline, the state machine, and the hard invariants.
"""

from __future__ import annotations

__version__ = "0.1.0"
