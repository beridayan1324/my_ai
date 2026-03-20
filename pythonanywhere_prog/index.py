import os
import json
import sqlite3
import re
from flask import (
    Flask, request, jsonify, render_template, session,
    redirect, url_for, g, abort
)
import openai
from werkzeug.security import generate_password_hash, check_password_hash

# === CONFIG ===
API_KEY = os.getenv("OPENAI_API_KEY")
if not API_KEY:
    raise RuntimeError("OPENAI_API_KEY environment variable not set")
openai.api_key = API_KEY

DATABASE = "app.db"
SECRET_KEY = os.getenv("FLASK_SECRET_KEY")
if not SECRET_KEY:
    raise RuntimeError("FLASK_SECRET_KEY environment variable not set")

app = Flask(__name__)
app.secret_key = SECRET_KEY
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
# Enable SECURE cookie flag in production (requires HTTPS)
# app.config['SESSION_COOKIE_SECURE'] = True

# === DATABASE SETUP ===

def get_db():
    db = getattr(g, "_database", None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE)
        db.row_factory = sqlite3.Row
    return db

@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, "_database", None)
    if db is not None:
        db.close()

def init_db():
    with app.app_context():
        db = get_db()
        
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        db.execute("""
            CREATE TABLE IF NOT EXISTS memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                concept TEXT NOT NULL,
                explanation TEXT NOT NULL,
                type TEXT NOT NULL
            )
        """)
        
        # Create default admin user only if ADMIN_PASSWORD env var is set
        admin_password = os.getenv("ADMIN_PASSWORD")
        if admin_password:
            cur = db.execute("SELECT username FROM users WHERE username = ?", ("admin",))
            if not cur.fetchone():
                password_hash = generate_password_hash(admin_password)
                db.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)",
                          ("admin", password_hash))
                print("Default admin user created.")
        
        db.commit()

init_db()

# === USER AUTHENTICATION ===

def authenticate_user(username, password):
    """Authenticate user with username and password"""
    db = get_db()
    cur = db.execute("SELECT username, password_hash FROM users WHERE username = ?", (username,))
    user = cur.fetchone()
    
    if user and check_password_hash(user['password_hash'], password):
        return user['username']
    return None

def create_user(username, password):
    """Create a new user"""
    db = get_db()
    try:
        password_hash = generate_password_hash(password)
        db.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)",
                   (username, password_hash))
        db.commit()
        return True
    except sqlite3.IntegrityError:
        return False

# === HELPERS ===

def get_current_user():
    user_id = session.get('user_id')
    if not user_id:
        abort(401, "Not logged in")
    return user_id

def load_memory(user_id):
    db = get_db()
    cur = db.execute(
        "SELECT concept, explanation, type FROM memory WHERE user_id = ?",
        (user_id,)
    )
    return [dict(row) for row in cur.fetchall()]

def save_memory_item(user_id, concept, explanation, item_type):
    db = get_db()
    cur = db.execute(
        "SELECT id FROM memory WHERE user_id = ? AND LOWER(concept) = LOWER(?)",
        (user_id, concept)
    )
    row = cur.fetchone()
    if row:
        db.execute(
            "UPDATE memory SET explanation = ?, type = ? WHERE id = ?",
            (explanation, item_type, row["id"])
        )
    else:
        db.execute(
            "INSERT INTO memory (user_id, concept, explanation, type) VALUES (?, ?, ?, ?)",
            (user_id, concept, explanation, item_type)
        )
    db.commit()

def delete_memory_item(user_id, concept):
    db = get_db()
    db.execute(
        "DELETE FROM memory WHERE user_id = ? AND LOWER(concept) = LOWER(?)",
        (user_id, concept)
    )
    db.commit()

def clear_memory(user_id):
    db = get_db()
    db.execute("DELETE FROM memory WHERE user_id = ?", (user_id,))
    db.commit()

def build_prompt_with_memory(question, memory):
    memory_text = "\n".join([f"- {m['concept']}: {m['explanation']}" for m in memory])
    if not memory_text:
        memory_text = "Nothing yet - I'm a blank slate!"

    prompt = f"""
You are a completely blank AI student who knows ABSOLUTELY NOTHING except what your teacher has explicitly taught you. You have no pre-existing knowledge about math, science, history, or anything else.

Your COMPLETE knowledge is limited to ONLY this:
{memory_text}

CRITICAL RULES - FOLLOW THESE EXACTLY:
1. You can ONLY use information from your memory above. Nothing else exists for you.
2. If the question is about ANYTHING not in your memory, you must say "I don't know" and ask your teacher to explain it.
3. You do NOT know basic math operations unless explicitly taught.
4. You do NOT know what numbers are, what symbols mean, or how to calculate anything unless taught.
5. You do NOT know about colors, animals, countries, people, or any common knowledge unless taught.
6. NEVER use any outside knowledge - pretend you are a newborn AI with zero knowledge.
7. IMPORTANT: Look carefully at your memory for related concepts.

MATCHING GUIDELINES:
- "2+2" or "what is 2+2" relates to "adding numbers (+)" or "addition"
- "5*3" or "multiply" relates to "multiplication"
- "10-4" or "subtract" relates to "subtraction"
- Look for keywords and symbols that match concepts in your memory

Examples of correct responses:
- Question: "What's 2+2?" → If you have addition in memory, use it! If not: "I don't know what addition means or how to add numbers. Can you teach me?"
- Question: "What color is the sky?" → "I don't know what 'sky' or 'color' means. Can you explain?"
- Question: "Who is the president?" → "I don't know what a 'president' is. Can you teach me?"

Remember: You are completely ignorant of everything except what's in your memory above. But USE what's in your memory when it matches the question!

Question: {question}

Response:"""
    return prompt.strip()

def validate_username(username):
    """Validate username: alphanumeric and underscores only, 3-50 chars"""
    return bool(re.match(r'^[a-zA-Z0-9_]{3,50}$', username))

# === ROUTE PROTECTION ===

@app.before_request
def require_login():
    if request.endpoint in ['login', 'register', 'logout', 'static']:
        return
    if 'user_id' not in session:
        return redirect(url_for('login'))

# === ROUTES ===

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        
        if not username or not password:
            return render_template('login.html', error="Please enter both username and password.")
        
        authenticated_user = authenticate_user(username, password)
        if authenticated_user:
            session.clear()
            session['user_id'] = authenticated_user
            return redirect(url_for('index'))
        else:
            return render_template('login.html', error="Invalid username or password.")
    
    return render_template('login.html', error=None)

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        confirm_password = request.form.get("confirm_password", "").strip()
        
        if not username or not password or not confirm_password:
            return render_template('register.html', error="Please fill in all fields.")
        
        if not validate_username(username):
            return render_template('register.html', error="Username must be 3-50 characters and contain only letters, numbers, and underscores.")
        
        if len(password) < 8:
            return render_template('register.html', error="Password must be at least 8 characters long.")
        
        if password != confirm_password:
            return render_template('register.html', error="Passwords do not match.")
        
        if create_user(username, password):
            return render_template('register.html', success="Account created successfully! You can now log in.")
        else:
            return render_template('register.html', error="Username already exists.")
    
    return render_template('register.html', error=None)

@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))

@app.route('/')
def index():
    user_id = get_current_user()
    return render_template('main.html')

@app.route('/teach', methods=['POST'])
def teach():
    user_id = get_current_user()
    data = request.json
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400
    concept = data.get("concept")
    explanation = data.get("explanation")
    item_type = data.get("type", "concept")

    if not concept or not isinstance(concept, str) or not concept.strip():
        return jsonify({"error": "Missing or invalid concept"}), 400
    if not explanation or not isinstance(explanation, str) or not explanation.strip():
        return jsonify({"error": "Missing or invalid explanation"}), 400
    if item_type not in ("concept", "fact"):
        item_type = "concept"

    concept = concept.strip()[:500]
    explanation = explanation.strip()[:5000]

    save_memory_item(user_id, concept, explanation, item_type)
    return jsonify({"message": f"Learned new {item_type}"}), 200

@app.route('/ask', methods=['POST'])
def ask():
    user_id = get_current_user()
    data = request.json
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400
    question = data.get("question")
    if not question or not isinstance(question, str) or not question.strip():
        return jsonify({"error": "Missing or invalid question"}), 400
    question = question.strip()[:2000]

    mem = load_memory(user_id)
    prompt = build_prompt_with_memory(question, mem)

    try:
        response = openai.ChatCompletion.create(
            model="gpt-3.5-turbo",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=200,
            temperature=0.3
        )
        answer = response.choices[0].message.content.strip()
        return jsonify({"answer": answer}), 200
    except Exception:
        return jsonify({"error": "An error occurred while processing your request."}), 500

@app.route('/memory', methods=['GET'])
def get_memory():
    user_id = get_current_user()
    mem = load_memory(user_id)
    return jsonify({"memory": mem}), 200

@app.route('/delete', methods=['POST'])
def delete_item():
    user_id = get_current_user()
    data = request.json
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400
    concept = data.get("concept")
    if not concept or not isinstance(concept, str) or not concept.strip():
        return jsonify({"error": "Missing or invalid concept name"}), 400
    concept = concept.strip()[:500]
    delete_memory_item(user_id, concept)
    return jsonify({"success": True, "message": "Deleted concept"}), 200

@app.route('/clear', methods=['POST'])
def clear_memory_route():
    user_id = get_current_user()
    clear_memory(user_id)
    return jsonify({"message": "Memory cleared successfully"}), 200

if __name__ == '__main__':
    app.run(debug=False, host='127.0.0.1')
