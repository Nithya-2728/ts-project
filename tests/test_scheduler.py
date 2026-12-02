import pytest

from scheduler import solve
from services import SchedulingError, verify_schedule_entries


def test_exact_hours_and_availability():
    assignments = [
        dict(id=1, faculty=1, section=1, students=30, room_type='lecture', hours=4)
    ]
    rooms = [dict(id=1, capacity=40, type='lecture')]
    status, entries = solve(assignments, rooms, {(1, 0, 0)})
    assert status in ('FEASIBLE', 'OPTIMAL')
    assert len(entries) == 4
    assert all((d, p) != (0, 0) for _, d, p, _ in entries)
    assert len({(d, p) for _, d, p, _ in entries}) == 4


def test_incompatible_room():
    assignments = [
        dict(id=1, faculty=1, section=1, students=30, room_type='lab', hours=1)
    ]
    rooms = [dict(id=1, capacity=20, type='lecture')]
    status, entries = solve(assignments, rooms, set())
    assert status == 'INFEASIBLE' and not entries


def test_no_faculty_section_or_room_clashes():
    assignments = [
        dict(id=1, faculty=1, section=1, students=30, room_type='lecture', hours=5),
        dict(id=2, faculty=1, section=2, students=25, room_type='lecture', hours=5),
        dict(id=3, faculty=2, section=1, students=30, room_type='lab', hours=4),
    ]
    rooms = [
        dict(id=1, capacity=40, type='lecture'),
        dict(id=2, capacity=35, type='lab'),
    ]
    unavailable = {(1, 0, 0), (2, 1, 2)}
    status, entries = solve(assignments, rooms, unavailable)
    assert status in ('FEASIBLE', 'OPTIMAL')
    verify_schedule_entries(assignments, rooms, unavailable, entries)


def test_verify_schedule_entries_rejects_clash():
    assignments = [
        dict(id=1, faculty=1, section=1, students=20, room_type='lecture', hours=1),
        dict(id=2, faculty=1, section=2, students=20, room_type='lecture', hours=1),
    ]
    rooms = [
        dict(id=1, capacity=30, type='lecture'),
        dict(id=2, capacity=30, type='lecture'),
    ]
    with pytest.raises(SchedulingError, match='Faculty clash'):
        verify_schedule_entries(
            assignments,
            rooms,
            set(),
            [(1, 0, 0, 1), (2, 0, 0, 2)],
        )
