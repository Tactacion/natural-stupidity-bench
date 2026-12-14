# Contributing

Thanks for helping. NSB is small on purpose, and every number in it has to be defensible, so the
rules below are strict.

## Setup

```bash
make setup        # uv sync --all-extras, stockfish, pre-commit hooks
make lint         # ruff check + format check
make test         # pytest; tests that need held-back data or API keys skip
```

## Rules for data

1. **Real human data only.** Every Track 1 item comes from a real record of what people did,
   with `provenance = {source, url, license, original_id, redistributable}`. Never invent an
   item, an answer or a label.
2. **Language models format, they never label.** A model may reformat text; it may not produce
   answers, labels or human distributions. Anything a model drafted is marked `authored_by`.
3. **Check the license first.** Add the source to `data/SOURCES.md` with its license and whether
   it may be redistributed. Non-redistributable data stays local (`pool/restricted/`, gitignored).
4. **Never commit held-back items.** `benchmark/private/` and `pool/private/` are gitignored, and
   the pre-commit hook rejects held-back text anywhere else. Don't work around it.
5. **Write down decisions.** Design decisions and their reasons go in `NOTES.md`.

## Rules for results

- Label every result with its scope (for example "Claude-only pilot") until more than one model
  family is in.
- Report 95% cluster-bootstrap intervals, and compare models with paired tests on the same items
  (`nsb compare`). A claim that doesn't survive that isn't a claim.
- Run models at their default sampling for Crowd-Default, and record the settings (the harness
  does this).

## Contributing runs

Base vs instruct pairs and other model families are the most useful contribution. Run
`nsb run --models <your config>` on the public items, then open an issue or pull request with
the config and the results directory. To score a model on the held-back items, open an issue: the
maintainers run them, and publish aggregates only.

## Pull requests

- One topic per pull request, with tests for new code.
- `make lint` and `make test` must pass. CI runs both.
- Benchmark changes (`benchmark/`) go through `nsb/curate/select.py` only, and a benchmark change
  after `nsb-v1` is a new numbered release with a changelog.

By contributing you agree that your code is released under the MIT license (LICENSE).
