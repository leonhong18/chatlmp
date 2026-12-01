# Test UI extensions

Three small UI extensions for `scripts/ext-selftest.mjs` and `tests/test_ui_ext.py` (docs/extending.md, "UI
extensions"): `alpha` and `beta` load together in either order, each registering a view, a tool and one item in most
registries, beta importing one of alpha's modules the way a seams extension imports its parent markets'; `clash`
registers a tool with alpha's id, which must stop the app at start-up naming both.

    CHATLMP_UI_EXT=test-ext/alpha:test-ext/beta npm --prefix frontend run typecheck
    npm --prefix frontend run test:ext
