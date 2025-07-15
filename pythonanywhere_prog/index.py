import os
import json
import sqlite3
from flask import (
    Flask, request, jsonify, render_template_string, session,
    redirect, url_for, g, abort
)
import openai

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
        db.execute("""
            CREATE TABLE IF NOT EXISTS memory (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                concept TEXT NOT NULL,
                explanation TEXT NOT NULL,
                type TEXT NOT NULL
            )
        """)
        db.commit()

init_db()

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
    # Allow login and logout routes without login
    if request.endpoint in ['login', 'logout', 'static']:
        return
    # Otherwise require login
    if 'user_id' not in session:
        return redirect(url_for('login'))

# === ROUTES ===

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        if not username:
            return render_template_string(LOGIN_HTML, error="Please enter a username.")
        session['user_id'] = username
        return redirect(url_for('index'))
    return render_template_string(LOGIN_HTML, error=None)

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
    }
    form {
      background: white;
      padding: 20px 30px;
      border-radius: 8px;
      box-shadow: 0 2px 6px rgba(0,0,0,0.15);
      width: 300px;
    }
    input {
      width: 100%;
      padding: 10px;
      margin: 10px 0 20px 0;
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
    }
    button:hover {
      background: #0056b3;
    }
    .error {
      color: red;
      margin-bottom: 10px;
      text-align: center;
    }
  </style>
</head>
<body>
  <form method="post">
    <h2 style="text-align:center;">Login</h2>
    {% if error %}
      <div class="error">{{ error }}</div>
    {% endif %}
    <input name="username" placeholder="Enter username" required autofocus />
    <button type="submit">Login</button>
  </form>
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
