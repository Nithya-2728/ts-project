# Smart Timetable Generator

A constraint-based academic timetable generator built with **Python Flask**, **SQLite + Flask-SQLAlchemy**, **OR-Tools CP-SAT**, **Flask-Login**, and **Flask-WTF**.

## Features
- **Admin Authentication & CSRF Protection**: Role-based admin access with hashed passwords and CSRF tokens on all state-changing requests.
- **Master Data CRUD**: Manage faculty, subjects (`lecture` / `lab`), sections, rooms, teaching assignments, and faculty unavailable slots.
- **CP-SAT Constraint Solver**: Automatically generates clash-free weekly timetables (Monday–Friday, 6 periods/day) respecting exact weekly hours, room capacities, room types, and faculty availability.
- **Draft & Publish Workflow**: Independently verifies solver output before saving a draft, revalidates on publish, and preserves any existing published schedule if generation fails.
- **Public Views & Export**: Filter published timetables by section or faculty, print cleanly, and export to CSV.

## Setup

1. Create and activate a virtual environment:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Configure environment variables:
   ```bash
   cp .env.example .env
   # Generate a secret key:
   python -c "import secrets; print(secrets.token_hex(32))"
   ```
4. Initialize the database and create an admin account:
   ```bash
   flask --app app init-db
   flask --app app create-admin
   ```
   Optionally seed sample data for a quick demo:
   ```bash
   flask --app app seed-demo
   ```
5. Run the development server:
   ```bash
   flask --app app run --debug
   ```
   Open `http://127.0.0.1:5000/login` to sign in as admin, or `http://127.0.0.1:5000/timetable` for the public timetable view.

## API & Route Summary
- `GET, POST /login` — Admin sign in
- `POST /logout` — Admin sign out
- `GET /admin` — Admin dashboard
- `GET, POST /admin/<entity>` — List/create `faculty`, `subject`, `section`, `room`, `assignment`, `unavailable`
- `POST /admin/<entity>/<id>/edit` — Update record
- `POST /admin/<entity>/<id>/delete` — Delete unused record
- `POST /api/generate` — Generate a verified draft schedule (`201`, `422` infeasible, `503` timeout)
- `POST /api/publish/<id>` — Publish a verified draft schedule
- `GET /timetable` — Public published timetable grid (filter by `type=section|faculty` and `id`)
- `GET /export` — Public CSV export of the published timetable

## Testing
```bash
.venv/bin/python -m pytest -v
```

## Known Limitations
- Baseline assumes 5 days (Mon–Fri), 6 periods per day, one faculty member per assignment, and one room per session.
- Finds feasible schedules rather than optimizing workload distribution across days.
