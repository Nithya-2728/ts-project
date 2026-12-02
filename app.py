import csv
import io
import os
from functools import wraps

import click
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import (
    LoginManager,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_wtf.csrf import CSRFProtect
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from models import (
    VALID_ROOM_TYPES,
    Assignment,
    Entry,
    Faculty,
    Room,
    Schedule,
    Section,
    Subject,
    Unavailable,
    User,
    db,
)
from scheduler import DAYS_COUNT, PERIODS_COUNT
from services import (
    DAYS,
    SchedulingError,
    build_timetable_grid,
    generate_draft,
    get_active_schedule,
    invalidate_drafts,
    publish_schedule,
)

load_dotenv()

ALLOWED_ENTITIES = {
    'faculty': Faculty,
    'subject': Subject,
    'section': Section,
    'room': Room,
    'assignment': Assignment,
    'unavailable': Unavailable,
}


def admin_required(view):
    """Require an authenticated user with the admin role."""

    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if current_user.role != 'admin':
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def _parse_int(value, field_name, min_val=None, max_val=None):
    """Parse an integer form field with optional inclusive bounds."""
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{field_name} must be a valid integer.') from exc
    if min_val is not None and parsed < min_val:
        raise ValueError(f'{field_name} must be at least {min_val}.')
    if max_val is not None and parsed > max_val:
        raise ValueError(f'{field_name} must be at most {max_val}.')
    return parsed


def _require_text(value, field_name):
    """Ensure a text field is non-empty after stripping whitespace."""
    cleaned = (value or '').strip()
    if not cleaned:
        raise ValueError(f'{field_name} is required.')
    return cleaned


def _is_referenced_by_published(entity, record):
    """Return True if the record is referenced by an active published schedule."""
    published_ids = [
        s.id for s in Schedule.query.filter_by(status='published').all()
    ]
    if not published_ids:
        return False

    if entity == 'room':
        return (
            Entry.query.filter(
                Entry.schedule_id.in_(published_ids), Entry.room_id == record.id
            ).first()
            is not None
        )
    if entity == 'assignment':
        return (
            Entry.query.filter(
                Entry.schedule_id.in_(published_ids),
                Entry.assignment_id == record.id,
            ).first()
            is not None
        )
    if entity in ('faculty', 'subject', 'section'):
        assignment_ids = [a.id for a in record.assignments]
        if not assignment_ids:
            return False
        return (
            Entry.query.filter(
                Entry.schedule_id.in_(published_ids),
                Entry.assignment_id.in_(assignment_ids),
            ).first()
            is not None
        )
    return False


def _save_entity_from_form(entity, form, instance=None):
    """Validate form input and create or update a master-data record."""
    if entity == 'faculty':
        name = _require_text(form.get('name'), 'Name')
        department = _require_text(form.get('department'), 'Department')
        record = instance or Faculty()
        record.name = name
        record.department = department
        return record

    if entity == 'subject':
        code = _require_text(form.get('code'), 'Subject code').upper()
        name = _require_text(form.get('name'), 'Subject name')
        room_type = _require_text(form.get('room_type'), 'Room type').lower()
        if room_type not in VALID_ROOM_TYPES:
            raise ValueError('Room type must be lecture or lab.')
        record = instance or Subject()
        record.code = code
        record.name = name
        record.room_type = room_type
        return record

    if entity == 'section':
        name = _require_text(form.get('name'), 'Section name')
        student_count = _parse_int(
            form.get('student_count'), 'Student count', min_val=1
        )
        record = instance or Section()
        record.name = name
        record.student_count = student_count
        return record

    if entity == 'room':
        name = _require_text(form.get('name'), 'Room name')
        capacity = _parse_int(form.get('capacity'), 'Capacity', min_val=1)
        room_type = _require_text(form.get('room_type'), 'Room type').lower()
        if room_type not in VALID_ROOM_TYPES:
            raise ValueError('Room type must be lecture or lab.')
        record = instance or Room()
        record.name = name
        record.capacity = capacity
        record.room_type = room_type
        return record

    if entity == 'assignment':
        faculty_id = _parse_int(form.get('faculty_id'), 'Faculty', min_val=1)
        subject_id = _parse_int(form.get('subject_id'), 'Subject', min_val=1)
        section_id = _parse_int(form.get('section_id'), 'Section', min_val=1)
        weekly_hours = _parse_int(
            form.get('weekly_hours'), 'Weekly hours', min_val=1, max_val=30
        )
        if not db.session.get(Faculty, faculty_id):
            raise ValueError('Selected faculty does not exist.')
        if not db.session.get(Subject, subject_id):
            raise ValueError('Selected subject does not exist.')
        if not db.session.get(Section, section_id):
            raise ValueError('Selected section does not exist.')
        record = instance or Assignment()
        record.faculty_id = faculty_id
        record.subject_id = subject_id
        record.section_id = section_id
        record.weekly_hours = weekly_hours
        return record

    if entity == 'unavailable':
        faculty_id = _parse_int(form.get('faculty_id'), 'Faculty', min_val=1)
        day = _parse_int(form.get('day'), 'Day', min_val=0, max_val=DAYS_COUNT - 1)
        period = _parse_int(
            form.get('period'), 'Period', min_val=0, max_val=PERIODS_COUNT - 1
        )
        if not db.session.get(Faculty, faculty_id):
            raise ValueError('Selected faculty does not exist.')
        record = instance or Unavailable()
        record.faculty_id = faculty_id
        record.day = day
        record.period = period
        return record

    abort(404)


def _has_dependencies(entity, record):
    """Check if deleting a record would violate foreign-key references."""
    if entity == 'faculty':
        if record.assignments:
            return 'Cannot delete faculty with existing teaching assignments.'
        if record.unavailable_slots:
            return 'Cannot delete faculty with recorded unavailable slots.'
    elif entity in ('subject', 'section'):
        if record.assignments:
            return f'Cannot delete {entity} referenced by teaching assignments.'
    elif entity in ('room', 'assignment'):
        if record.entries:
            return f'Cannot delete {entity} referenced by generated schedules.'
    return None


def create_app(test_config=None):
    """Flask application factory."""
    flask_app = Flask(__name__)
    secret_key = os.environ.get('SECRET_KEY') or 'dev-secret-key-change-in-production'
    default_db_uri = (
        'sqlite:////tmp/timetable.db'
        if os.environ.get('VERCEL')
        else 'sqlite:///timetable.db'
    )

    flask_app.config.update(
        SECRET_KEY=secret_key,
        SQLALCHEMY_DATABASE_URI=os.environ.get('DATABASE_URL', default_db_uri),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
    )
    if test_config:
        flask_app.config.update(test_config)

    db.init_app(flask_app)
    if not test_config:
        with flask_app.app_context():
            db.create_all()
    CSRFProtect(flask_app)

    login_manager = LoginManager(flask_app)
    login_manager.login_view = 'sign_in'

    @login_manager.user_loader
    def load_user(uid):
        return db.session.get(User, int(uid))

    @flask_app.route('/')
    def index():
        return redirect(url_for('timetable'))

    @flask_app.route('/setup', methods=['GET', 'POST'])
    def setup_admin():
        if User.query.filter_by(role='admin').count() > 0:
            return redirect(url_for('sign_in'))
        if request.method == 'POST':
            username = (request.form.get('username') or '').strip()
            password = request.form.get('password') or ''
            if not username or len(password) < 6:
                return (
                    render_template(
                        'setup.html',
                        error='Username is required and password must be at least 6 characters.',
                    ),
                    400,
                )
            admin = User(
                username=username,
                password_hash=generate_password_hash(password),
                role='admin',
            )
            db.session.add(admin)
            db.session.commit()
            login_user(admin)
            flash('Admin account created.', 'success')
            return redirect(url_for('dashboard'))
        return render_template('setup.html')

    @flask_app.route('/login', methods=['GET', 'POST'])
    def sign_in():
        if current_user.is_authenticated and current_user.role == 'admin':
            return redirect(url_for('dashboard'))
        needs_setup = User.query.filter_by(role='admin').count() == 0
        if request.method == 'POST':
            username = (request.form.get('username') or '').strip()
            password = request.form.get('password') or ''
            user = User.query.filter_by(username=username).first()
            if user and check_password_hash(user.password_hash, password):
                login_user(user)
                return redirect(url_for('dashboard'))
            return (
                render_template(
                    'login.html',
                    error='Invalid username or password.',
                    needs_setup=needs_setup,
                ),
                401,
            )
        return render_template('login.html', needs_setup=needs_setup)

    @flask_app.post('/logout')
    @admin_required
    def sign_out():
        logout_user()
        flash('You have been signed out.', 'info')
        return redirect(url_for('sign_in'))

    @flask_app.get('/admin')
    @admin_required
    def dashboard():
        counts = {
            'faculty': Faculty.query.count(),
            'subject': Subject.query.count(),
            'section': Section.query.count(),
            'room': Room.query.count(),
            'assignment': Assignment.query.count(),
            'unavailable': Unavailable.query.count(),
        }
        schedules = Schedule.query.order_by(Schedule.id.desc()).limit(10).all()
        return render_template(
            'dashboard.html', counts=counts, schedules=schedules
        )

    @flask_app.post('/admin/seed-demo')
    @admin_required
    def seed_demo_route():
        if _seed_demo_data():
            flash('Demo master data loaded.', 'success')
        else:
            flash('Master data already exists; demo seed skipped.', 'info')
        return redirect(url_for('dashboard'))

    @flask_app.route('/admin/<entity>', methods=['GET', 'POST'])
    @admin_required
    def manage_entity(entity):
        model = ALLOWED_ENTITIES.get(entity)
        if not model:
            abort(404)

        if request.method == 'POST':
            try:
                record = _save_entity_from_form(entity, request.form)
                db.session.add(record)
                invalidate_drafts()
                db.session.commit()
                flash(f'{entity.capitalize()} added successfully.', 'success')
                return redirect(url_for('manage_entity', entity=entity))
            except ValueError as err:
                db.session.rollback()
                flash(str(err), 'error')
            except IntegrityError:
                db.session.rollback()
                flash(
                    f'Duplicate or conflicting {entity} record. Please check unique fields.',
                    'error',
                )

        items = model.query.order_by(model.id.asc()).all()
        edit_id = request.args.get('edit', type=int)
        edit_item = db.session.get(model, edit_id) if edit_id else None

        context = {
            'entity': entity,
            'items': items,
            'edit_item': edit_item,
            'days': DAYS,
            'periods': range(1, PERIODS_COUNT + 1),
            'faculties': Faculty.query.order_by(Faculty.name.asc()).all(),
            'subjects': Subject.query.order_by(Subject.code.asc()).all(),
            'sections': Section.query.order_by(Section.name.asc()).all(),
        }
        return render_template('manage.html', **context)

    @flask_app.post('/admin/<entity>/<int:item_id>/edit')
    @admin_required
    def edit_entity(entity, item_id):
        model = ALLOWED_ENTITIES.get(entity)
        if not model:
            abort(404)
        record = db.session.get(model, item_id)
        if not record:
            abort(404)

        if _is_referenced_by_published(entity, record):
            flash(
                f'Cannot edit {entity} #{item_id} because it is referenced by the published schedule.',
                'error',
            )
            return redirect(url_for('manage_entity', entity=entity))

        try:
            _save_entity_from_form(entity, request.form, instance=record)
            invalidate_drafts()
            db.session.commit()
            flash(f'{entity.capitalize()} updated successfully.', 'success')
        except ValueError as err:
            db.session.rollback()
            flash(str(err), 'error')
        except IntegrityError:
            db.session.rollback()
            flash(
                f'Could not update {entity} due to a duplicate or constraint violation.',
                'error',
            )
        return redirect(url_for('manage_entity', entity=entity))

    @flask_app.post('/admin/<entity>/<int:item_id>/delete')
    @admin_required
    def delete_entity(entity, item_id):
        model = ALLOWED_ENTITIES.get(entity)
        if not model:
            abort(404)
        record = db.session.get(model, item_id)
        if not record:
            abort(404)

        dependency_error = _has_dependencies(entity, record)
        if dependency_error:
            flash(dependency_error, 'error')
            return redirect(url_for('manage_entity', entity=entity))

        try:
            db.session.delete(record)
            invalidate_drafts()
            db.session.commit()
            flash(f'{entity.capitalize()} deleted.', 'success')
        except IntegrityError:
            db.session.rollback()
            flash(f'Cannot delete {entity} because it is still referenced.', 'error')
        return redirect(url_for('manage_entity', entity=entity))

    @flask_app.post('/api/generate')
    @admin_required
    def api_generate():
        try:
            status, schedule = generate_draft()
            return jsonify({'status': status, 'schedule_id': schedule.id}), 201
        except SchedulingError as err:
            db.session.rollback()
            return jsonify({'status': 'ERROR', 'message': err.message}), err.status_code

    @flask_app.post('/api/publish/<int:schedule_id>')
    @admin_required
    def api_publish(schedule_id):
        try:
            schedule = publish_schedule(schedule_id)
            if request.accept_mimetypes.best == 'application/json':
                return jsonify({'status': 'published', 'schedule_id': schedule.id})
            flash(f'Schedule #{schedule.id} published.', 'success')
            return redirect(url_for('dashboard'))
        except SchedulingError as err:
            db.session.rollback()
            if request.accept_mimetypes.best == 'application/json':
                return jsonify({'status': 'ERROR', 'message': err.message}), err.status_code
            flash(err.message, 'error')
            return redirect(url_for('dashboard'))

    @flask_app.get('/timetable')
    def timetable():
        is_admin = current_user.is_authenticated and current_user.role == 'admin'
        requested_schedule_id = request.args.get('schedule_id', type=int)
        schedule = get_active_schedule(
            schedule_id=requested_schedule_id, include_drafts=is_admin
        )

        sections = Section.query.order_by(Section.name.asc()).all()
        faculties = Faculty.query.order_by(Faculty.name.asc()).all()

        filter_type = request.args.get('type', 'section')
        if filter_type not in ('section', 'faculty'):
            filter_type = 'section'

        filter_id = request.args.get('id', type=int)
        if filter_id is None:
            if filter_type == 'section' and sections:
                filter_id = sections[0].id
            elif filter_type == 'faculty' and faculties:
                filter_id = faculties[0].id

        grid = build_timetable_grid(
            schedule, filter_type=filter_type, filter_id=filter_id
        )
        return render_template(
            'timetable.html',
            schedule=schedule,
            days=DAYS,
            grid=grid,
            sections=sections,
            faculties=faculties,
            filter_type=filter_type,
            filter_id=filter_id,
            is_admin=is_admin,
        )

    @flask_app.get('/export')
    def export_csv():
        schedule = get_active_schedule(include_drafts=False)
        if not schedule:
            return Response('No published timetable available.\n', status=404, mimetype='text/plain')

        filter_type = request.args.get('type', 'section')
        filter_id = request.args.get('id', type=int)

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(['Day'] + [f'Period {p}' for p in range(1, PERIODS_COUNT + 1)])

        if filter_id is not None and filter_type in ('section', 'faculty'):
            grid = build_timetable_grid(
                schedule, filter_type=filter_type, filter_id=filter_id
            )
            for idx, day_name in enumerate(DAYS):
                row = [
                    cell.replace('\n', ' - ') if cell else 'Free'
                    for cell in grid[idx]
                ]
                writer.writerow([day_name] + row)
        else:
            sections = Section.query.order_by(Section.name.asc()).all()
            if sections:
                for section in sections:
                    writer.writerow([f'Section: {section.name}'] + [''] * PERIODS_COUNT)
                    grid = build_timetable_grid(
                        schedule, filter_type='section', filter_id=section.id
                    )
                    for idx, day_name in enumerate(DAYS):
                        row = [
                            cell.replace('\n', ' - ') if cell else 'Free'
                            for cell in grid[idx]
                        ]
                        writer.writerow([day_name] + row)

        return Response(
            output.getvalue(),
            mimetype='text/csv',
            headers={
                'Content-Disposition': 'attachment; filename=published_timetable.csv'
            },
        )

    @flask_app.cli.command('init-db')
    def init_db_command():
        """Create all database tables."""
        db.create_all()
        click.echo('Database initialized.')

    @flask_app.cli.command('create-admin')
    @click.option('--username', prompt=True)
    @click.option(
        '--password',
        prompt=True,
        hide_input=True,
        confirmation_prompt=True,
    )
    def create_admin_command(username, password):
        """Create an admin user account."""
        db.create_all()
        if User.query.filter_by(username=username).first():
            raise click.ClickException(f'User "{username}" already exists.')
        admin = User(
            username=username.strip(),
            password_hash=generate_password_hash(password),
            role='admin',
        )
        db.session.add(admin)
        db.session.commit()
        click.echo(f'Admin user "{username}" created.')

    def _seed_demo_data():
        """Populate sample master data if none exists. Return True if seeded."""
        if Faculty.query.first():
            return False

        f1 = Faculty(name='Dr. Priya Nair', department='Computer Science')
        f2 = Faculty(name='Prof. Arjun Mehta', department='Mathematics')
        s1 = Subject(code='CS101', name='Python Programming', room_type='lab')
        s2 = Subject(code='CS102', name='Database Systems', room_type='lecture')
        s3 = Subject(code='MA101', name='Discrete Mathematics', room_type='lecture')
        sec1 = Section(name='CSE-A', student_count=40)
        sec2 = Section(name='CSE-B', student_count=35)
        r1 = Room(name='LH-101', capacity=50, room_type='lecture')
        r2 = Room(name='LH-102', capacity=45, room_type='lecture')
        r3 = Room(name='LAB-1', capacity=45, room_type='lab')

        db.session.add_all([f1, f2, s1, s2, s3, sec1, sec2, r1, r2, r3])
        db.session.flush()

        db.session.add_all(
            [
                Assignment(
                    faculty_id=f1.id, subject_id=s1.id, section_id=sec1.id, weekly_hours=4
                ),
                Assignment(
                    faculty_id=f1.id, subject_id=s2.id, section_id=sec2.id, weekly_hours=4
                ),
                Assignment(
                    faculty_id=f2.id, subject_id=s3.id, section_id=sec1.id, weekly_hours=5
                ),
                Assignment(
                    faculty_id=f2.id, subject_id=s3.id, section_id=sec2.id, weekly_hours=4
                ),
                Unavailable(faculty_id=f1.id, day=0, period=0),
            ]
        )
        db.session.commit()
        return True

    @flask_app.cli.command('seed-demo')
    def seed_demo_command():
        """Seed sample master data for demonstration."""
        db.create_all()
        if _seed_demo_data():
            click.echo('Demo data seeded.')
        else:
            click.echo('Database already contains master data; skipping seed.')

    return flask_app


app = create_app()

if __name__ == '__main__':
    app.run(debug=True)
