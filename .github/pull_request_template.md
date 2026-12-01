## Summary

<!-- What does this change, and why? -->

## Related issue

<!-- Closes #... , or "none" -->

## Type of change

- [ ] Bug fix
- [ ] New feature
- [ ] Documentation only
- [ ] Refactor / cleanup (no behaviour change)
- [ ] Other (describe above)

## Testing

- [ ] Added or updated a test that fails without this change and passes with it (see CONTRIBUTING.md)
- [ ] `uv run pytest` passes
- [ ] `npm --prefix frontend run typecheck` passes (if the frontend changed)
- [ ] `uv run pytest -m e2e` (or `tests/e2e/smoke.py --quick`) passes (if the UI changed)
- [ ] `uv run python scripts/gen_reference.py` was re-run and the regenerated docs are committed (if a CLI flag,
  MCP tool, HTTP endpoint, or field description changed)

## Checklist

- [ ] Commits stage explicit paths (no `git add -A` / `git add .`)
- [ ] Docs under `docs/` are updated for any user-visible change
- [ ] No data, credentials, or absolute local paths were added to the tree
