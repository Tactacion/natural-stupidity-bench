# Security, privacy and takedown

## Reporting

Email **ikharbanda@wisc.edu**, or use GitHub's private vulnerability reporting on this
repository ("Security" tab, "Report a vulnerability"). Please do not open a public issue for any
of these:

- **Held-back data.** If you find the content of a held-back benchmark item anywhere (in this
  repository, its history, a dataset or a model's output), tell us privately. Publishing it
  would spoil the contamination check for everyone.
- **Personal data.** If you think an item identifies a real person, or you are in the source
  data and want an item removed, tell us which item (its `id`). We remove first and ask
  questions later.
- **Licensing.** If you think an item breaks its source's terms, tell us the item and the term.
- **Code.** Security problems in the harness, for example in the sandbox that runs model-written
  code for Tracks 2 and 3 (`nsb/scorers/lazy.py`).

We aim to answer within a week.

## What the repository never contains

- API keys. Paid model adapters read keys only from `~/.config/nsb/keys.toml` on your machine.
- Held-back items, and data whose license doesn't allow redistribution (see DATA_LICENSE.md). A
  pre-commit hook (`scripts/private_guard.py`) checks every commit for them.
