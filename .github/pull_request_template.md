## Summary

What changed and why:

## Verification

Commands run and results:

```text
```

## Checklist

- [ ] The tests for the changed code pass (`python3 -I cli/tests/step/test_land.py Land`); CI runs the whole suite
- [ ] `bash -n install.sh skills/orkestra/scripts/snap.sh skills/orkestra/scripts/overlap.sh` passes (if shell scripts changed)
- [ ] `VERSION` and `CHANGELOG.md` are unchanged (only a release pull request edits them)
- [ ] Any rule that must hold is enforced in code with a test, not only in prose
