from collections import Counter, defaultdict
from models import (
    db,
    Assignment,
    Entry,
    Faculty,
    Room,
    Schedule,
    Section,
    Subject,
    Unavailable,
)
from scheduler import DAYS_COUNT, PERIODS_COUNT, solve

DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri']
MAX_WEEKLY_SLOTS = DAYS_COUNT * PERIODS_COUNT


class SchedulingError(Exception):
    """Domain error raised during schedule generation or publication."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _load_solver_inputs():
    """Load all master data into solver-ready structures."""
    assignments_rows = Assignment.query.all()
    rooms_rows = Room.query.all()
    unavailable_rows = Unavailable.query.all()

    assignments = [
        {
            'id': a.id,
            'faculty': a.faculty_id,
            'section': a.section_id,
            'students': a.section.student_count,
            'room_type': a.subject.room_type,
            'hours': a.weekly_hours,
        }
        for a in assignments_rows
    ]
    rooms = [
        {
            'id': r.id,
            'capacity': r.capacity,
            'type': r.room_type,
        }
        for r in rooms_rows
    ]
    unavailable = {(u.faculty_id, u.day, u.period) for u in unavailable_rows}
    return assignments, rooms, unavailable


def verify_schedule_entries(assignments, rooms, unavailable, entries):
    """Independently verify all hard scheduling constraints on a list of entries.

    Args:
        assignments: List of solver assignment dicts.
        rooms: List of solver room dicts.
        unavailable: Set of (faculty_id, day, period) tuples.
        entries: List of (assignment_id, day, period, room_id) tuples.

    Raises:
        SchedulingError: If any hard constraint is violated.
    """
    assignment_map = {a['id']: a for a in assignments}
    room_map = {r['id']: r for r in rooms}

    assignment_counts = Counter()
    faculty_slots = set()
    section_slots = set()
    room_slots = set()

    for assignment_id, day, period, room_id in entries:
        if assignment_id not in assignment_map:
            raise SchedulingError(
                f'Entry references unknown assignment {assignment_id}.', 422
            )
        if room_id not in room_map:
            raise SchedulingError(f'Entry references unknown room {room_id}.', 422)
        if not (0 <= day < DAYS_COUNT) or not (0 <= period < PERIODS_COUNT):
            raise SchedulingError(
                f'Invalid slot day={day}, period={period}.', 422
            )

        a = assignment_map[assignment_id]
        r = room_map[room_id]

        if (a['faculty'], day, period) in unavailable:
            raise SchedulingError(
                f'Faculty {a["faculty"]} is unavailable at day {day}, period {period}.',
                422,
            )
        if r['capacity'] < a['students']:
            raise SchedulingError(
                f'Room {room_id} capacity ({r["capacity"]}) is below section size ({a["students"]}).',
                422,
            )
        if r['type'] != a['room_type']:
            raise SchedulingError(
                f'Room {room_id} type ({r["type"]}) does not match subject room type ({a["room_type"]}).',
                422,
            )

        f_key = (a['faculty'], day, period)
        if f_key in faculty_slots:
            raise SchedulingError(
                f'Faculty clash detected for faculty {a["faculty"]} at day {day}, period {period}.',
                422,
            )
        faculty_slots.add(f_key)

        s_key = (a['section'], day, period)
        if s_key in section_slots:
            raise SchedulingError(
                f'Section clash detected for section {a["section"]} at day {day}, period {period}.',
                422,
            )
        section_slots.add(s_key)

        r_key = (room_id, day, period)
        if r_key in room_slots:
            raise SchedulingError(
                f'Room clash detected for room {room_id} at day {day}, period {period}.',
                422,
            )
        room_slots.add(r_key)

        assignment_counts[assignment_id] += 1

    for a in assignments:
        actual = assignment_counts[a['id']]
        if actual != a['hours']:
            raise SchedulingError(
                f'Assignment {a["id"]} scheduled {actual} hours instead of {a["hours"]}.',
                422,
            )


def _check_preconditions(assignments, rooms, unavailable):
    """Reject empty inputs or obvious capacity/hour overloads before solving."""
    if not assignments:
        raise SchedulingError(
            'Cannot generate a timetable without at least one teaching assignment.', 400
        )
    if not rooms:
        raise SchedulingError(
            'Cannot generate a timetable without at least one room.', 400
        )

    faculty_hours = defaultdict(int)
    section_hours = defaultdict(int)
    for a in assignments:
        faculty_hours[a['faculty']] += a['hours']
        section_hours[a['section']] += a['hours']

    for faculty_id, total in faculty_hours.items():
        blocked = sum(1 for (fid, _, _) in unavailable if fid == faculty_id)
        available = MAX_WEEKLY_SLOTS - blocked
        if total > MAX_WEEKLY_SLOTS or total > available:
            faculty = db.session.get(Faculty, faculty_id)
            name = faculty.name if faculty else f'Faculty #{faculty_id}'
            raise SchedulingError(
                f'{name} is assigned {total} weekly hours but only has {available} available slots.',
                422,
            )

    for section_id, total in section_hours.items():
        if total > MAX_WEEKLY_SLOTS:
            section = db.session.get(Section, section_id)
            name = section.name if section else f'Section #{section_id}'
            raise SchedulingError(
                f'{name} is assigned {total} weekly hours, exceeding the {MAX_WEEKLY_SLOTS}-slot weekly limit.',
                422,
            )


def generate_draft(time_limit_seconds=30):
    """Run CP-SAT solver, verify the result, and persist a new draft schedule."""
    assignments, rooms, unavailable = _load_solver_inputs()
    _check_preconditions(assignments, rooms, unavailable)

    status, entries = solve(
        assignments, rooms, unavailable, time_limit_seconds=time_limit_seconds
    )

    if status in ('OPTIMAL', 'FEASIBLE'):
        verify_schedule_entries(assignments, rooms, unavailable, entries)
        schedule = Schedule(status='draft')
        db.session.add(schedule)
        db.session.flush()
        for assignment_id, day, period, room_id in entries:
            db.session.add(
                Entry(
                    schedule_id=schedule.id,
                    assignment_id=assignment_id,
                    room_id=room_id,
                    day=day,
                    period=period,
                )
            )
        db.session.commit()
        return status, schedule

    if status == 'INFEASIBLE':
        raise SchedulingError(
            'No feasible timetable exists for the current assignments, room capacities, and unavailable slots.',
            422,
        )

    raise SchedulingError(
        f'Timetable solver timed out or did not finish (status: {status}). Please try again.',
        503,
    )


def publish_schedule(schedule_id):
    """Revalidate a draft schedule against current inputs and publish it atomically."""
    schedule = db.session.get(Schedule, schedule_id)
    if not schedule:
        raise SchedulingError('Schedule not found.', 404)
    if schedule.status == 'published':
        return schedule
    if schedule.status != 'draft':
        raise SchedulingError('Only draft schedules can be published.', 400)

    assignments, rooms, unavailable = _load_solver_inputs()
    entries = [
        (e.assignment_id, e.day, e.period, e.room_id) for e in schedule.entries
    ]
    verify_schedule_entries(assignments, rooms, unavailable, entries)

    Schedule.query.filter_by(status='published').update({'status': 'archived'})
    schedule.status = 'published'
    db.session.commit()
    return schedule


def invalidate_drafts():
    """Archive existing draft schedules when underlying master data changes."""
    Schedule.query.filter_by(status='draft').update({'status': 'archived'})


def get_active_schedule(schedule_id=None, include_drafts=False):
    """Return the requested schedule or the latest published schedule."""
    if schedule_id is not None:
        schedule = db.session.get(Schedule, schedule_id)
        if schedule and (include_drafts or schedule.status == 'published'):
            return schedule
        return None
    return (
        Schedule.query.filter_by(status='published')
        .order_by(Schedule.id.desc())
        .first()
    )


def build_timetable_grid(schedule, filter_type='section', filter_id=None):
    """Build a 5x6 grid of formatted cell strings for a section or faculty member."""
    grid = [['' for _ in range(PERIODS_COUNT)] for _ in range(DAYS_COUNT)]
    if not schedule or filter_id is None:
        return grid

    for entry in schedule.entries:
        assignment = entry.assignment
        if filter_type == 'faculty':
            if assignment.faculty_id != filter_id:
                continue
            detail = (
                f'{assignment.subject.code} - {assignment.subject.name}\n'
                f'Section: {assignment.section.name} | Room: {entry.room.name}'
            )
        else:
            if assignment.section_id != filter_id:
                continue
            detail = (
                f'{assignment.subject.code} - {assignment.subject.name}\n'
                f'{assignment.faculty.name} | Room: {entry.room.name}'
            )
        grid[entry.day][entry.period] = detail
    return grid
