### 🟡 Suggestions

**1. `round.yaml` rejects a repeated invoice even when it belongs to different people.** `src/pkg/round.py:88` `_check_invoices`
Uniqueness is checked on `invoice` alone. Two cases are common:
- one visit, one invoice, split into a row per person;
- two providers that both number invoices from `1`.

In both, the second row is rejected. Consider keying on `(provider, invoice, person)`.
[Fix this →](https://claude.ai/code?q=Fix%20(this))

**2. `import --move` can delete files outside `--intake`.** `src/pkg/legacy.py:149` and `src/pkg/other.py:7`
`src = (intake / source).resolve()` does not confine the path.

**3. The third suggestion has no line citation.** See `src/pkg/third.py` for context.
Nothing else to add.

### 🟢 Nits

- **`swap_in` isn't atomic across files** (`swap.py:117-121`). A crash between two renames leaves a mix.
- **No lock on the round folder.** Two concurrent runs can interleave.

### ✅ Looks good
- Manifest entries are checked by hash.
- Paths are normalised before comparison.
