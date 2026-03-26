import os
import re
import sqlite3
from flask import (
    Flask, request, jsonify, render_template_string, session,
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

ALLOWED_TYPES = {"concept", "fact"}
MAX_CONCEPT_LEN = 200
MAX_EXPLANATION_LEN = 2000
MIN_PASSWORD_LEN = 8
MIN_USERNAME_LEN = 3
MAX_USERNAME_LEN = 64

app = Flask(__name__)
app.secret_key = SECRET_KEY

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

        # Create default admin user only if it doesn't exist.
        # Password is read from environment; no default credentials are printed or hardcoded.
        admin_password = os.getenv("ADMIN_DEFAULT_PASSWORD")
        if admin_password:
            cur = db.execute("SELECT username FROM users WHERE username = ?", ("admin",))
            if not cur.fetchone():
                password_hash = generate_password_hash(admin_password)
                db.execute(
                    "INSERT INTO users (username, password_hash) VALUES (?, ?)",
                    ("admin", password_hash)
                )
                # Do NOT print credentials to logs
        db.commit()


init_db()

# === USER AUTHENTICATION ===

def authenticate_user(username, password):
    """Authenticate user with username and password"""
    db = get_db()
    cur = db.execute(
        "SELECT username, password_hash FROM users WHERE username = ?",
        (username,)
    )
    user = cur.fetchone()
    if user and check_password_hash(user['password_hash'], password):
        return user['username']
    return None


def create_user(username, password):
    """Create a new user"""
    db = get_db()
    try:
        password_hash = generate_password_hash(password)
        db.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            (username, password_hash)
        )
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
    # Parameterized query — no injection risk
    cur = db.execute(
        "SELECT concept, explanation, type FROM memory WHERE user_id = ?",
        (user_id,)
    )
    rows = cur.fetchall()
    # Validate/sanitize each row coming from DB before returning
    result = []
    for row in rows:
        result.append({
            "concept": str(row["concept"])[:MAX_CONCEPT_LEN],
            "explanation": str(row["explanation"])[:MAX_EXPLANATION_LEN],
            "type": row["type"] if row["type"] in ALLOWED_TYPES else "concept"
        })
    return result


def save_memory_item(user_id, concept, explanation, item_type):
    db = get_db()
    # Both queries are fully parameterized
    cur = db.execute(
        "SELECT id FROM memory WHERE user_id = ? AND LOWER(concept) = LOWER(?)",
        (user_id, concept)
    )
    row = cur.fetchone()
    if row:
        db.execute(
            "UPDATE memory SET explanation = ?, type = ? WHERE id = ? AND user_id = ?",
            (explanation, item_type, row["id"], user_id)
        )
    else:
        db.execute(
            "INSERT INTO memory (user_id, concept, explanation, type) VALUES (?, ?, ?, ?)",
            (user_id, concept, explanation, item_type)
        )
    db.commit()


def delete_memory_item(user_id, concept):
    db = get_db()
    # Parameterized query — no injection risk; user_id enforces ownership (IDOR fix)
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
    memory_text = "\n".join([
        f"- {re.sub(chr(10)+chr(13), ' ', m['concept'])}: {re.sub(chr(10)+chr(13), ' ', m['explanation'])}"
        for m in memory
    ])
    if not memory_text:
        memory_text = "Nothing yet - I'm a blank slate!"

    # Strip control characters from question
    safe_question = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", question)

    prompt = f"""
You are a completely blank AI student who knows ABSOLUTELY NOTHING except what your teacher has explicitly taught you.

Your COMPLETE knowledge is limited to ONLY this:
{memory_text}

CRITICAL RULES:
1. You can ONLY use information from your memory above.
2. If the question is about ANYTHING not in your memory, say "I don't know" and ask your teacher.
3. NEVER use any outside knowledge.

Question: {safe_question}

Response:"""
    return prompt.strip()


# === ROUTE PROTECTION ===

@app.before_request
def require_login():
    if request.endpoint in ['login', 'register', 'logout', 'static']:
        return
    if 'user_id' not in session:
        return redirect(url_for('login'))


# === INPUT VALIDATION HELPERS ===

def validate_username(username):
    """Allow only alphanumeric + underscore, 3-64 chars."""
    return (
        isinstance(username, str)
        and MIN_USERNAME_LEN <= len(username) <= MAX_USERNAME_LEN
        and re.match(r'^[a-zA-Z0-9_]+$', username) is not None
    )


def validate_password(password):
    """Require at least 8 chars, one uppercase, one digit."""
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LEN:
        return False, f"Password must be at least {MIN_PASSWORD_LEN} characters long."
    if not re.search(r'[A-Z]', password):
        return False, "Password must contain at least one uppercase letter."
    if not re.search(r'[0-9]', password):
        return False, "Password must contain at least one digit."
    return True, ""


# === ROUTES ===

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()

        if not username or not password:
            return render_template_string(
                LOGIN_HTML, error="Please enter both username and password."
            )

        authenticated_user = authenticate_user(username, password)
        if authenticated_user:
            session.clear()
            session['user_id'] = authenticated_user
            return redirect(url_for('index'))
        else:
            return render_template_string(
                LOGIN_HTML, error="Invalid username or password."
            )

    return render_template_string(LOGIN_HTML, error=None)


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        confirm_password = request.form.get("confirm_password", "").strip()

        if not username or not password or not confirm_password:
            return render_template_string(
                REGISTER_HTML, error="Please fill in all fields."
            )

        if not validate_username(username):
            return render_template_string(
                REGISTER_HTML,
                error=f"Username must be {MIN_USERNAME_LEN}-{MAX_USERNAME_LEN} characters, alphanumeric/underscore only."
            )

        pw_ok, pw_msg = validate_password(password)
        if not pw_ok:
            return render_template_string(REGISTER_HTML, error=pw_msg)

        if password != confirm_password:
            return render_template_string(
                REGISTER_HTML, error="Passwords do not match."
            )

        if create_user(username, password):
            return render_template_string(
                REGISTER_HTML,
                success="Account created successfully! You can now log in."
            )
        else:
            return render_template_string(
                REGISTER_HTML, error="Username already exists."
            )

    return render_template_string(REGISTER_HTML, error=None)


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/')
def index():
    get_current_user()  # Abort 401 if not logged in
    return render_template_string(MAIN_HTML)


@app.route('/teach', methods=['POST'])
def teach():
    user_id = get_current_user()
    data = request.json
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400

    concept = data.get("concept", "")
    explanation = data.get("explanation", "")
    item_type = data.get("type", "concept")

    if not isinstance(concept, str) or not isinstance(explanation, str):
        return jsonify({"error": "Invalid input types"}), 400

    concept = concept.strip()[:MAX_CONCEPT_LEN]
    explanation = explanation.strip()[:MAX_EXPLANATION_LEN]

    if not concept or not explanation:
        return jsonify({"error": "Missing concept or explanation"}), 400

    if item_type not in ALLOWED_TYPES:
        item_type = "concept"

    save_memory_item(user_id, concept, explanation, item_type)
    return jsonify({"message": f"Learned new {item_type} '{concept}'"}), 200


@app.route('/ask', methods=['POST'])
def ask():
    user_id = get_current_user()
    data = request.json
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400

    question = data.get("question", "")
    if not isinstance(question, str) or not question.strip():
        return jsonify({"error": "Missing or invalid question"}), 400

    question = question.strip()[:1000]
    memory = load_memory(user_id)
    prompt = build_prompt_with_memory(question, memory)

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
        return jsonify({"error": "AI service error"}), 500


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

    concept = data.get("concept", "")
    if not isinstance(concept, str) or not concept.strip():
        return jsonify({"error": "Missing concept name"}), 400

    concept = concept.strip()
    delete_memory_item(user_id, concept)
    return jsonify({"success": True, "message": f"Deleted '{concept}'"}), 200


@app.route('/clear', methods=['POST'])
def clear_memory_route():
    user_id = get_current_user()
    clear_memory(user_id)
    return jsonify({"message": "Memory cleared successfully"}), 200


# === HTML TEMPLATES ===

LOGIN_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Login - Curious AI Student</title>
  <style>
    body {
      font-family: Arial, sans-serif;
      background: #f5f5f5;
      display: flex;
      justify-content: center;
      align-items: center;
      height: 100vh;
      margin: 0;
    }
    .login-container {
      background: white;
      padding: 30px;
      border-radius: 8px;
      box-shadow: 0 2px 6px rgba(0,0,0,0.15);
      width: 350px;
    }
    h2 { text-align: center; color: #333; margin-bottom: 30px; }
    input {
      width: 100%;
      padding: 12px;
      margin: 10px 0;
      border: 1px solid #ddd;
      border-radius: 4px;
      font-size: 16px;
      box-sizing: border-box;
    }
    button {
      width: 100%;
      padding: 12px;
      background: #007bff;
      color: white;
      border: none;
      border-radius: 4px;
      font-size: 16px;
      cursor: pointer;
      margin: 10px 0;
    }
    button:hover { background: #0056b3; }
    .error {
      color: #dc3545;
      margin-bottom: 15px;
      text-align: center;
      padding: 10px;
      background: #f8d7da;
      border-radius: 4px;
    }
    .link { text-align: center; margin-top: 15px; }
    a { color: #007bff; text-decoration: none; }
    a:hover { text-decoration: underline; }
  </style>
</head>
<body>
  <div class="login-container">
    <h2>&#x1F916; AI Student Login</h2>
    {% if error %}
      <div class="error">{{ error }}</div>
    {% endif %}
    <form method="POST" action="/login">
      <input type="text" name="username" placeholder="Username" required maxlength="64" autocomplete="username" />
      <input type="password" name="password" placeholder="Password" required maxlength="128" autocomplete="current-password" />
      <button type="submit">Login</button>
    </form>
    <div class="link"><a href="/register">Don't have an account? Register</a></div>
  </div>
</body>
</html>
"""

REGISTER_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Register - Curious AI Student</title>
  <style>
    body {
      font-family: Arial, sans-serif;
      background: #f5f5f5;
      display: flex;
      justify-content: center;
      align-items: center;
      height: 100vh;
      margin: 0;
    }
    .register-container {
      background: white;
      padding: 30px;
      border-radius: 8px;
      box-shadow: 0 2px 6px rgba(0,0,0,0.15);
      width: 350px;
    }
    h2 { text-align: center; color: #333; margin-bottom: 30px; }
    input {
      width: 100%;
      padding: 12px;
      margin: 10px 0;
      border: 1px solid #ddd;
      border-radius: 4px;
      font-size: 16px;
      box-sizing: border-box;
    }
    button {
      width: 100%;
      padding: 12px;
      background: #28a745;
      color: white;
      border: none;
      border-radius: 4px;
      font-size: 16px;
      cursor: pointer;
      margin: 10px 0;
    }
    button:hover { background: #218838; }
    .error {
      color: #dc3545;
      margin-bottom: 15px;
      text-align: center;
      padding: 10px;
      background: #f8d7da;
      border-radius: 4px;
    }
    .success {
      color: #155724;
      margin-bottom: 15px;
      text-align: center;
      padding: 10px;
      background: #d4edda;
      border-radius: 4px;
    }
    .link { text-align: center; margin-top: 15px; }
    a { color: #007bff; text-decoration: none; }
    a:hover { text-decoration: underline; }
    .hint { font-size: 12px; color: #6c757d; margin-top: -5px; margin-bottom: 5px; }
  </style>
</head>
<body>
  <div class="register-container">
    <h2>&#x1F916; Create Account</h2>
    {% if error %}
      <div class="error">{{ error }}</div>
    {% endif %}
    {% if success %}
      <div class="success">{{ success }}</div>
    {% endif %}
    <form method="POST" action="/register">
      <input type="text" name="username" placeholder="Username (3-64 chars, alphanumeric/_)" required maxlength="64" autocomplete="username" />
      <input type="password" name="password" placeholder="Password" required maxlength="128" autocomplete="new-password" />
      <p class="hint">Min 8 chars, at least one uppercase letter and one digit.</p>
      <input type="password" name="confirm_password" placeholder="Confirm Password" required maxlength="128" autocomplete="new-password" />
      <button type="submit">Register</button>
    </form>
    <div class="link"><a href="/login">Already have an account? Login</a></div>
  </div>
</body>
</html>
"""

MAIN_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <title>Curious AI Student</title>
  <style>
    body {
      font-family: Arial, sans-serif;
      max-width: 900px;
      margin: 20px auto;
      padding: 20px;
      background-color: #f5f5f5;
    }
    .container {
      background: white;
      padding: 20px;
      border-radius: 8px;
      box-shadow: 0 2px 4px rgba(0,0,0,0.1);
      margin-bottom: 20px;
    }
    .teach-container { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
    .teach-section {
      background: #f8f9fa;
      padding: 15px;
      border-radius: 6px;
      border-left: 4px solid #007bff;
    }
    .fact-section { border-left-color: #28a745; }
    textarea, input {
      width: 100%;
      padding: 10px;
      margin: 8px 0;
      border: 1px solid #ddd;
      border-radius: 4px;
      font-size: 14px;
      box-sizing: border-box;
    }
    button {
      padding: 12px 20px;
      margin: 10px 5px 10px 0;
      background-color: #007bff;
      color: white;
      border: none;
      border-radius: 4px;
      cursor: pointer;
    }
    button:hover { background-color: #0056b3; }
    .fact-btn { background-color: #28a745; }
    .fact-btn:hover { background-color: #218838; }
    .delete-btn {
      background-color: #dc3545;
      padding: 6px 12px;
      font-size: 12px;
      margin: 5px;
      float: right;
    }
    .delete-btn:hover { background-color: #c82333; }
    #answer {
      background: #e9ecef;
      padding: 15px;
      min-height: 50px;
      white-space: pre-wrap;
      border-radius: 4px;
      border-left: 4px solid #007bff;
    }
    #memory {
      background: #f8f9fa;
      padding: 15px;
      border-radius: 4px;
      border-left: 4px solid #28a745;
    }
    .memory-item {
      margin: 5px 0;
      padding: 8px;
      background: white;
      border-radius: 4px;
      border: 1px solid #dee2e6;
      position: relative;
    }
    .concept { font-weight: bold; color: #007bff; margin-bottom: 5px; }
    .fact { font-weight: bold; color: #28a745; margin-bottom: 5px; }
    .explanation { margin-left: 10px; color: #6c757d; }
    h1 { color: #343a40; text-align: center; }
    h2 { color: #495057; border-bottom: 2px solid #dee2e6; padding-bottom: 5px; }
    h3 { color: #495057; margin-top: 0; }
    .status {
      padding: 10px;
      margin: 10px 0;
      border-radius: 4px;
      background: #d4edda;
      color: #155724;
      border: 1px solid #c3e6cb;
    }
    .memory-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
    }
    .item-type {
      font-size: 12px;
      background: #6c757d;
      color: white;
      padding: 2px 6px;
      border-radius: 3px;
      margin-right: 10px;
    }
    .concept-type { background: #007bff; }
    .fact-type { background: #28a745; }
    .logout-btn { background-color: #6c757d; float: right; }
    .logout-btn:hover { background-color: #545b62; }
  </style>
</head>
<body>
  <h1>&#x1F916; Curious AI Student</h1>
  <p style="text-align: center; color: #6c757d;">An AI that asks questions when it doesn't know something!</p>
  <div style="text-align: right;">
    <a href="/logout"><button class="logout-btn">Logout</button></a>
  </div>

  <div class="container">
    <h2>&#x1F4DA; Teach the AI</h2>
    <div class="teach-container">
      <div class="teach-section">
        <h3>&#x1F4A1; Concepts</h3>
        <input id="concept" placeholder="Concept" maxlength="200" />
        <textarea id="conceptExplanation" placeholder="Detailed explanation..." rows="4" maxlength="2000"></textarea>
        <button onclick="teachConcept()">Teach Concept</button>
        <div id="conceptResult"></div>
      </div>
      <div class="teach-section fact-section">
        <h3>&#x1F4CB; Facts</h3>
        <input id="factName" placeholder="Fact name" maxlength="200" />
        <textarea id="factContent" placeholder="Simple fact..." rows="4" maxlength="2000"></textarea>
        <button class="fact-btn" onclick="teachFact()">Add Fact</button>
        <div id="factResult"></div>
      </div>
    </div>
  </div>

  <div class="container">
    <h2>&#x2753; Ask the AI</h2>
    <textarea id="question" placeholder="Ask your question here..." rows="3" maxlength="1000"></textarea>
    <button onclick="ask()">Ask</button>
    <div id="answer"></div>
  </div>

  <div class="container">
    <div class="memory-header">
      <h2>&#x1F9E0; AI's Memory</h2>
      <div>
        <button onclick="loadMemory()">Refresh Memory</button>
        <button onclick="clearMemory()" style="background-color: #dc3545;">Clear All Memory</button>
      </div>
    </div>
    <div id="memory"></div>
  </div>

  <script>
    function escapeHtml(text) {
      const div = document.createElement('div');
      div.appendChild(document.createTextNode(String(text)));
      return div.innerHTML;
    }

    async function teachConcept() {
      const concept = document.getElementById('concept').value.trim();
      const explanation = document.getElementById('conceptExplanation').value.trim();
      if (!concept || !explanation) { alert("Please enter both concept and explanation."); return; }
      const res = await fetch('/teach', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({concept, explanation, type: 'concept'})
      });
      const data = await res.json();
      document.getElementById('conceptResult').innerHTML = `<div class="status">${escapeHtml(data.message || data.error)}</div>`;
      document.getElementById('concept').value = '';
      document.getElementById('conceptExplanation').value = '';
      loadMemory();
    }

    async function teachFact() {
      const concept = document.getElementById('factName').value.trim();
      const explanation = document.getElementById('factContent').value.trim();
      if (!concept || !explanation) { alert("Please enter both fact name and content."); return; }
      const res = await fetch('/teach', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({concept, explanation, type: 'fact'})
      });
      const data = await res.json();
      document.getElementById('factResult').innerHTML = `<div class="status">${escapeHtml(data.message || data.error)}</div>`;
      document.getElementById('factName').value = '';
      document.getElementById('factContent').value = '';
      loadMemory();
    }

    async function ask() {
      const question = document.getElementById('question').value.trim();
      if (!question) { alert("Please enter a question."); return; }
      document.getElementById('answer').innerText = "Thinking...";
      const res = await fetch('/ask', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({question})
      });
      const data = await res.json();
      document.getElementById('answer').innerText = data.answer || data.error;
    }

    async function loadMemory() {
      const res = await fetch('/memory');
      const data = await res.json();
      const memoryDiv = document.getElementById('memory');
      if (!data.memory || data.memory.length === 0) {
        memoryDiv.innerHTML = '<p style="color: #6c757d; font-style: italic;">No concepts or facts learned yet.</p>';
      } else {
        memoryDiv.innerHTML = data.memory.map(item => {
          const itemType = item.type || 'concept';
          const typeClass = itemType === 'fact' ? 'fact' : 'concept';
          const typeLabel = itemType === 'fact' ? 'FACT' : 'CONCEPT';
          const typeLabelClass = itemType === 'fact' ? 'fact-type' : 'concept-type';
          const safeConcept = escapeHtml(item.concept);
          const safeExplanation = escapeHtml(item.explanation);
          return `<div class="memory-item">
            <div class="${typeClass}">
              <span class="item-type ${typeLabelClass}">${typeLabel}</span>
              ${safeConcept}
              <button class="delete-btn" onclick="deleteItem(${JSON.stringify(item.concept)})">&#x1F5D1; Delete</button>
            </div>
            <div class="explanation">${safeExplanation}</div>
          </div>`;
        }).join('');
      }
    }

    async function deleteItem(concept) {
      if (confirm(`Are you sure you want to delete "${escapeHtml(concept)}"?`)) {
        const res = await fetch('/delete', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({concept})
        });
        const data = await res.json();
        if (data.success) { loadMemory(); }
        else { alert(data.error || 'Failed to delete item'); }
      }
    }

    async function clearMemory() {
      if (confirm("Are you sure you want to clear all the AI's memory?")) {
        const res = await fetch('/clear', {method: 'POST'});
        const data = await res.json();
        alert(data.message);
        loadMemory();
      }
    }

    window.onload = loadMemory;
  </script>
</body>
</html>
"""

if __name__ == '__main__':
    app.run(debug=False)
