import re
import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from models import (
    Assignment,
    Faculty,
    Room,
    Schedule,
    Section,
    Subject,
    Unavailable,
    User,
    db,
)


@pytest.fixture
def app_ctx(tmp_path):
    db_file = tmp_path / 'test.db'
    app = create_app(
        {
            'TESTING': True,
            'SQLALCHEMY_DATABASE_URI': f'sqlite:///{db_file}',
            'WTF_CSRF_ENABLED': True,
        }
    )
    with app.app_context():
        db.create_all()
        admin = User(
            username='admin',
            password_hash=generate_password_hash('secret123'),
            role='admin',
        )
        viewer = User(
            username='student',
            password_hash=generate_password_hash('secret123'),
            role='student',
        )
        db.session.add_all([admin, viewer])
        db.session.commit()
        yield app


@pytest.fixture
def client(app_ctx):
    return app_ctx.test_client()


def _extract_csrf(html):
    match = re.search(
        r'name="csrf_token"\s+value="([^"]+)"', html.decode('utf-8')
    )
    assert match, 'CSRF token not found in HTML response'
    return match.group(1)


def _login_admin(client):
    resp = client.get('/login')
    token = _extract_csrf(resp.data)
    login_resp = client.post(
        '/login',
        data={'csrf_token': token, 'username': 'admin', 'password': 'secret123'},
        follow_redirects=True,
    )
    assert login_resp.status_code == 200
    return _extract_csrf(login_resp.data)


def test_anonymous_and_non_admin_blocked(client):
    assert client.get('/admin').status_code == 302
    assert client.post('/api/generate').status_code == 400  # missing CSRF
    resp = client.get('/login')
    token = _extract_csrf(resp.data)
    client.post(
        '/login',
        data={'csrf_token': token, 'username': 'student', 'password': 'secret123'},
    )
    assert client.get('/admin').status_code == 403


def test_csrf_required_on_mutations(client):
    _login_admin(client)
    resp = client.post('/api/generate')
    assert resp.status_code == 400


def test_end_to_end_crud_generate_publish_export(client, app_ctx):
    token = _login_admin(client)

    client.post(
        '/admin/faculty',
        data={'csrf_token': token, 'name': 'Dr. Rao', 'department': 'CS'},
    )
    client.post(
        '/admin/subject',
        data={
            'csrf_token': token,
            'code': 'CS101',
            'name': 'Python',
            'room_type': 'lecture',
        },
    )
    client.post(
        '/admin/section',
        data={'csrf_token': token, 'name': 'CSE-A', 'student_count': '30'},
    )
    client.post(
        '/admin/room',
        data={
            'csrf_token': token,
            'name': 'R-101',
            'capacity': '40',
            'room_type': 'lecture',
        },
    )

    with app_ctx.app_context():
        f_id = Faculty.query.first().id
        sub_id = Subject.query.first().id
        sec_id = Section.query.first().id

    client.post(
        '/admin/assignment',
        data={
            'csrf_token': token,
            'faculty_id': str(f_id),
            'subject_id': str(sub_id),
            'section_id': str(sec_id),
            'weekly_hours': '4',
        },
    )
    client.post(
        '/admin/unavailable',
        data={
            'csrf_token': token,
            'faculty_id': str(f_id),
            'day': '0',
            'period': '0',
        },
    )

    gen_resp = client.post('/api/generate', data={'csrf_token': token})
    assert gen_resp.status_code == 201
    gen_json = gen_resp.get_json()
    assert gen_json['status'] in ('FEASIBLE', 'OPTIMAL')
    sched_id = gen_json['schedule_id']

    pub_resp = client.post(
        f'/api/publish/{sched_id}',
        data={'csrf_token': token},
        headers={'Accept': 'application/json'},
    )
    assert pub_resp.status_code == 200
    assert pub_resp.get_json()['status'] == 'published'

    tt_resp = client.get(f'/timetable?type=section&id={sec_id}')
    assert tt_resp.status_code == 200
    assert b'CS101 - Python' in tt_resp.data

    csv_resp = client.get(f'/export?type=section&id={sec_id}')
    assert csv_resp.status_code == 200
    assert b'Period 1' in csv_resp.data
    assert b'CS101 - Python' in csv_resp.data


def test_failed_generation_preserves_published_schedule(client, app_ctx):
    token = _login_admin(client)
    with app_ctx.app_context():
        f = Faculty(name='Dr. Rao', department='CS')
        sub = Subject(code='CS101', name='Python', room_type='lecture')
        sec = Section(name='CSE-A', student_count=30)
        room = Room(name='R-101', capacity=40, room_type='lecture')
        db.session.add_all([f, sub, sec, room])
        db.session.flush()
        db.session.add(
            Assignment(
                faculty_id=f.id,
                subject_id=sub.id,
                section_id=sec.id,
                weekly_hours=2,
            )
        )
        db.session.commit()

    gen_resp = client.post('/api/generate', data={'csrf_token': token})
    sched_id = gen_resp.get_json()['schedule_id']
    client.post(f'/api/publish/{sched_id}', data={'csrf_token': token})

    # Add an impossible lab assignment with no lab rooms
    with app_ctx.app_context():
        f = Faculty.query.first()
        sec = Section.query.first()
        lab_sub = Subject(code='CS102L', name='Python Lab', room_type='lab')
        db.session.add(lab_sub)
        db.session.flush()
        db.session.add(
            Assignment(
                faculty_id=f.id,
                subject_id=lab_sub.id,
                section_id=sec.id,
                weekly_hours=2,
            )
        )
        db.session.commit()

    fail_resp = client.post('/api/generate', data={'csrf_token': token})
    assert fail_resp.status_code == 422

    with app_ctx.app_context():
        published = Schedule.query.filter_by(status='published').all()
        assert len(published) == 1
        assert published[0].id == sched_id
