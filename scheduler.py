from collections import defaultdict
from ortools.sat.python import cp_model

DAYS_COUNT = 5
PERIODS_COUNT = 6


def solve(assignments, rooms, unavailable, time_limit_seconds=30):
    """Solve the weekly timetable constraint satisfaction problem using OR-Tools CP-SAT.

    Args:
        assignments: List of dicts with keys id, faculty, section, students, room_type, hours.
        rooms: List of dicts with keys id, capacity, type.
        unavailable: Set of (faculty_id, day, period) tuples.
        time_limit_seconds: Solver time limit in seconds.

    Returns:
        Tuple of (status_name, entries) where entries is a list of
        (assignment_id, day, period, room_id) tuples.
    """
    if not assignments:
        return 'INFEASIBLE', []

    model = cp_model.CpModel()
    x = {}
    groups = defaultdict(list)

    for a in assignments:
        for d in range(DAYS_COUNT):
            for p in range(PERIODS_COUNT):
                if (a['faculty'], d, p) in unavailable:
                    continue
                for r in rooms:
                    if r['capacity'] < a['students']:
                        continue
                    if r['type'] != a['room_type']:
                        continue
                    k = (a['id'], d, p, r['id'])
                    v = x[k] = model.NewBoolVar(str(k))
                    groups['assignment', a['id']].append(v)
                    groups['faculty', a['faculty'], d, p].append(v)
                    groups['section', a['section'], d, p].append(v)
                    groups['room', r['id'], d, p].append(v)

    for a in assignments:
        model.Add(sum(groups['assignment', a['id']]) == a['hours'])

    for k, variables in groups.items():
        if k[0] != 'assignment':
            model.Add(sum(variables) <= 1)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit_seconds
    status = solver.Solve(model)
    if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return solver.StatusName(status), [
            k for k, v in x.items() if solver.Value(v)
        ]
    return solver.StatusName(status), []
