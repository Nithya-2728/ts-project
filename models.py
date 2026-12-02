from datetime import datetime, timezone
from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from sqlalchemy import event
from sqlalchemy.engine import Engine

db = SQLAlchemy()

VALID_ROOM_TYPES = ('lecture', 'lab')
VALID_SCHEDULE_STATUSES = ('draft', 'published', 'archived')


@event.listens_for(Engine, 'connect')
def _set_sqlite_pragma(dbapi_connection, _connection_record):
    """Enable SQLite foreign key enforcement for every connection."""
    cursor = dbapi_connection.cursor()
    cursor.execute('PRAGMA foreign_keys=ON')
    cursor.close()


class User(UserMixin, db.Model):
    """Application user account for authentication and role checks."""

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default='admin', nullable=False)


class Faculty(db.Model):
    """Teaching faculty member."""

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    department = db.Column(db.String(80), nullable=False)

    assignments = db.relationship('Assignment', back_populates='faculty', lazy=True)
    unavailable_slots = db.relationship(
        'Unavailable', back_populates='faculty', lazy=True, cascade='all, delete-orphan'
    )


class Subject(db.Model):
    """Academic subject with required room type (lecture or lab)."""

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    room_type = db.Column(db.String(20), nullable=False)

    __table_args__ = (
        db.CheckConstraint("room_type IN ('lecture', 'lab')", name='ck_subject_room_type'),
    )

    assignments = db.relationship('Assignment', back_populates='subject', lazy=True)


class Section(db.Model):
    """Student class section with enrollment count."""

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    student_count = db.Column(db.Integer, nullable=False)

    __table_args__ = (
        db.CheckConstraint('student_count > 0', name='ck_section_student_count'),
    )

    assignments = db.relationship('Assignment', back_populates='section', lazy=True)


class Room(db.Model):
    """Classroom or laboratory with capacity and room type."""

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    capacity = db.Column(db.Integer, nullable=False)
    room_type = db.Column(db.String(20), nullable=False)

    __table_args__ = (
        db.CheckConstraint('capacity > 0', name='ck_room_capacity'),
        db.CheckConstraint("room_type IN ('lecture', 'lab')", name='ck_room_room_type'),
    )

    entries = db.relationship('Entry', back_populates='room', lazy=True)


class Assignment(db.Model):
    """Teaching assignment linking faculty, subject, section, and weekly hours."""

    id = db.Column(db.Integer, primary_key=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey('faculty.id'), nullable=False)
    subject_id = db.Column(db.Integer, db.ForeignKey('subject.id'), nullable=False)
    section_id = db.Column(db.Integer, db.ForeignKey('section.id'), nullable=False)
    weekly_hours = db.Column(db.Integer, nullable=False)

    __table_args__ = (
        db.CheckConstraint('weekly_hours > 0', name='ck_assignment_weekly_hours'),
        db.UniqueConstraint(
            'faculty_id', 'subject_id', 'section_id', name='uq_assignment_triple'
        ),
    )

    faculty = db.relationship('Faculty', back_populates='assignments')
    subject = db.relationship('Subject', back_populates='assignments')
    section = db.relationship('Section', back_populates='assignments')
    entries = db.relationship('Entry', back_populates='assignment', lazy=True)


class Unavailable(db.Model):
    """Blocked faculty time slot (day 0-4, period 0-5)."""

    id = db.Column(db.Integer, primary_key=True)
    faculty_id = db.Column(db.Integer, db.ForeignKey('faculty.id'), nullable=False)
    day = db.Column(db.Integer, nullable=False)
    period = db.Column(db.Integer, nullable=False)

    __table_args__ = (
        db.CheckConstraint('day >= 0 AND day <= 4', name='ck_unavailable_day'),
        db.CheckConstraint('period >= 0 AND period <= 5', name='ck_unavailable_period'),
        db.UniqueConstraint('faculty_id', 'day', 'period', name='uq_unavailable_slot'),
    )

    faculty = db.relationship('Faculty', back_populates='unavailable_slots')


class Schedule(db.Model):
    """Generated timetable version (draft, published, or archived)."""

    id = db.Column(db.Integer, primary_key=True)
    status = db.Column(db.String(20), default='draft', nullable=False)
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    __table_args__ = (
        db.CheckConstraint(
            "status IN ('draft', 'published', 'archived')", name='ck_schedule_status'
        ),
    )

    entries = db.relationship(
        'Entry', back_populates='schedule', lazy=True, cascade='all, delete-orphan'
    )


class Entry(db.Model):
    """Single scheduled period in a timetable."""

    id = db.Column(db.Integer, primary_key=True)
    schedule_id = db.Column(
        db.Integer, db.ForeignKey('schedule.id', ondelete='CASCADE'), nullable=False
    )
    assignment_id = db.Column(
        db.Integer, db.ForeignKey('assignment.id'), nullable=False
    )
    room_id = db.Column(db.Integer, db.ForeignKey('room.id'), nullable=False)
    day = db.Column(db.Integer, nullable=False)
    period = db.Column(db.Integer, nullable=False)

    __table_args__ = (
        db.CheckConstraint('day >= 0 AND day <= 4', name='ck_entry_day'),
        db.CheckConstraint('period >= 0 AND period <= 5', name='ck_entry_period'),
        db.UniqueConstraint(
            'schedule_id', 'room_id', 'day', 'period', name='uq_entry_schedule_room_slot'
        ),
    )

    schedule = db.relationship('Schedule', back_populates='entries')
    assignment = db.relationship('Assignment', back_populates='entries')
    room = db.relationship('Room', back_populates='entries')
