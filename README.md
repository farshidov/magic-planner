# Magic Planner

A Persian-first planner that connects goals to daily work. It runs in the browser, installs on a phone, and keeps working offline.

برنامه‌ریز شخصی فارسی: هدف، نتیجهٔ کلیدی، ابتکار عمل و وظیفه در یک ساختار، با تقویم جلالی، یادآور و کارکرد آفلاین.

## What it does

- Links **goal → key result → initiative → task**, and the server rejects a link that breaks this order.
- Builds a daily list ranked by due date, urgency and priority. The ranking is ordinary code, not AI.
- Shows a Jalali calendar, repeating tasks and reminders.
- Offers an optional AI assistant. It only proposes changes; nothing is saved until you confirm.

## Run it

You need Docker with Compose.

```bash
cp .env.example .env      # then fill in SECRET_KEY and POSTGRES_PASSWORD
docker compose up -d --build
```

Open <http://localhost:3088> and sign up. To create an admin:

```bash
docker compose exec api python manage.py createsuperuser
```

To put it on the internet, add an HTTPS reverse proxy in front of port 3088 and set `PUBLIC_BASE_URL`, `ALLOWED_HOSTS` and `CORS_ORIGINS` to your domain. Back up the `workgraph_pg` volume.

## How it is built

```mermaid
flowchart LR
  P[React PWA<br/>offline cache] --> N[nginx<br/>rate limits]
  N --> A[Django REST API]
  A --> D[(PostgreSQL<br/>row-level security)]
  A --> R[(Redis)]
  R --> W[Celery worker + beat]
  W --> D
  A -. optional .-> O[OpenAI]
```

Decisions worth knowing:

- **Data isolation.** Every query is limited to the signed-in user, and PostgreSQL row-level security enforces the same rule again. CI runs the backend tests with a database role that cannot bypass it.
- **Bad connections.** Downloads are checked against a hash before they are cached, stalled reads are retried on a new connection, and a password is never resent automatically.
- **Least privilege.** API containers run as a non-root user with a read-only file system.

## Develop

```bash
cd backend && python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python manage.py migrate && .venv/bin/python manage.py runserver 8000

cd frontend && npm install && npm run dev      # http://localhost:3000
```

Tests: `python manage.py test` in `backend`, and `npm run lint && npm test` in `frontend`.

## Known limits

- Password reset needs an email server. Without one, only an admin can help a user who forgot a password.
- The assistant needs your own OpenAI key and costs money. `GLOBAL_AI_DAILY_CAP` limits calls per user per day.
- The interface is in Persian.
- It has not been load-tested yet.

## Security

Please report a vulnerability privately through GitHub's **Security → Report a vulnerability**, not in a public issue.

## Licence

MIT, see [LICENSE](LICENSE). The bundled Estedad, Shabnam and Sahel fonts keep their own SIL Open Font Licences in `frontend/src/assets/fonts`.
