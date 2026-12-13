# Dependency provenance

The lab installs two unmodified Python distributions from PyPI. It does not vendor their source code. The exact wheel SHA-256 digests are pinned in [requirements.txt](../requirements.txt).

| Dependency | Role | Upstream | License shipped with the wheel |
|---|---|---|---|
| [transitions 0.9.3](https://pypi.org/project/transitions/0.9.3/) | Executes state changes and rejects invalid triggers during command handling and independent journal replay | [pytransitions/transitions · 0.9.3](https://github.com/pytransitions/transitions/tree/0.9.3) | [MIT · Tal Yarkoni, Alexander Neumann](transitions-LICENSE.txt) |
| [six 1.17.0](https://pypi.org/project/six/1.17.0/) | Runtime dependency of transitions | [benjaminp/six](https://github.com/benjaminp/six) | [MIT · Benjamin Peterson](six-LICENSE.txt) |

The two notice files are exact copies from the installed wheel distributions. Their terms cover those upstream packages only; they are not a license grant for Latchloop’s original implementation or documentation.

The workflow topology, approval and delivery protocol, SQLite repositories, deterministic fixtures, browser workbench, transport and crash tests, and paired comparison are implemented in this repository. See [workflow.py](../latchloop/workflow.py) for the integration boundary.
