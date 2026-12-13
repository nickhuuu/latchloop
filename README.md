# Latchloop

**What if a tool commits its write, but the agent never receives the acknowledgement?**

A release-note agent filters synthetic changes, drafts a note, and waits for your approval. Its publishing tool commits to a separate database. Interrupt the worker between that commit and its checkpoint, restart it, and check the original receipt.

[中文演示](docs/guide.zh-CN.md) · [Protocol & API](docs/protocol.md) · [Run locally](docs/deployment.md) · [Design discussion](docs/design.zh-CN.md) · [Upstream credits](notices/README.md)

![Interrupted delivery in the local workbench: one attempt, one board post, no acknowledgement](docs/recovery-lab.png)

*The board has already written the note. The worker does not know that yet.*

## Try it

Python 3.11+ and a local disk. No API key, model download or cloud service. The planner is deterministic so both sides of a comparison receive the same workload.

```sh
python -m venv .venv
source .venv/bin/activate    # Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install --require-hashes --only-binary=:all: -r requirements.txt
python -m latchloop serve
```

Open [127.0.0.1:8789](http://127.0.0.1:8789/) and choose **Prepare first draft → Approve draft → Post & interrupt**. Wait for the four-second lease to expire, then select **Recover run**. Or restart the server with the same data directory in between.

| Checkpoint | Attempts | Visible posts | Recorded acknowledgements |
|---|---:|---:|---:|
| Approved | 0 | 0 | 0 |
| Board committed, reply lost | 1 | 1 | 0 |
| Original receipt recovered | 2 | 1 | 1 |

The UI deliberately pauses at the failure boundary. For a real connection failure, run the second command below: a separate Python process commits a post over loopback HTTP and closes the socket **before sending a status line**.

```sh
python -m latchloop demo
python -m latchloop wire-demo
python -m latchloop compare --runs 100 --every 4
python -m unittest discover -s tests -v
```

## Why task completion is a misleading metric

Two arms run the same state machine. Every fourth task loses its first acknowledgement; the lease clock advances without sleeping. Only the board's deduplication policy changes.

| Local experiment | Completed | Delivery attempts | Board posts | Duplicate posts |
|---|---:|---:|---:|---:|
| Append every delivery | 100 | 125 | 125 | **25** |
| Reuse the approved effect key | 100 | 125 | 100 | **0** |

Both arms report 100 completed tasks. Only one wrote the intended number of notes. [Measured output and environment](docs/sample-results.json) include local timings for reproducibility, not a production speed or reliability claim. The paired experiment uses local databases; the separate HTTP demo tests one dropped reply.

## How it works

```mermaid
sequenceDiagram
    participant R as Reviewer
    participant W as Worker
    participant C as Run DB
    participant B as Board DB
    R->>C: Approve revision + digest
    Note over C: Decision, outbox and journal commit together
    W->>C: Claim attempt 1 with lease A
    W->>B: Publish using key K
    B--xW: Receipt R lost after commit
    Note over W,C: Restart after lease A expires
    W->>C: Reclaim attempt 2 with lease B
    W->>B: Retry unchanged key K
    B-->>W: Return original receipt R
    W->>C: Acknowledge R under lease B
```

- **Policy:** [Transitions](https://github.com/pytransitions/transitions/tree/0.9.3) executes the allowed state changes. Its automatic shortcuts are disabled. The same engine validates the event history on replay.
- **Decision:** a command ID deduplicates a repeated request. A revision and content digest prevent an approval from following an edited draft, even if a later edit restores the original text.
- **Delivery:** the logical effect key stays stable across attempts. Each claim gets a new expiring lease token; a stale worker cannot acknowledge a newer attempt. No run-database transaction is held across the tool call.
- **Evidence:** a second SQLite database stores the actual publications and receipts. The journal preserves the reviewed payload instead of rerunning the current planner.

[Runtime](latchloop/runtime.py) · [Finite-state policy](latchloop/workflow.py) · [Board](latchloop/board.py) · [Journal](latchloop/journal.py) · [HTTP fault harness](latchloop/wire.py) · [Tests](tests/)

## Scope

Delivery is **at least once**. One visible publication depends on a receiver that durably deduplicates the same key and payload. The receiver must retain its key beyond the longest retry or manual recovery window. After expiry, reconcile with the receiver or ask a human before retrying. Local checkpoints alone cannot guarantee one effect for an arbitrary external tool.

The release fixtures, reviewer identity and board are illustrative. There is no authentication, hosted service, model inference, or real posting. The app listens only on loopback. For unattended local recovery after approval, use the [worker command](docs/deployment.md#background-worker) in a separate terminal.

## Provenance

Built on the unmodified MIT-licensed **transitions 0.9.3** engine and its **six 1.17.0** dependency. Latchloop adds the approval protocol, persistent outbox, fenced delivery, synthetic receiver, paired experiment, crash harness and workbench. See [dependency notices](notices/README.md) for sources, exact licenses and attribution boundaries.
