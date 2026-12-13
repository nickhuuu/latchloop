# Running the lab

Use a local Python 3.11+ environment, a writable local filesystem and a browser. Only installation needs the package index. Workbench and CLI commands do not contact external services.

## Environment

From the repository root, create and activate a virtual environment:

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install --require-hashes --only-binary=:all: -r requirements.txt
python -m pip check
```

On Windows, activation is optional. Replace `python` below with `.\.venv\Scripts\python.exe` and use that executable for the install and check commands too.

For an offline machine, prepare the two pinned wheels elsewhere:

```sh
python -m pip download --require-hashes --only-binary=:all: -r requirements.txt -d wheels
python -m pip install --no-index --find-links wheels --require-hashes --only-binary=:all: -r requirements.txt
```

## Interactive lab

```sh
python -m latchloop serve --data .latchloop --port 8789
```

Use the printed loopback address. To restart, interrupt the server with Ctrl+C, then use the same directory and command. The run selector lists the most recently updated 25 runs. To inspect an older run, use its full ID from the JSON response or event journal:

```sh
python -m latchloop inspect RUN_ID --data .latchloop
```

## Background worker

The server does not launch a worker automatically. For unattended local delivery, start a **second** terminal at the same directory with the same virtual environment:

```sh
python -m latchloop worker --data .latchloop --limit 25
python -m latchloop worker --data .latchloop --watch --limit 25
```

The first command makes one bounded pass. The second polls every second until stopped. Only approved runs whose lease and backoff have elapsed are eligible. Refresh the browser to inspect progress. Stop the worker first if you want to manually exercise the interruption controls; otherwise it may deliver the note immediately after approval.

## Persistent data and limits

- `runs.sqlite3` holds checkpoints, commands, the journal and outbox. `board.sqlite3` holds independent tool receipts. Both use WAL and FULL synchronous mode. Keep both databases **and their SQLite sidecars** together on one host; do not use a shared network filesystem.
- For a clean lab, choose a fresh `--data` directory. Stop all writers before copying the directory for backup. Do not combine a board snapshot and a runtime snapshot from different experiments.
- All scenarios are synthetic. The demo accepts no tool URL and has no authentication, retention policy, distributed clock or migration manager. Do not expose the HTTP listener publicly or point it at business data.
- The short four-second lease illustrates recovery, not a production timeout recommendation. A real tool needs a lease policy matched to latency, a renewal strategy and a receiver-side idempotency window longer than its permitted retry horizon.

## Verification

```sh
python -m unittest discover -s tests -v
python -m latchloop wire-demo
python -m latchloop compare --runs 100 --every 4
```

The tests use temporary directories and dynamic loopback ports. The process-death test deliberately ends **only its child worker** with exit code 79. The HTTP scenario deliberately drops one response in a local child process. If creating subprocesses or local sockets is prohibited, report those checks as blocked rather than treating a CPU-only comparison as equivalent.
