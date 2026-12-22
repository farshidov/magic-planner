# Notes for coding agents

If a parent folder on this machine has an `AGENTS.md`, read it first.

- Backend: Django in `backend/`. Client: React PWA in `frontend/`. See `README.md` for commands.
- Run the backend tests, `npm run lint` and `npm test` before you call a change done.
- Every query on user data must be limited to the signed-in user. Keep the row-level security policies in step with new tables.
- The assistant proposes; the API writes only after the user confirms.
- Never commit `.env`, keys, server addresses or real user data. This repository is public.
