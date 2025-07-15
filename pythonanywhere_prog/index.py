import os
import json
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
SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "supersecretkey123")  # Change this for production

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
        
        # Create users table
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        
        # Create memory table
        db.execute("""
            CREATE TABLE IF NOT EXISTS memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                concept TEXT NOT NULL,
                explanation TEXT NOT NULL,
                type TEXT NOT NULL
            )
        """)
        
        # Create default admin user if it doesn't exist
        cur = db.execute("SELECT username FROM users WHERE username = ?", ("admin",))
        if not cur.fetchone():
            password_hash = generate_password_hash("admin123")
            db.execute("INSERT INTO users (username, password_hash) VALUES (?, ?)", 
                      ("admin", password_hash))
            print("Default admin user created: username='admin', password='admin123'")
        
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
        return False  # Username already exists

# === HELPERS ===

def get_current_user():
    user_id = session.get('user_id')
    if not user_id:
        abort(401, "Not logged in")
    return user_id

def load_memory(user_id):
    db = get_db()
    cur = db.execute("SELECT concept, explanation, type FROM memory WHERE user_id = ?", (user_id,))
    return [dict(row) for row in cur.fetchall()]

def save_memory_item(user_id, concept, explanation, item_type):
    db = get_db()
    cur = db.execute("SELECT id FROM memory WHERE user_id = ? AND LOWER(concept) = LOWER(?)", (user_id, concept))
    row = cur.fetchone()
    if row:
        db.execute("UPDATE memory SET explanation = ?, type = ? WHERE id = ?", (explanation, item_type, row["id"]))
    else:
        db.execute("INSERT INTO memory (user_id, concept, explanation, type) VALUES (?, ?, ?, ?)",
                   (user_id, concept, explanation, item_type))
    db.commit()

def delete_memory_item(user_id, concept):
    db = get_db()
    db.execute("DELETE FROM memory WHERE user_id = ? AND LOWER(concept) = LOWER(?)", (user_id, concept))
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
7. IMPORTANT: Look carefully at your memory for related concepts. For example, if you see "adding numbers (+)" in your memory and someone asks "what is 2+2", you DO know about addition because it's in your memory.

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

# === ROUTE PROTECTION ===

@app.before_request
def require_login():
    # Allow login, register and logout routes without login
    if request.endpoint in ['login', 'register', 'logout', 'static']:
        return
    # Otherwise require login
    if 'user_id' not in session:
        return redirect(url_for('login'))

# === ROUTES ===

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        
        if not username or not password:
            return render_template_string(LOGIN_HTML, error="Please enter both username and password.")
        
        authenticated_user = authenticate_user(username, password)
        if authenticated_user:
            session['user_id'] = authenticated_user
            return redirect(url_for('index'))
        else:
            return render_template_string(LOGIN_HTML, error="Invalid username or password.")
    
    return render_template_string(LOGIN_HTML, error=None)

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "").strip()
        confirm_password = request.form.get("confirm_password", "").strip()
        
        if not username or not password or not confirm_password:
            return render_template_string(REGISTER_HTML, error="Please fill in all fields.")
        
        if len(username) < 3:
            return render_template_string(REGISTER_HTML, error="Username must be at least 3 characters long.")
        
        if len(password) < 6:
            return render_template_string(REGISTER_HTML, error="Password must be at least 6 characters long.")
        
        if password != confirm_password:
            return render_template_string(REGISTER_HTML, error="Passwords do not match.")
        
        if create_user(username, password):
            return render_template_string(REGISTER_HTML, success="Account created successfully! You can now log in.")
        else:
            return render_template_string(REGISTER_HTML, error="Username already exists.")
    
    return render_template_string(REGISTER_HTML, error=None)

@app.route('/logout')
def logout():
    session.pop('user_id', None)
    return redirect(url_for('login'))

@app.route('/')
def index():
    user_id = get_current_user()  # Will abort if not logged in
    return render_template_string(MAIN_HTML)

@app.route('/teach', methods=['POST'])
def teach():
    user_id = get_current_user()
    data = request.json
    concept = data.get("concept")
    explanation = data.get("explanation")
    item_type = data.get("type", "concept")

    if not concept or not explanation:
        return jsonify({"error": "Missing concept or explanation"}), 400

    save_memory_item(user_id, concept, explanation, item_type)
    return jsonify({"message": f"Learned new {item_type} '{concept}'"}), 200

@app.route('/ask', methods=['POST'])
def ask():
    user_id = get_current_user()
    data = request.json
    question = data.get("question")
    if not question:
        return jsonify({"error": "Missing question"}), 400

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
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/memory', methods=['GET'])
def get_memory():
    user_id = get_current_user()
    mem = load_memory(user_id)
    return jsonify({"memory": mem}), 200

@app.route('/delete', methods=['POST'])
def delete_item():
    user_id = get_current_user()
    data = request.json
    concept = data.get("concept")
    if not concept:
        return jsonify({"error": "Missing concept name"}), 400
    delete_memory_item(user_id, concept)
    return jsonify({"success": True, "message": f"Deleted {concept}"}), 200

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
    h2 {
      text-align: center;
      color: #333;
      margin-bottom: 30px;
    }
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
    button:hover {
      background: #0056b3;
    }
    .error {
      color: #dc3545;
      margin-bottom: 15px;
      text-align: center;
      padding: 10px;
      background: #f8d7da;
      border: 1px solid #f5c6cb;
      border-radius: 4px;
    }
    .register-link {
      text-align: center;
      margin-top: 20px;
    }
    .register-link a {
      color: #007bff;
      text-decoration: none;
    }
    .register-link a:hover {
      text-decoration: underline;
    }
    .default-creds {
      background: #d1ecf1;
      border: 1px solid #bee5eb;
      color: #0c5460;
      padding: 10px;
      border-radius: 4px;
      font-size: 14px;
      margin-bottom: 20px;
    }
  </style>
</head>
<body>
  <div class="login-container">
    <h2>🤖 Login</h2>
    
    <div class="default-creds">
      <strong>Default credentials:</strong><br>
      Username: admin<br>
      Password: admin123
    </div>
    
    {% if error %}
      <div class="error">{{ error }}</div>
    {% endif %}
    
    <form method="post">
      <input name="username" type="text" placeholder="Username" required autofocus />
      <input name="password" type="password" placeholder="Password" required />
      <button type="submit">Login</button>
    </form>
    
    <div class="register-link">
      Don't have an account? <a href="{{ url_for('register') }}">Register here</a>
    </div>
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
    h2 {
      text-align: center;
      color: #333;
      margin-bottom: 30px;
    }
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
    button:hover {
      background: #218838;
    }
    .error {
      color: #dc3545;
      margin-bottom: 15px;
      text-align: center;
      padding: 10px;
      background: #f8d7da;
      border: 1px solid #f5c6cb;
      border-radius: 4px;
    }
    .success {
      color: #155724;
      margin-bottom: 15px;
      text-align: center;
      padding: 10px;
      background: #d4edda;
      border: 1px solid #c3e6cb;
      border-radius: 4px;
    }
    .login-link {
      text-align: center;
      margin-top: 20px;
    }
    .login-link a {
      color: #007bff;
      text-decoration: none;
    }
    .login-link a:hover {
      text-decoration: underline;
    }
    .requirements {
      font-size: 14px;
      color: #6c757d;
      margin-bottom: 20px;
      padding: 10px;
      background: #f8f9fa;
      border-radius: 4px;
    }
  </style>
</head>
<body>
  <div class="register-container">
    <h2>📝 Register</h2>
    
    <div class="requirements">
      <strong>Requirements:</strong><br>
      • Username: at least 3 characters<br>
      • Password: at least 6 characters
    </div>
    
    {% if error %}
      <div class="error">{{ error }}</div>
    {% endif %}
    
    {% if success %}
      <div class="success">{{ success }}</div>
    {% endif %}
    
    <form method="post">
      <input name="username" type="text" placeholder="Username" required autofocus />
      <input name="password" type="password" placeholder="Password" required />
      <input name="confirm_password" type="password" placeholder="Confirm Password" required />
      <button type="submit">Register</button>
    </form>
    
    <div class="login-link">
      Already have an account? <a href="{{ url_for('login') }}">Login here</a>
    </div>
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
    .teach-container {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 20px;
    }
    .teach-section {
      background: #f8f9fa;
      padding: 15px;
      border-radius: 6px;
      border-left: 4px solid #007bff;
    }
    .fact-section {
      border-left-color: #28a745;
    }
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
    .fact-btn {
      background-color: #28a745;
    }
    .fact-btn:hover {
      background-color: #218838;
    }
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
    .concept {
      font-weight: bold;
      color: #007bff;
      margin-bottom: 5px;
    }
    .fact {
      font-weight: bold;
      color: #28a745;
      margin-bottom: 5px;
    }
    .explanation {
      margin-left: 10px;
      color: #6c757d;
    }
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
    .concept-type {
      background: #007bff;
    }
    .fact-type {
      background: #28a745;
    }
    nav {
      text-align: right;
      margin-bottom: 10px;
    }
    nav a {
      text-decoration: none;
      color: #007bff;
      font-weight: bold;
      margin-left: 15px;
    }
    nav a:hover {
      color: #0056b3;
    }
  </style>
</head>
<body>
  <nav>
    Logged in as: <strong>{{ session['user_id'] }}</strong>
    <a href="{{ url_for('logout') }}">Logout</a>
  </nav>
  <h1>🤖 Curious AI Student</h1>
  <p style="text-align: center; color: #6c757d;">An AI that asks questions when it doesn't know something!</p>

  <div class="container">
    <h2>📚 Teach the AI</h2>
    <div class="teach-container">
      <div class="teach-section">
        <h3>💡 Concepts</h3>
        <input id="concept" placeholder="Concept (e.g., 'photosynthesis', 'gravity', 'democracy')" />
        <textarea id="conceptExplanation" placeholder="Detailed explanation of the concept..." rows="4"></textarea>
        <button onclick="teachConcept()">Teach Concept</button>
        <div id="conceptResult"></div>
      </div>

      <div class="teach-section fact-section">
        <h3>📋 Facts</h3>
        <input id="factName" placeholder="Fact name (e.g., 'Paris capital', 'Earth age', 'water formula')" />
        <textarea id="factContent" placeholder="Simple fact or statement..." rows="4"></textarea>
        <button class="fact-btn" onclick="teachFact()">Add Fact</button>
        <div id="factResult"></div>
      </div>
    </div>
  </div>

  <div class="container">
    <h2>❓ Ask the AI</h2>
    <textarea id="question" placeholder="Ask your question here..." rows="3"></textarea>
    <button onclick="ask()">Ask</button>
    <div id="answer"></div>
  </div>

  <div class="container">
    <div class="memory-header">
      <h2>🧠 AI's Memory</h2>
      <div>
        <button onclick="loadMemory()">Refresh Memory</button>
        <button onclick="clearMemory()" style="background-color: #dc3545;">Clear All Memory</button>
      </div>
    </div>
    <div id="memory"></div>
  </div>

  <script>
    async function teachConcept() {
      const concept = document.getElementById('concept').value.trim();
      const explanation = document.getElementById('conceptExplanation').value.trim();
      if (!concept || !explanation) {
        alert("Please enter both concept and explanation.");
        return;
      }
      const res = await fetch('/teach', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({concept, explanation, type: 'concept'})
      });
      const data = await res.json();
      document.getElementById('conceptResult').innerHTML = `<div class="status">${data.message || data.error}</div>`;
      document.getElementById('concept').value = '';
      document.getElementById('conceptExplanation').value = '';
      loadMemory();
    }

    async function teachFact() {
      const concept = document.getElementById('factName').value.trim();
      const explanation = document.getElementById('factContent').value.trim();
      if (!concept || !explanation) {
        alert("Please enter both fact name and content.");
        return;
      }
      const res = await fetch('/teach', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({concept, explanation, type: 'fact'})
      });
      const data = await res.json();
      document.getElementById('factResult').innerHTML = `<div class="status">${data.message || data.error}</div>`;
      document.getElementById('factName').value = '';
      document.getElementById('factContent').value = '';
      loadMemory();
    }

    async function ask() {
      const question = document.getElementById('question').value.trim();
      if (!question) {
        alert("Please enter a question.");
        return;
      }
      document.getElementById('answer').innerText = "🤔 Thinking...";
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
      if (data.memory.length === 0) {
        memoryDiv.innerHTML = '<p style="color: #6c757d; font-style: italic;">No concepts or facts learned yet.</p>';
      } else {
        memoryDiv.innerHTML = data.memory.map(item => {
          const itemType = item.type || 'concept';
          const typeClass = itemType === 'fact' ? 'fact' : 'concept';
          const typeLabel = itemType === 'fact' ? 'FACT' : 'CONCEPT';
          const typeLabelClass = itemType === 'fact' ? 'fact-type' : 'concept-type';

          return `<div class="memory-item">
            <div class="${typeClass}">
              <span class="item-type ${typeLabelClass}">${typeLabel}</span>
              ${item.concept}
              <button class="delete-btn" onclick="deleteItem('${item.concept}')">🗑️ Delete</button>
            </div>
            <div class="explanation">${item.explanation}</div>
          </div>`;
        }).join('');
      }
    }

    async function deleteItem(concept) {
      if (confirm(`Are you sure you want to delete "${concept}"?`)) {
        const res = await fetch('/delete', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({concept})
        });
        const data = await res.json();
        if (data.success) {
          loadMemory();
        } else {
          alert(data.error || 'Failed to delete item');
        }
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
    app.run(debug=True)