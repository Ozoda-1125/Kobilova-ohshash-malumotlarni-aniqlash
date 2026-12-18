import os
import re
import sqlite3
from difflib import SequenceMatcher
from functools import wraps
from flask import Flask, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash

# .docx fayllarni o'qish uchun (pip install python-docx)
try:
    import docx
except ImportError:
    docx = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_NAME = os.path.join(BASE_DIR, "database.db")

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "anti_plagiat_super_secret_key")


def get_db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()

    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            username TEXT UNIQUE NOT NULL,
            group_name TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('student', 'teacher')),
            password_hash TEXT NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS assignments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject TEXT NOT NULL,
            title TEXT NOT NULL,
            max_similarity REAL NOT NULL DEFAULT 30.0
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            assignment_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            language TEXT NOT NULL,
            raw_content TEXT NOT NULL,
            normalized_tokens TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (assignment_id) REFERENCES assignments(id),
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS plagiarism_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            submission_id INTEGER NOT NULL,
            matched_submission_id INTEGER NOT NULL,
            similarity_percent REAL NOT NULL,
            matched_lines TEXT NOT NULL,
            checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (submission_id) REFERENCES submissions(id),
            FOREIGN KEY (matched_submission_id) REFERENCES submissions(id)
        )
    """)

    # Yangilangan fanlar ro'yxati
    cur.execute("SELECT COUNT(*) FROM assignments")
    if cur.fetchone()[0] == 0:
        cur.executemany(
            "INSERT INTO assignments (subject, title, max_similarity) VALUES (?, ?, ?)",
            [
                ("KOMPYUTERNI TASHKIL ETISH", "1-Laboratoriya ishi / Mustaqil ish", 30.0),
                ("KOMPYUTER GRAFIKASI", "1-Amaliy topshiriq / Loyiha", 30.0),
                ("KOMPYUTER ANIMATSIYASI", "1-Amaliy ish / Animatsiya tavsifi", 30.0),
                ("VEB DASTURLASH", "1-Laboratoriya: HTML/CSS/Flask", 25.0),
                ("ZAMONAVIY DASTURLASH TILLARI", "1-Laboratoriya: Algoritmlar va kodlar", 25.0),
            ]
        )

    conn.commit()
    conn.close()


# --- FAYLDAN MATN O'QISH FUNKSIYASI ---
def extract_text_from_file(file_storage):
    filename = file_storage.filename.lower()
    if filename.endswith(".docx"):
        if docx is None:
            raise ValueError("Word (.docx) fayllarini o‘qish uchun 'pip install python-docx' o‘rnatilgan bo‘lishi kerak.")
        document = docx.Document(file_storage)
        return "\n".join(p.text for p in document.paragraphs)
    else:
        # .txt, .py, .cpp, .html, .css, .js va boshqa matnli fayllar
        raw_bytes = file_storage.read()
        try:
            return raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return raw_bytes.decode("cp1251", errors="ignore")


# --- KOD VA MATNNI NORMALLASHTIRISH ALGORITMI ---
PYTHON_KEYWORDS = {
    "def", "return", "if", "elif", "else", "for", "while", "in", "range",
    "import", "from", "as", "class", "try", "except", "with", "True", "False",
    "None", "and", "or", "not", "print", "input", "int", "str", "float", "list", "len"
}

CPP_KEYWORDS = {
    "int", "float", "double", "char", "bool", "void", "return", "if", "else",
    "for", "while", "do", "switch", "case", "break", "continue", "include",
    "using", "namespace", "std", "cout", "cin", "endl", "main", "true", "false"
}


def normalize_content(text: str, language: str) -> str:
    if language in ("python", "cpp"):
        text = re.sub(r"#.*", "", text)
        text = re.sub(r"//.*", "", text)
        text = re.sub(r"/\*[\s\S]*?\*/", "", text)

        keywords = PYTHON_KEYWORDS if language == "python" else CPP_KEYWORDS
        tokens = re.findall(r"[A-Za-z_]\w*|\d+|==|!=|<=|>=|[+\-*/=<>(){}\[\]:;.,]", text)
        normalized = []
        for tok in tokens:
            if re.match(r"^[A-Za-z_]\w*$", tok) and tok not in keywords:
                normalized.append("VAR")
            elif re.match(r"^\d+$", tok):
                normalized.append("NUM")
            else:
                normalized.append(tok)
        return " ".join(normalized)
    else:
        cleaned = re.sub(r"[^\w\s]", "", text.lower())
        return " ".join(cleaned.split())


def compare_texts(raw1: str, norm1: str, raw2: str, norm2: str):
    ratio = SequenceMatcher(None, norm1, norm2).ratio() * 100
    lines1 = [l.strip() for l in raw1.splitlines() if l.strip()]
    lines2 = set(l.strip() for l in raw2.splitlines() if l.strip())
    matched = [l for l in lines1 if l in lines2]
    return round(ratio, 2), matched


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


# --- SAHIFALAR VA MARSHRUTLAR ---

@app.route("/")
def index():
    if "user_id" in session:
        return redirect(url_for("dashboard"))
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        full_name = request.form["full_name"].strip()
        username = request.form["username"].strip()
        group_name = request.form["group_name"].strip()
        role = request.form["role"]
        password = request.form["password"]

        conn = get_db()
        try:
            conn.execute(
                "INSERT INTO users (full_name, username, group_name, role, password_hash) VALUES (?, ?, ?, ?, ?)",
                (full_name, username, group_name, role, generate_password_hash(password))
            )
            conn.commit()
            flash("Ro‘yxatdan muvaffaqiyatli o‘tdingiz! Endi tizimga kiring.", "success")
            return redirect(url_for("login"))
        except sqlite3.IntegrityError:
            flash("Bu login (username) allaqachon band! Boshqasini tanlang.", "danger")
        finally:
            conn.close()

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form["username"].strip()
        password = request.form["password"]

        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        conn.close()

        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            session["full_name"] = user["full_name"]
            session["group_name"] = user["group_name"]
            session["role"] = user["role"]
            return redirect(url_for("dashboard"))
        else:
            flash("Login yoki parol noto‘g‘ri!", "danger")

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    conn = get_db()
    assignments = conn.execute("SELECT * FROM assignments ORDER BY id ASC").fetchall()
    total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    total_subs = conn.execute("SELECT COUNT(*) FROM submissions").fetchone()[0]
    total_reports = conn.execute("SELECT COUNT(*) FROM plagiarism_reports").fetchone()[0]
    conn.close()

    return render_template(
        "dashboard.html",
        assignments=assignments,
        total_users=total_users,
        total_subs=total_subs,
        total_reports=total_reports
    )


@app.route("/add_assignment", methods=["POST"])
@login_required
def add_assignment():
    if session.get("role") != "teacher":
        flash("Faqat o‘qituvchilar yangi topshiriq qo‘sha oladi.", "danger")
        return redirect(url_for("dashboard"))

    subject = request.form["subject"].strip()
    title = request.form["title"].strip()
    max_sim = float(request.form["max_similarity"])

    conn = get_db()
    conn.execute(
        "INSERT INTO assignments (subject, title, max_similarity) VALUES (?, ?, ?)",
        (subject, title, max_sim)
    )
    conn.commit()
    conn.close()
    flash("Yangi topshiriq ma’lumotlar bazasiga qo‘shildi!", "success")
    return redirect(url_for("dashboard"))


@app.route("/submit", methods=["POST"])
@login_required
def submit_work():
    assignment_id = int(request.form["assignment_id"])
    language = request.form["language"]
    raw_content = request.form.get("raw_content", "").strip()

    # Fayl yuklangan bo'lsa, uni o'qish
    uploaded_file = request.files.get("work_file")
    if uploaded_file and uploaded_file.filename:
        try:
            file_text = extract_text_from_file(uploaded_file).strip()
            if file_text:
                raw_content = file_text
        except Exception as e:
            flash(f"Faylni o‘qishda xatolik: {e}", "danger")
            return redirect(url_for("dashboard"))

    if not raw_content:
        flash("Matn/kod yozing yoki ichida ma’lumoti bor fayl yuklang!", "danger")
        return redirect(url_for("dashboard"))

    normalized = normalize_content(raw_content, language)
    conn = get_db()
    cur = conn.cursor()

    cur.execute(
        """INSERT INTO submissions (assignment_id, user_id, language, raw_content, normalized_tokens)
           VALUES (?, ?, ?, ?, ?)""",
        (assignment_id, session["user_id"], language, raw_content, normalized)
    )
    new_sub_id = cur.lastrowid

    previous_subs = cur.execute(
        """SELECT s.*, u.full_name, u.group_name
           FROM submissions s
           JOIN users u ON s.user_id = u.id
           WHERE s.assignment_id = ? AND s.id != ?""",
        (assignment_id, new_sub_id)
    ).fetchall()

    best_match = None
    highest_sim = 0.0
    best_matched_lines = []

    for old in previous_subs:
        sim, matched_lines = compare_texts(raw_content, normalized, old["raw_content"], old["normalized_tokens"])
        if sim >= highest_sim:
            highest_sim = sim
            best_match = old
            best_matched_lines = matched_lines

    report_id = None
    if best_match is not None:
        cur.execute(
            """INSERT INTO plagiarism_reports
               (submission_id, matched_submission_id, similarity_percent, matched_lines)
               VALUES (?, ?, ?, ?)""",
            (new_sub_id, best_match["id"], highest_sim, "\n".join(best_matched_lines))
        )
        report_id = cur.lastrowid

    conn.commit()
    conn.close()

    return redirect(url_for("view_result", submission_id=new_sub_id, report_id=report_id or 0))


@app.route("/result/<int:submission_id>/<int:report_id>")
@login_required
def view_result(submission_id, report_id):
    conn = get_db()
    sub = conn.execute("""
        SELECT s.*, u.full_name, u.group_name, a.subject, a.title, a.max_similarity
        FROM submissions s
        JOIN users u ON s.user_id = u.id
        JOIN assignments a ON s.assignment_id = a.id
        WHERE s.id = ?
    """, (submission_id,)).fetchone()

    report = None
    matched_sub = None
    if report_id > 0:
        report = conn.execute("SELECT * FROM plagiarism_reports WHERE id = ?", (report_id,)).fetchone()
        if report:
            matched_sub = conn.execute("""
                SELECT s.*, u.full_name, u.group_name
                FROM submissions s
                JOIN users u ON s.user_id = u.id
                WHERE s.id = ?
            """, (report["matched_submission_id"],)).fetchone()

    conn.close()
    return render_template("result.html", sub=sub, report=report, matched_sub=matched_sub)


@app.route("/reports")
@login_required
def reports():
    conn = get_db()
    all_reports = conn.execute("""
        SELECT r.id, r.similarity_percent, r.checked_at,
               s1.id AS sub_id, u1.full_name AS author_name, u1.group_name AS author_group,
               u2.full_name AS matched_name, a.subject, a.title, a.max_similarity
        FROM plagiarism_reports r
        JOIN submissions s1 ON r.submission_id = s1.id
        JOIN users u1 ON s1.user_id = u1.id
        JOIN submissions s2 ON r.matched_submission_id = s2.id
        JOIN users u2 ON s2.user_id = u2.id
        JOIN assignments a ON s1.assignment_id = a.id
        ORDER BY r.id DESC
    """).fetchall()
    conn.close()
    return render_template("reports.html", reports=all_reports)


@app.route("/database")
@login_required
def database_view():
    conn = get_db()
    users = conn.execute("SELECT id, full_name, username, group_name, role FROM users ORDER BY id DESC").fetchall()
    assignments = conn.execute("SELECT * FROM assignments ORDER BY id DESC").fetchall()
    submissions = conn.execute("""
        SELECT s.id, u.full_name, a.title, s.language, s.normalized_tokens, s.created_at
        FROM submissions s
        JOIN users u ON s.user_id = u.id
        JOIN assignments a ON s.assignment_id = a.id
        ORDER BY s.id DESC
    """).fetchall()
    reports = conn.execute("SELECT * FROM plagiarism_reports ORDER BY id DESC").fetchall()
    conn.close()
    return render_template(
        "database_view.html",
        users=users,
        assignments=assignments,
        submissions=submissions,
        reports=reports
    )


init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)