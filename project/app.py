from functools import wraps
from datetime import date
import os
import sqlite3
import json
import base64
import binascii
from io import BytesIO
import numpy as np
from PIL import Image
import face_recognition
from flask import Flask, render_template, request, redirect, url_for, session, flash, jsonify, g
from werkzeug.security import generate_password_hash, check_password_hash

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(APP_DIR, "attendance.db")
app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or "change-this-development-secret-key"
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db

@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()

def init_db():
    db = sqlite3.connect(DATABASE)
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('admin','teacher'))
    );
    CREATE TABLE IF NOT EXISTS students (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        roll_no TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        course TEXT NOT NULL,
        semester TEXT NOT NULL,
        email TEXT DEFAULT ''
    );
    CREATE TABLE IF NOT EXISTS attendance (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id INTEGER NOT NULL,
        attendance_date TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('Present','Absent')),
        marked_by INTEGER,
        source TEXT DEFAULT 'manual',
        UNIQUE(student_id, attendance_date),
        FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE,
        FOREIGN KEY(marked_by) REFERENCES users(id) ON DELETE SET NULL
    );
    CREATE TABLE IF NOT EXISTS face_profiles (
        student_id INTEGER PRIMARY KEY,
        encoding_json TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
    );
    CREATE TABLE IF NOT EXISTS marks (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_id INTEGER NOT NULL,
        subject TEXT NOT NULL,
        assessment TEXT NOT NULL DEFAULT 'Internal',
        marks_obtained REAL NOT NULL,
        max_marks REAL NOT NULL,
        recorded_on TEXT NOT NULL,
        FOREIGN KEY(student_id) REFERENCES students(id) ON DELETE CASCADE
    );
    """)
    # Upgrade existing databases created by the original project.
    attendance_columns = [row[1] for row in db.execute("PRAGMA table_info(attendance)").fetchall()]
    if "source" not in attendance_columns:
        db.execute("ALTER TABLE attendance ADD COLUMN source TEXT DEFAULT 'manual'")
    existing = db.execute("SELECT id FROM users WHERE username = ?", ("admin",)).fetchone()
    if not existing:
        db.execute("INSERT INTO users(username,password_hash,role) VALUES(?,?,?)",
                   ("admin", generate_password_hash("Admin@123"), "admin"))
    db.commit()
    db.close()

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped

def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login"))
        if session.get("role") != "admin":
            flash("Administrator access is required for that action.", "error")
            return redirect(url_for("dashboard"))
        return view(*args, **kwargs)
    return wrapped

@app.route("/")
def index():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = get_db().execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]
            return redirect(url_for("dashboard"))
        flash("Invalid username or password.", "error")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    student_count = db.execute("SELECT COUNT(*) FROM students").fetchone()[0]
    today = date.today().isoformat()
    present_count = db.execute("SELECT COUNT(*) FROM attendance WHERE attendance_date=? AND status='Present'", (today,)).fetchone()[0]
    absent_count = db.execute("SELECT COUNT(*) FROM attendance WHERE attendance_date=? AND status='Absent'", (today,)).fetchone()[0]
    recent = db.execute("""SELECT a.attendance_date, a.status, a.source, s.roll_no, s.name
                           FROM attendance a JOIN students s ON s.id=a.student_id
                           ORDER BY a.attendance_date DESC, a.id DESC LIMIT 8""").fetchall()
    face_count = db.execute("SELECT COUNT(*) FROM face_profiles").fetchone()[0]
    return render_template("dashboard.html", student_count=student_count, present_count=present_count,
                           absent_count=absent_count, face_count=face_count, today=today, recent=recent)

@app.route("/students", methods=["GET", "POST"])
@login_required
def students():
    db = get_db()
    if request.method == "POST":
        if session.get("role") != "admin":
            flash("Only an administrator can add students.", "error")
            return redirect(url_for("students"))
        roll_no = request.form.get("roll_no", "").strip()
        name = request.form.get("name", "").strip()
        course = request.form.get("course", "").strip()
        semester = request.form.get("semester", "").strip()
        email = request.form.get("email", "").strip()
        if not all([roll_no, name, course, semester]):
            flash("Roll number, name, course and semester are required.", "error")
        else:
            try:
                db.execute("INSERT INTO students(roll_no,name,course,semester,email) VALUES(?,?,?,?,?)",
                           (roll_no, name, course, semester, email))
                db.commit()
                flash("Student added successfully.", "success")
                return redirect(url_for("students"))
            except sqlite3.IntegrityError:
                flash("That roll number already exists.", "error")
    q = request.args.get("q", "").strip()
    if q:
        rows = db.execute("""SELECT * FROM students WHERE roll_no LIKE ? OR name LIKE ? OR course LIKE ?
                             ORDER BY roll_no""", (f"%{q}%", f"%{q}%", f"%{q}%")).fetchall()
    else:
        rows = db.execute("SELECT * FROM students ORDER BY roll_no").fetchall()
    return render_template("students.html", students=rows, q=q)

@app.route("/students/<int:student_id>/delete", methods=["POST"])
@admin_required
def delete_student(student_id):
    db = get_db()
    db.execute("DELETE FROM students WHERE id=?", (student_id,))
    db.commit()
    flash("Student and related attendance records deleted.", "success")
    return redirect(url_for("students"))

@app.route("/attendance", methods=["GET", "POST"])
@login_required
def attendance():
    db = get_db()
    selected_date = request.values.get("attendance_date", date.today().isoformat())
    try:
        date.fromisoformat(selected_date)
    except (TypeError, ValueError):
        selected_date = date.today().isoformat()
        flash("Invalid date supplied; showing today's attendance.", "error")
    students_rows = db.execute("""
        SELECT s.*, a.status AS marked_status FROM students s
        LEFT JOIN attendance a ON a.student_id=s.id AND a.attendance_date=?
        ORDER BY s.roll_no
    """, (selected_date,)).fetchall()
    if request.method == "POST":
        for student in students_rows:
            status = request.form.get(f"status_{student['id']}", "Absent")
            if status not in ("Present", "Absent"):
                status = "Absent"
            db.execute("""INSERT INTO attendance(student_id,attendance_date,status,marked_by,source)
                          VALUES(?,?,?,?, 'manual')
                          ON CONFLICT(student_id,attendance_date)
                          DO UPDATE SET status=excluded.status, marked_by=excluded.marked_by, source='manual' """,
                       (student["id"], selected_date, status, session["user_id"]))
        db.commit()
        flash(f"Attendance saved for {selected_date}.", "success")
        return redirect(url_for("attendance", attendance_date=selected_date))
    return render_template("attendance.html", students=students_rows, selected_date=selected_date)

@app.route("/reports")
@login_required
def reports():
    db = get_db()
    start = request.args.get("start", date.today().replace(day=1).isoformat())
    end = request.args.get("end", date.today().isoformat())
    roll = request.args.get("roll_no", "").strip()
    query = """
        SELECT s.roll_no, s.name, s.course, a.attendance_date, a.status, a.source
        FROM attendance a JOIN students s ON s.id=a.student_id
        WHERE a.attendance_date BETWEEN ? AND ?
    """
    params = [start, end]
    if roll:
        query += " AND s.roll_no LIKE ?"
        params.append(f"%{roll}%")
    query += " ORDER BY a.attendance_date DESC, s.roll_no"
    rows = db.execute(query, params).fetchall()
    summary = db.execute("""
        SELECT s.roll_no, s.name,
        SUM(CASE WHEN a.status='Present' THEN 1 ELSE 0 END) AS present,
        SUM(CASE WHEN a.status='Absent' THEN 1 ELSE 0 END) AS absent,
        COUNT(a.id) AS total
        FROM students s LEFT JOIN attendance a ON a.student_id=s.id AND a.attendance_date BETWEEN ? AND ?
        GROUP BY s.id ORDER BY s.roll_no
    """, (start, end)).fetchall()
    return render_template("reports.html", rows=rows, summary=summary, start=start, end=end, roll=roll)

def decode_webcam_image(data_url):
    """Decode a browser webcam data URL as a contiguous uint8 RGB image."""
    if not isinstance(data_url, str) or not data_url.strip():
        raise ValueError("No webcam image received. Start the camera and try again.")
    if "," not in data_url:
        raise ValueError("Invalid webcam image format. Please capture the image again.")

    header, encoded = data_url.split(",", 1)
    if "base64" not in header.lower():
        raise ValueError("Invalid webcam image format. Expected a base64 image.")

    try:
        raw = base64.b64decode(encoded, validate=True)
        with Image.open(BytesIO(raw)) as pil_image:
            # Force a real RGB conversion, then copy into C-contiguous uint8 memory.
            rgb = pil_image.convert("RGB")
            rgb.load()
            image_array = np.array(rgb, dtype=np.uint8, copy=True, order="C")
    except (binascii.Error, OSError, ValueError) as exc:
        raise ValueError("The webcam image could not be decoded. Please retry.") from exc

    if image_array.ndim != 3 or image_array.shape[2] != 3 or image_array.size == 0:
        raise ValueError("Invalid webcam image. A non-empty RGB image is required.")

    # dlib requires uint8 grayscale or RGB image data; contiguous memory avoids
    # unsupported array-layout issues when passing the frame into dlib.
    image_array = np.ascontiguousarray(image_array, dtype=np.uint8)
    return image_array


def get_single_face_encoding(rgb_image):
    import numpy as np
    import face_recognition

    image = np.asarray(rgb_image, dtype=np.uint8)
    image = np.ascontiguousarray(image[:, :, :3])

    print("TEST 1: Starting face detection")

    locations = face_recognition.face_locations(
        image,
        number_of_times_to_upsample=1,
        model="hog"
    )

    print("TEST 2: Face detection successful")
    print("Detected faces:", len(locations))

    if len(locations) != 1:
        raise ValueError("Exactly one face must be visible.")

    print("TEST 3: Starting face encoding")

    encodings = face_recognition.face_encodings(
        image,
        known_face_locations=locations,
        num_jitters=1
    )

    print("TEST 4: Face encoding successful")

    if not encodings:
        raise ValueError("Could not encode face.")

    return encodings[0]


@app.route("/faces")
@login_required
def faces():
    rows = get_db().execute("""SELECT s.id, s.roll_no, s.name,
        CASE WHEN f.student_id IS NULL THEN 0 ELSE 1 END AS registered
        FROM students s LEFT JOIN face_profiles f ON f.student_id=s.id ORDER BY s.roll_no""").fetchall()
    return render_template("faces.html", students=rows)


@app.route("/api/register-face", methods=["POST"])
@login_required
def register_face():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(ok=False, message="Invalid request data."), 400
    try:
        student_id = int(payload.get("student_id", ""))
        if student_id <= 0:
            raise ValueError("Please select a valid student.")
        image = decode_webcam_image(payload.get("image", ""))
        encoding = get_single_face_encoding(image)
    except (ValueError, TypeError, OverflowError) as exc:
        return jsonify(ok=False, message=str(exc)), 400
    except Exception:
        app.logger.exception("Unexpected error while registering a face")
        return jsonify(ok=False, message="Face registration failed. Check the server console."), 500

    db = get_db()
    if db.execute("SELECT id FROM students WHERE id=?", (student_id,)).fetchone() is None:
        return jsonify(ok=False, message="Student not found."), 404

    db.execute(
        """INSERT INTO face_profiles(student_id, encoding_json)
           VALUES(?, ?)
           ON CONFLICT(student_id) DO UPDATE SET
               encoding_json=excluded.encoding_json,
               created_at=CURRENT_TIMESTAMP""",
        (student_id, json.dumps(encoding.tolist()))
    )
    db.commit()
    return jsonify(ok=True, message="Face profile registered successfully.")


@app.route("/face-attendance")
@login_required
def face_attendance():
    return render_template("face_attendance.html", today=date.today().isoformat())


@app.route("/api/recognize-attendance", methods=["POST"])
@login_required
def recognize_attendance():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(ok=False, message="Invalid request data."), 400
    try:
        image = decode_webcam_image(payload.get("image", ""))
        unknown = get_single_face_encoding(image)
    except (ValueError, TypeError, OverflowError) as exc:
        return jsonify(ok=False, message=str(exc)), 400
    except Exception:
        app.logger.exception("Unexpected error during face recognition")
        return jsonify(ok=False, message="Face recognition failed. Check the server console."), 500

    db = get_db()
    profiles = db.execute(
        """SELECT s.id, s.roll_no, s.name, f.encoding_json
           FROM face_profiles f JOIN students s ON s.id=f.student_id
           ORDER BY s.roll_no"""
    ).fetchall()
    if not profiles:
        return jsonify(ok=False, message="No face profiles registered yet."), 400

    try:
        known, valid_profiles = [], []
        for row in profiles:
            encoding = np.asarray(json.loads(row["encoding_json"]), dtype=np.float64)
            if encoding.shape == (128,) and np.isfinite(encoding).all():
                known.append(encoding)
                valid_profiles.append(row)
        if not known:
            return jsonify(ok=False, message="No valid face profiles found. Register the faces again."), 400
        distances = face_recognition.face_distance(known, unknown)
        best = int(np.argmin(distances))
        best_distance = float(distances[best])
    except (ValueError, TypeError, json.JSONDecodeError):
        app.logger.exception("Stored face profile data is invalid")
        return jsonify(ok=False, message="A saved face profile is damaged. Register the faces again."), 500
    except Exception:
        app.logger.exception("Face comparison failed")
        return jsonify(ok=False, message="Could not compare faces. Check the server console."), 500

    # This threshold is a starting point and must be tested with your camera.
    if best_distance > 0.48:
        return jsonify(ok=False, message="No confident match. Please retry or mark attendance manually."), 200

    student = valid_profiles[best]
    today = date.today().isoformat()
    db.execute(
        """INSERT INTO attendance(student_id, attendance_date, status, marked_by, source)
           VALUES(?, ?, 'Present', ?, 'face')
           ON CONFLICT(student_id, attendance_date) DO UPDATE SET
               status='Present', marked_by=excluded.marked_by, source='face'""",
        (student["id"], today, session["user_id"])
    )
    db.commit()
    return jsonify(
        ok=True,
        message=f"Attendance marked for {student['name']} ({student['roll_no']}).",
        distance=round(best_distance, 3)
    )


@app.route("/performance", methods=["GET", "POST"])
@login_required
def performance():
    db = get_db()
    if request.method == "POST":
        try:
            student_id_value = request.form.get("student_id", "").strip()
            subject = request.form.get("subject", "").strip()
            assessment = request.form.get("assessment", "Internal").strip() or "Internal"
            obtained = float(request.form.get("marks_obtained", ""))
            maximum = float(request.form.get("max_marks", ""))

            if not student_id_value:
                raise ValueError("Please select a student.")
            student_id = int(student_id_value)
            if not subject or not np.isfinite(obtained) or not np.isfinite(maximum):
                raise ValueError("Enter valid marks.")
            if maximum <= 0 or obtained < 0 or obtained > maximum:
                raise ValueError("Obtained marks must be between zero and maximum marks.")
            if not db.execute("SELECT id FROM students WHERE id=?", (student_id,)).fetchone():
                raise ValueError("Selected student does not exist.")

            db.execute(
                """INSERT INTO marks(
                       student_id, subject, assessment, marks_obtained, max_marks, recorded_on
                   ) VALUES(?, ?, ?, ?, ?, ?)""",
                (student_id, subject, assessment, obtained, maximum, date.today().isoformat())
            )
            db.commit()
            flash("Marks saved successfully.", "success")
            return redirect(url_for("performance"))
        except (ValueError, TypeError, OverflowError):
            flash("Select a student and enter valid marks. Obtained marks cannot exceed maximum marks.", "error")
    students_rows = db.execute("SELECT id,roll_no,name FROM students ORDER BY roll_no").fetchall()
    marks = db.execute("""SELECT m.*, s.roll_no, s.name,
        ROUND(100.0*m.marks_obtained/m.max_marks,1) AS percentage
        FROM marks m JOIN students s ON s.id=m.student_id ORDER BY m.recorded_on DESC, s.roll_no""").fetchall()
    averages = db.execute("""SELECT s.roll_no,s.name,ROUND(AVG(100.0*m.marks_obtained/m.max_marks),1) AS average
        FROM students s LEFT JOIN marks m ON m.student_id=s.id GROUP BY s.id ORDER BY s.roll_no""").fetchall()
    return render_template("performance.html", students=students_rows, marks=marks, averages=averages)


@app.route("/users", methods=["GET", "POST"])
@admin_required
def users():
    db = get_db()
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "teacher")
        if not username or len(password) < 8 or role not in ("admin", "teacher"):
            flash("Enter a username, a password of at least 8 characters, and a valid role.", "error")
        else:
            try:
                db.execute("INSERT INTO users(username,password_hash,role) VALUES(?,?,?)",
                           (username, generate_password_hash(password), role))
                db.commit()
                flash("User account created.", "success")
                return redirect(url_for("users"))
            except sqlite3.IntegrityError:
                flash("That username is already taken.", "error")
    rows = db.execute("SELECT id,username,role FROM users ORDER BY username").fetchall()
    return render_template("users.html", users=rows)

if __name__ == "__main__":
    init_db()
    app.run(debug=os.environ.get("FLASK_DEBUG", "0") == "1")
