# Agent & Contributor Guidelines — Costco Adjust

## Living User Guide Rule (Mandatory)

`docs/USER_GUIDE.md` is the single source of truth for the instruction manual and user guide (also rendered live inside the app at `/guide`).

Whenever you **add, revise, rename, or remove** any of the following, you **must** update `docs/USER_GUIDE.md` in the **same change**:

1. Any page, tab, or user-visible workflow (`/`, `/receipts`, `/deals`, `/history`, `/settings`, `/guide`).
2. Any setting, default value, or `.env` variable.
3. Any receipt ingestion method, price/promo source, notification target, or known limitation.
4. `app/__init__.py` `__version__` (keep the header version and Change Log in `docs/USER_GUIDE.md` matching).

Always run `.venv/bin/pytest -v` before finishing — `tests/test_guide.py` automatically checks that `docs/USER_GUIDE.md` stays in sync with the app version, navigation routes, and environment settings.

## GitHub Release Notes Rule (Mandatory)

Whenever preparing an update, version bump, or tag to push to GitHub, **always** provide ready-to-paste GitHub Release notes in the response (title, concise summary of changes, contributor credit if applicable, and how to update) formatted in clean plain prose without em or en dashes.

## Return Receipt Safety Rule (Deferred Feature Guardrail)

Do **not** implement automatic deletion, auto-dismissal, or silent quantity subtraction when a return receipt is uploaded. False negatives (silently hiding a real refund owed on a newer repeat purchase, partial return, or price-adjustment slip) are worse than asking a user to tap **Dismiss** once. If return-receipt support is ever implemented later, it must route to a **Review Return** confirmation step where the user explicitly selects the matching original receipt and chooses **Ignore**, **Reduce quantity**, or **Dismiss**.
