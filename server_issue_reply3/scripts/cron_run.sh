#!/usr/bin/env bash
# Cron entry point. Diagnoses partner tickets and SENDS the replies that pass
# every gate.
#
# **Sending is armed by configuration, not by this script.** With SEND_REPLIES=1
# in .env a scheduled run mails partners unattended, with nobody reading the
# reply first. With it unset the whole pipeline still runs -- read, diagnose,
# build the reply, run every gate, record the decision -- and delivers nothing,
# which is the state a laptop should stay in. Read a run's data/logs/runs.log
# `decision` lines before arming anything: SEND_ALLOWED names the mails that
# would have gone.
#
# There is deliberately no --send here. A flag on a cron line is a switch
# nobody sees; the arming decision belongs in .env where `--health` reports it.
#
# Locking, logging and error handling live in the Python entry point, which is
# portable and covered by tests. This wrapper only sets the working directory
# and the interpreter -- a shell script is the wrong place for logic that has to
# behave identically on a Mac and on the server.
#
# Exit codes: 0 ran (or skipped because another run holds the lock),
#             2 not configured, 3 a dependency is unreachable.
#
# Every one of those, including the skip, leaves a block in data/logs/runs.log.
# A run that writes nothing is indistinguishable from a quiet mailbox, which is
# how a wedged lock or a broken config goes unnoticed for a week.
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

# Headless unless someone deliberately says otherwise. This script is never
# interactive -- it is what a scheduler runs, and what a person runs to trigger
# a run by hand -- and a developer-key lookup starts Chromium through
# server_creds_share, whose local .env sets HEADED=1 so a human can watch a
# provisioning run. Inheriting that here opens a browser window in the middle
# of an unattended run. Overridable, so `HEADED=1 ./scripts/cron_run.sh` still
# works when you want to watch.
export HEADED="${HEADED:-0}"

PYTHON="${PYTHON:-$PROJECT_DIR/.venv/bin/python}"
LOG_DIR="${LOG_DIR:-$PROJECT_DIR/data/logs}"
mkdir -p "$LOG_DIR"

# Three files, three audiences, and the split is the point:
#
#   runs.log      the operator log -- one readable block per ticket, saying what
#                 happened and why. Written and rotated by the Python entry
#                 point. This is the one a human opens.
#   pipeline.log  the raw JSON event stream plus anything that escaped to
#                 stderr. For reconstructing a specific incident, and the only
#                 place a traceback can land.
#   cron.log      cron's own view: the stdout summary and the exit code.
#
# `pipeline.log` is the catch-all, so it is the one that must be truncated by
# something -- logrotate on a real box. It is deliberately not rotated here: a
# shell wrapper rotating a file it is simultaneously appending to loses lines,
# and the file that matters (runs.log) rotates itself in Python where the write
# is a single buffered append.
exec "$PYTHON" scripts/run_pipeline.py "$@" >>"$LOG_DIR/cron.log" 2>>"$LOG_DIR/pipeline.log"
