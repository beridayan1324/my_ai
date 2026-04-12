import os
import json
import secrets
from functools import wraps
from flask import Flask, request, jsonify, render_template_string, session
from openai import OpenAI

client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", secrets.token_hex(32))

MEMORY_FILE = "memory.json"

# Input validation constants
MAX_CONCEPT_LENGTH = 200
MAX_EXPLANATION_LENGTH = 2000
MAX_QUESTION_LENGTH = 1000
MAX_MEMORY_ITEMS = 500

# Simple token-based protection for mutating endpoints
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")

def load_memory():
    if not os.path.exists(MEMORY_FILE):
        return []
    with open(MEMORY_FILE, "r", encoding="utf-8") as f:
        try:
            return json.load(f)
        except json.JSONDecodeError:
            return []

def save_memory(mem):
    with open(MEMORY_FILE, "w", encoding="utf-8") as f:
        json.dump(mem, f, indent=2, ensure_ascii=False)

memory = load_memory()

def require_admin_token(f):
    """Decorator that requires a valid admin token for mutating operations."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if ADMIN_TOKEN:
            token = request.headers.get("X-Admin-Token", "")
            if not secrets.compare_digest(token, ADMIN_TOKEN):
                return jsonify({"error": "Unauthorized"}), 401
        return f(*args, **kwargs)
    return decorated

def build_prompt(question):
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

@app.route('/')
def index():
    # Enhanced HTML page with better styling and memory display
    # NOTE: All dynamic content is rendered via fetch/JSON and inserted with
    # textContent (not innerHTML) to prevent XSS.
    return render_template_string("""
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
      overflow: hidden;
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
  </style>
</head>
<body>
  <h1>&#x1F916; Curious AI Student</h1>
  <p style="text-align: center; color: #6c757d;">An AI that asks questions when it doesn't know something!</p>

  <div class="container">
    <h2>&#x1F4DA; Teach the AI</h2>
    <div class="teach-container">
      <div class="teach-section">
        <h3>&#x1F4A1; Concepts</h3>
        <input id="concept" placeholder="Concept (e.g., 'photosynthesis', 'gravity', 'democracy')" maxlength="200" />
        <textarea id="conceptExplanation" placeholder="Detailed explanation of the concept..." rows="4" maxlength="2000"></textarea>
        <button onclick="teachConcept()">Teach Concept</button>
        <div id="conceptResult"></div>
      </div>
      
      <div class="teach-section fact-section">
        <h3>&#x1F4CB; Facts</h3>
        <input id="factName" placeholder="Fact name (e.g., 'Paris capital', 'Earth age', 'water formula')" maxlength="200" />
        <textarea id="factContent" placeholder="Simple fact or statement..." rows="4" maxlength="2000"></textarea>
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
    // Safely escape text for use as a text node
    function escapeText(str) {
      const div = document.createElement('div');
      div.appendChild(document.createTextNode(String(str)));
      return div.innerHTML;
    }

    // Store concept keys by index to avoid embedding user data in onclick attributes
    let memoryIndex = [];

    async function teachConcept() {
      const concept = document.getElementById('concept').value.trim();
      const explanation = document.getElementById('conceptExplanation').value.trim();
      if (!concept || !explanation) {
        alert("Please enter both concept and explanation.");
        return;
      }
      if (concept.length > 200 || explanation.length > 2000) {
        alert("Input exceeds maximum allowed length.");
        return;
      }
      const res = await fetch('/teach', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({concept, explanation, type: 'concept'})
      });
      const data = await res.json();
      const resultDiv = document.getElementById('conceptResult');
      resultDiv.innerHTML = '';
      const statusDiv = document.createElement('div');
      statusDiv.className = 'status';
      statusDiv.textContent = data.message || data.error;
      resultDiv.appendChild(statusDiv);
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
      if (concept.length > 200 || explanation.length > 2000) {
        alert("Input exceeds maximum allowed length.");
        return;
      }
      const res = await fetch('/teach', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({concept, explanation, type: 'fact'})
      });
      const data = await res.json();
      const resultDiv = document.getElementById('factResult');
      resultDiv.innerHTML = '';
      const statusDiv = document.createElement('div');
      statusDiv.className = 'status';
      statusDiv.textContent = data.message || data.error;
      resultDiv.appendChild(statusDiv);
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
      if (question.length > 1000) {
        alert("Question exceeds maximum allowed length of 1000 characters.");
        return;
      }
      document.getElementById('answer').textContent = "\u{1F914} Thinking...";
      const res = await fetch('/ask', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({question})
      });
      const data = await res.json();
      document.getElementById('answer').textContent = data.answer || data.error;
    }

    async function loadMemory() {
      const res = await fetch('/memory');
      const data = await res.json();
      const memoryDiv = document.getElementById('memory');
      memoryDiv.innerHTML = '';
      memoryIndex = [];

      if (!data.memory || data.memory.length === 0) {
        const p = document.createElement('p');
        p.style.color = '#6c757d';
        p.style.fontStyle = 'italic';
        p.textContent = 'No concepts or facts learned yet.';
        memoryDiv.appendChild(p);
      } else {
        data.memory.forEach((item, idx) => {
          memoryIndex.push(item.concept);

          const itemType = item.type || 'concept';
          const typeClass = itemType === 'fact' ? 'fact' : 'concept';
          const typeLabel = itemType === 'fact' ? 'FACT' : 'CONCEPT';
          const typeLabelClass = itemType === 'fact' ? 'fact-type' : 'concept-type';

          // Build DOM nodes safely — no innerHTML with user data
          const itemDiv = document.createElement('div');
          itemDiv.className = 'memory-item';

          const headerDiv = document.createElement('div');
          headerDiv.className = typeClass;

          const typeSpan = document.createElement('span');
          typeSpan.className = 'item-type ' + typeLabelClass;
          typeSpan.textContent = typeLabel;

          const conceptText = document.createTextNode(' ' + item.concept + ' ');

          const deleteBtn = document.createElement('button');
          deleteBtn.className = 'delete-btn';
          deleteBtn.textContent = '\u{1F5D1}\uFE0F Delete';
          deleteBtn.dataset.idx = idx;
          deleteBtn.addEventListener('click', function() {
            deleteItem(memoryIndex[parseInt(this.dataset.idx, 10)]);
          });

          headerDiv.appendChild(typeSpan);
          headerDiv.appendChild(conceptText);
          headerDiv.appendChild(deleteBtn);

          const explanationDiv = document.createElement('div');
          explanationDiv.className = 'explanation';
          explanationDiv.textContent = item.explanation;

          itemDiv.appendChild(headerDiv);
          itemDiv.appendChild(explanationDiv);
          memoryDiv.appendChild(itemDiv);
        });
      }
    }

    async function deleteItem(concept) {
      if (confirm('Are you sure you want to delete this item?')) {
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

    // Load memory on page load
    window.onload = loadMemory;
  </script>
</body>
</html>
    """)

@app.route('/teach', methods=['POST'])
def teach():
    global memory
    data = request.json
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400

    concept = data.get("concept")
    explanation = data.get("explanation")
    item_type = data.get("type", "concept")

    if not concept or not explanation:
        return jsonify({"error": "Both concept and explanation are required"}), 400

    # Input length validation
    if not isinstance(concept, str) or not isinstance(explanation, str):
        return jsonify({"error": "concept and explanation must be strings"}), 400

    if len(concept) > MAX_CONCEPT_LENGTH:
        return jsonify({"error": f"Concept exceeds maximum length of {MAX_CONCEPT_LENGTH} characters"}), 400

    if len(explanation) > MAX_EXPLANATION_LENGTH:
        return jsonify({"error": f"Explanation exceeds maximum length of {MAX_EXPLANATION_LENGTH} characters"}), 400

    # Allowlist item_type
    if item_type not in ("concept", "fact"):
        item_type = "concept"

    # Enforce maximum memory size
    if len(memory) >= MAX_MEMORY_ITEMS:
        return jsonify({"error": f"Memory is full (max {MAX_MEMORY_ITEMS} items). Please delete some items first."}), 400

    # Check for duplicate concept
    if any(m["concept"].lower() == concept.lower() for m in memory):
        return jsonify({"error": f"Concept '{concept}' already exists in memory"}), 400

    memory.append({"concept": concept, "explanation": explanation, "type": item_type})
    save_memory(memory)
    return jsonify({"message": f"Learned: {concept}"}), 200

@app.route('/ask', methods=['POST'])
def ask():
    data = request.json
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400

    question = data.get("question", "").strip()
    if not question:
        return jsonify({"error": "Question is required"}), 400

    if not isinstance(question, str) or len(question) > MAX_QUESTION_LENGTH:
        return jsonify({"error": f"Question exceeds maximum length of {MAX_QUESTION_LENGTH} characters"}), 400

    prompt = build_prompt(question)
    try:
        response = client.chat.completions.create(
            model="gpt-4o-mini",
            messages=[{"role": "user", "content": prompt}],
            max_tokens=500,
            temperature=0.3
        )
        answer = response.choices[0].message.content.strip()
        return jsonify({"answer": answer})
    except Exception as e:
        return jsonify({"error": str(e)}), 500

@app.route('/memory', methods=['GET'])
def get_memory():
    return jsonify({"memory": memory})

@app.route('/clear', methods=['POST'])
@require_admin_token
def clear_memory():
    global memory
    memory = []
    save_memory(memory)
    return jsonify({"message": "Memory cleared successfully"}), 200

@app.route('/delete', methods=['POST'])
@require_admin_token
def delete_item():
    global memory
    data = request.json
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400

    concept = data.get("concept")
    if not concept or not isinstance(concept, str):
        return jsonify({"error": "concept is required"}), 400

    original_len = len(memory)
    memory = [m for m in memory if m["concept"] != concept]

    if len(memory) == original_len:
        return jsonify({"success": False, "error": "Concept not found"}), 404

    save_memory(memory)
    return jsonify({"success": True, "message": f"Deleted: {concept}"}), 200

if __name__ == '__main__':
    debug_mode = os.getenv("FLASK_DEBUG", "false").lower() == "true"
    app.run(debug=debug_mode, host='0.0.0.0', port=int(os.getenv("PORT", 5000)))
