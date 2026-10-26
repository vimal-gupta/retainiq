# UI tests

The UI is plain HTML, CSS and JavaScript with no build step: `../static/index.html` (markup), `styles.css`, and classic scripts
that share one global scope and load in the order listed at the bottom of `index.html`
(`core, ask, entry, patients, session, team, import, admin, treatments, dashboard, actions, boot`; `boot.js` must stay last).
There is no inline script, so the Content-Security-Policy allows scripts from this origin only.

These tests load the real page and scripts in jsdom against a real server and database (the server is `serve.py`: the real app
with a scripted stand-in for the LLM). They cover sign-in, role-gated tabs, the forced password change, the dashboard, text
being rendered as text (not HTML), the import flow (errors, preview, confirm, undo) and the notes-to-CSV flow.

    cd sidequest_agent/web/ui_tests && npm install     # once (jsdom)
    uv run pytest sidequest_agent/tests/test_ui.py     # starts Postgres-backed test data and the server, runs `node --test`

They are skipped when Node or jsdom is missing; the JavaScript syntax check and the "no inline script" check need only Node.
When you add a script file, add it to `index.html` (a test checks that the page and the directory agree).
