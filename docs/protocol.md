# Approval, recovery and replay protocol

## State machine

The policy in [workflow.py](../latchloop/workflow.py) builds a real `transitions.Machine` with automatic transitions turned off. Each mutation starts from the persisted phase. Invalid moves roll back the transaction, including the command key.

| Event | Source → target | What commits with the event |
|---|---|---|
| draft | new → review | Frozen proposal, revision 1, content digest |
| revise | review → review | New revision and frozen replacement proposal |
| reject | review → rejected | Terminal decision, no tool call |
| approve | review → ready | Decision and one outbox row with the exact approved body |
| claim | ready → delivering | Attempt number, fresh token, expiry |
| reclaim | delivering → delivering | Replacement token after expiry; same logical effect |
| defer | delivering → ready | Retry timestamp after a known pre-send failure |
| ack | delivering → done | Matching receipt under the active lease |

A known pre-send failure can safely use bounded exponential backoff (1, 2, 4, …, 60 seconds). An unknown delivery outcome leaves the lease outstanding. Retrying after expiry is safe here **only** because the board deduplicates the operation.

## Four identities serve different purposes

1. **Command ID** is supplied by the caller and bound to the request fingerprint. Repeating an identical decision returns its original command result, even if the live run has since advanced. The response includes a separate latest snapshot. A changed request with the old ID is a conflict.
2. **Approval** binds both revision and SHA-256 of the canonical proposal. The draft may cycle from brief to detailed and back to brief; the earlier revision is still invalid.
3. **Effect key** hashes the tuple `[tool, run_id, revision, digest]`. The board atomically commits this key and the result. It rejects the same key with a different body. In the comparison control, a fresh deduplication slot is generated on every request instead.
4. **Lease token** changes with every claim. An expired or replaced owner cannot complete the newer worker’s attempt. A lease alone cannot stop an already-issued call; that is why the board also needs the effect key.

The runtime uses [SQLite BEGIN IMMEDIATE](https://www.sqlite.org/lang_transaction.html) to serialize short writes. Publication is outside the run transaction. The two files have separate [WALs](https://www.sqlite.org/wal.html) and do not commit atomically with one another.

## Inspectable evidence

Every event includes the full transition, sequence, timestamp, prior checksum and metadata. [Replay](../latchloop/journal.py) starts at the initial state and folds the stored events through the policy, without rerunning the current planner. It checks the final phase, approved content, logical key, attempt count and acknowledgement. A completed snapshot also checks the independently persisted board receipt.

The checksum chain detects accidental divergence, not a malicious database rewrite. A live snapshot observes two databases sequentially; the board may already have advanced. Incompatible future state-machine changes would require a versioned replay policy. No distributed clock or ledger notarization is implied.

## Local JSON API

Start `python -m latchloop serve`. Requests use `http://127.0.0.1:8789`, JSON bodies and the default loopback origin. No endpoint accepts a network destination or arbitrary tool name.

| Method and path | Body / result |
|---|---|
| GET /api/runs | Recent runs and fixture catalog |
| POST /api/runs | `{"scenario":"atlas","command_id":"start:1"}` |
| GET /api/runs/{id} | Checkpoint, delivery status, board rows and replayed journal |
| POST /api/runs/{id}/approve | Current revision, digest and new command ID |
| POST /api/runs/{id}/revise | Same fields; toggles brief versus detailed |
| POST /api/runs/{id}/reject | Same fields; closes the run without publishing |
| POST /api/runs/{id}/step | `{"fault":"none"}`, `{"fault":"interrupt"}` or `{"fault":"transient"}` |

The step route requests a worker attempt, not a decision. Eligibility, lease fencing and the stable effect key govern attempts. The response is 400 on malformed input, 404 on an unknown path/run, and 409 on stale decisions or unavailable leases.

### Minimal client

With the server running and the background worker stopped, paste this into a Python shell. Use a new command-ID namespace to begin a fresh scenario.

```python
import json
from urllib.request import Request, urlopen
from uuid import uuid4

def post(path, **body):
    req = Request("http://127.0.0.1:8789/api/runs" + path,
                  json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urlopen(req, timeout=5) as response:
        return json.load(response)["run"]

nonce = uuid4().hex
run = post("", scenario="atlas", command_id=nonce + ":start")
path = "/" + run["id"]
run = post(path + "/approve", revision=run["revision"], digest=run["digest"],
           command_id=nonce + ":approve")
print(post(path + "/step", fault="none")["phase"])  # done
```
