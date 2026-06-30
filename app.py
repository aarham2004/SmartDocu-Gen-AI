
import os
from dotenv import load_dotenv

# Locker (.env) ko open karne ka command
load_dotenv()
import base64
import json
import re
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, send_file
from werkzeug.utils import secure_filename
from groq import Groq
import fitz  
import docx
import sqlite3
from werkzeug.security import generate_password_hash, check_password_hash

# 1. Setup Flask App & Configuration
# 1. Setup Flask App & Configuration
app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY") # 👈 Naya secret key yahan aa gaya

# DATABASE SETUP
def init_db():
    conn = sqlite3.connect('database.db')
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS users
                 (id INTEGER PRIMARY KEY AUTOINCREMENT,
                  fullname TEXT NOT NULL,
                  email TEXT UNIQUE NOT NULL,
                  password TEXT NOT NULL)''')
    conn.commit()
    conn.close()

init_db()

app.config['UPLOAD_FOLDER'] = 'uploads/'
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

# 2. Setup Groq Client
os.environ["GROQ_API_KEY"] = os.getenv("GROQ_API_KEY")
groq_client = Groq()  

def encode_image(filepath):
    """File ko Base64 mein convert karna"""
    if filepath.lower().endswith('.pdf'):
        doc = fitz.open(filepath)
        page = doc[0] 
        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
        img_data = pix.tobytes("jpg")
        doc.close()
        return base64.b64encode(img_data).decode('utf-8')
    else:
        with open(filepath, "rb") as image_file:
            return base64.b64encode(image_file.read()).decode('utf-8')

# --- AGENT 1: THE READER (Groq Vision) ---

def agent_reader(base64_image):
    prompt = """
    Extract all information from this document with 100% accuracy.
    Output ONLY valid JSON:
    {
        "document_type": "Best guess of document type (e.g. Hospital Receipt, Invoice, Resume)",
        "content": [
            {"label": "Field Name", "value": "Exact Value"},
            {"label": "Section", "content": "Paragraph text"}
        ]
    }
    """
    try:
        completion = groq_client.chat.completions.create(
            model="llama-3.2-11b-vision-preview", 
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}}
                ]
            }],
            response_format={"type": "json_object"}
        )
        return json.loads(completion.choices[0].message.content)
    except Exception as e:
        return {"error": str(e)}

# --- AGENT 2: THE ROUTER ---
def agent_router(raw_json, filename):
    prompt = f"""
    Analyze the JSON data and the uploaded filename: '{filename}'.
    Determine the exact document type in 1-3 words.
    CRITICAL RULES:
    1. Prioritize the filename if it contains clear clues.
    2. Output ONLY valid JSON: {{"type": "DOCUMENT TYPE HERE"}}
    3. DO NOT write any conversational text.
    """
    completion = groq_client.chat.completions.create(
        model="llama-3.1-8b-instant",
        messages=[{"role": "user", "content": prompt + "\nDATA: " + json.dumps(raw_json)}],
        response_format={"type": "json_object"}
    )
    try:
        result = json.loads(completion.choices[0].message.content)
        return result.get("type", "DOCUMENT").strip().upper()
    except Exception:
        return "DOCUMENT"
    
# --- AGENT 3: THE EDITOR (Aggressive Rewrite Mode) ---
def agent_editor(raw_json, user_task, doc_type):
    prompt = f"""
    You are an aggressive and highly meticulous Document Editor processing a: 【 {doc_type} 】
    Your task: {user_task}
    
    CRITICAL RULES:
    1. COMPLETE TRANSFORMATION (NO LAZINESS): If the user asks to change a profession (e.g., from DevOps to Data Analytics), you MUST read and rewrite EVERY SINGLE SENTENCE in the JSON.
    2. Change the Summary, Job Responsibilities, Skills, and Tools to 100% match the new profession. Do NOT leave any trace of the old profession (like 'DevOps', 'Kubernetes', 'Terraform') if the context has changed.
    3. THE TITLE MUST BE ACCURATE: The title MUST be "{doc_type}".
    
    Return EXACT JSON:
    {{
        "title": "Exact Title",
        "sections": [
            {{"heading": "Section Heading", "type": "paragraph or list", "content": "string for paragraph", "items": ["array for list"]}}
        ]
    }}
    """
    completion = groq_client.chat.completions.create(
        model="llama-3.3-70b-versatile",
        messages=[{"role": "user", "content": prompt + "\nJSON DATA: " + json.dumps(raw_json)}],
        response_format={"type": "json_object"}
    )
    return json.loads(completion.choices[0].message.content)

# --- AGENT 4: THE AI VISUAL DESIGNER ---
def agent_visual_designer(base64_image, edited_json, doc_type):
    prompt = f"""
    You are a Master UI/UX Developer. 
    TASK: Look at the original {doc_type} image ONLY for its visual design, layout, and colors.
    Generate a SINGLE-FILE HTML (with internal CSS).
    CRITICAL RULES:
    1. STRICT CONTENT OVERRIDE: You MUST use the text and data exactly as provided in this JSON: {json.dumps(edited_json)}
    2. DO NOT COPY TEXT FROM THE IMAGE. Replicate ONLY the design.
    3. OUTPUT ONLY CODE: Return only the raw HTML/CSS code. No markdown formatting like ```html.
    """
    try:
        completion = groq_client.chat.completions.create(
            model="llama-3.2-11b-vision-preview",
            messages=[{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}}
                ]
            }]
        )
        code = completion.choices[0].message.content
        return code.replace("```html", "").replace("```", "").strip()
    except Exception as e:
        return f"<div style='color:red;'>Designer Error: {str(e)}</div>"

# AGENT 5: ENTERPRISE DOCX ENGINE 
def generate_ai_mapping(sample_text, user_task):
    prompt = f"""
    Analyze the text and user task: "{user_task}".
    Extract EXACT terms from the text that need changing to match the new task.
    
    CRITICAL RULES:
    1. Extract SINGLE WORDS (e.g., "DevOps", "Java", "House", "Price", "Kubernetes").
    2. Extract PHRASES (e.g., "Machine Learning", "DevOps Engineer").
    3. The OLD words MUST exist exactly in the sample text.
    
    Example Output Format: 
    {{
        "devops": "data analytics",
        "kubernetes": "tableau",
        "aws": "sql",
        "house price prediction": "smart documentation system"
    }}
    
    Output ONLY valid JSON. Keys are exact OLD words, Values are NEW words. Use lowercase.
    Sample Text: {sample_text[:1500]}
    """
    try:
        completion = groq_client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"}
        )
        return json.loads(completion.choices[0].message.content)
    except Exception as e:
        print(f"⚠️ Mapping Error: {e}")
        return {}

def smart_replace(text, old_phrase, new_phrase):
    def match_case(match):
        m = match.group()
        if m.isupper(): return new_phrase.upper()
        if m.istitle(): return new_phrase.title()
        return new_phrase.lower()
    return re.sub(r'\b' + re.escape(old_phrase) + r'\b', match_case, text, flags=re.IGNORECASE)

def agent_docx_editor(filepath, user_task):
    doc = docx.Document(filepath)
    print("🧠 AI is analyzing the document for Keywords & Phrases...")
    sample_para = "\n".join([p.text for p in doc.paragraphs[:30] if len(p.text.strip()) > 0])
    ai_mapping = generate_ai_mapping(sample_para, user_task)
    print(f"🎯 AI Target Dictionary: {ai_mapping}")

    sorted_keys = sorted(ai_mapping.keys(), key=len, reverse=True)

    def process_runs(elements):
        for item in elements:
            for run in item.runs:
                if len(run.text.strip()) < 2: continue
                new_text = run.text
                for old_phrase in sorted_keys:
                    if re.search(r'\b' + re.escape(old_phrase) + r'\b', new_text, re.IGNORECASE):
                        new_text = smart_replace(new_text, old_phrase, ai_mapping[old_phrase])
                if new_text != run.text:
                    run.text = new_text

    print("🚀 Processing Document...")
    process_runs(doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                process_runs(cell.paragraphs)

    output_path = filepath.replace(".docx", "_UNIVERSAL_FIXED.docx")
    doc.save(output_path)
    print("✅ Document Completely Generated!")
    return output_path

# USER AUTHENTICATION & VIEWS
@app.route('/')
def home():
    return render_template('index.html')

@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        fullname = request.form.get('fullname')
        email = request.form.get('email')
        password = request.form.get('password')
        
        if not password:
            return render_template('signup.html', error="Please fill all the fields!")
            
        hashed_password = generate_password_hash(password)
        
        try:
            conn = sqlite3.connect('database.db')
            c = conn.cursor()
            c.execute("INSERT INTO users (fullname, email, password) VALUES (?, ?, ?)",
                      (fullname, email, hashed_password))
            conn.commit()
            conn.close()
            
            print(f"✅ Naya User DataBase me save ho gaya: {fullname}")
            return redirect(url_for('login'))
        
        except sqlite3.IntegrityError:
            return render_template('signup.html', error="This email is already registered! Go to Sign In.")

    return render_template('signup.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')
        
        conn = sqlite3.connect('database.db')
        c = conn.cursor()
        c.execute("SELECT fullname, password FROM users WHERE email = ?", (email,))
        user = c.fetchone()
        conn.close()
        
        if user and check_password_hash(user[1], password):
            session['username'] = user[0] 
            return redirect(url_for('dashboard'))
        else:
            return render_template('login.html', error="Invalid Email or Password! Try again.")
            
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.pop('username', None)
    return redirect(url_for('login'))

@app.route('/dashboard')
def dashboard():
    user_name = session.get('username', 'Guest')
    return render_template('dashboard.html', username=user_name)

# DOCUMENT GENERATION ROUTES
@app.route('/generate', methods=['POST'])
def generate_document():
    if 'file' not in request.files: return jsonify({"error": "No file uploaded"}), 400
    file = request.files['file']
    user_prompt = request.form.get('task') # Form mein text input ka name "task" hai
    if file.filename == '': return jsonify({"error": "No selected file"}), 400

    filename = secure_filename(file.filename)
    filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    file.save(filepath)

    if filename.lower().endswith('.docx'):
        try:
            output_docx_path = agent_docx_editor(filepath, user_prompt)
            new_filename = os.path.basename(output_docx_path)
            
            # --- ULTRA ADVANCED SUCCESS UI ---
            return jsonify({"generated_html": f"""
                <style>
                    .success-container {{
                        text-align: center; padding: 40px; background: #ffffff;
                        border-radius: 24px; position: relative;
                        animation: scaleUp 0.5s cubic-bezier(0.16, 1, 0.3, 1);
                    }}
                    @keyframes scaleUp {{ 
                        0% {{ opacity: 0; transform: scale(0.95) translateY(10px); }} 
                        100% {{ opacity: 1; transform: scale(1) translateY(0); }} 
                    }}
                    
                    /* Pulsing Green Checkmark */
                    .icon-wrapper {{
                        width: 70px; height: 70px; background: linear-gradient(135deg, #10b981, #059669);
                        border-radius: 50%; display: flex; align-items: center; justify-content: center;
                        margin: 0 auto 20px; box-shadow: 0 10px 25px rgba(16, 185, 129, 0.4);
                        color: white; font-size: 30px; position: relative;
                        animation: pulseGlow 2s infinite;
                    }}
                    @keyframes pulseGlow {{ 
                        0% {{ box-shadow: 0 0 0 0 rgba(16,185,129,0.5); }} 
                        70% {{ box-shadow: 0 0 0 20px rgba(16,185,129,0); }} 
                        100% {{ box-shadow: 0 0 0 0 rgba(16,185,129,0); }} 
                    }}
                    
                    /* Premium File Preview Box */
                    .file-box {{
                        background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 16px;
                        padding: 16px 20px; display: flex; align-items: center; gap: 15px;
                        margin: 30px auto; max-width: 420px; text-align: left;
                        box-shadow: inset 0 2px 4px rgba(0,0,0,0.02);
                    }}
                    .file-box i.fa-file-word {{ font-size: 36px; color: #2563eb; }}
                    .file-info {{ display: flex; flex-direction: column; width: 100%; overflow: hidden; }}
                    .file-name {{ font-weight: 600; color: #0f172a; font-size: 14px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
                    .file-badge {{ 
                        font-size: 10px; background: #dcfce7; color: #166534; padding: 3px 8px; 
                        border-radius: 12px; font-weight: 700; margin-top: 6px; display: inline-flex; 
                        align-items: center; gap: 4px; width: fit-content; letter-spacing: 0.5px; text-transform: uppercase;
                    }}

                    /* Advanced Dark Download Button with Shimmer */
                    .btn-download-pro {{
                        display: flex; align-items: center; justify-content: center; gap: 10px;
                        background: #0f172a; color: #ffffff !important; padding: 18px 30px;
                        border-radius: 14px; font-weight: 600; font-size: 16px; text-decoration: none;
                        transition: all 0.3s; position: relative; overflow: hidden;
                        box-shadow: 0 10px 20px rgba(15,23,42,0.15);
                    }}
                    .btn-download-pro:hover {{ 
                        background: #1e293b; transform: translateY(-3px); 
                        box-shadow: 0 15px 30px rgba(15,23,42,0.25); 
                    }}
                    .btn-download-pro::after {{
                        content: ''; position: absolute; top: -50%; left: -50%; width: 200%; height: 200%;
                        background: linear-gradient(to right, rgba(255,255,255,0) 0%, rgba(255,255,255,0.15) 50%, rgba(255,255,255,0) 100%);
                        transform: rotate(30deg); animation: shimmer 3s infinite; pointer-events: none;
                    }}
                    @keyframes shimmer {{ 
                        0% {{ transform: translateX(-100%) rotate(30deg); }} 
                        100% {{ transform: translateX(100%) rotate(30deg); }} 
                    }}
                    
                    /* Refresh Button */
                    .btn-restart {{
                        display: inline-flex; align-items: center; gap: 8px; margin-top: 25px; 
                        color: #64748b; font-size: 14px; font-weight: 600; text-decoration: none; 
                        transition: 0.3s; cursor: pointer; background: none; border: none;
                    }}
                    .btn-restart:hover {{ color: #0088cc; }}
                </style>
                
                <div class="success-container">
                    <div class="icon-wrapper">
                        <i class="fa-solid fa-check"></i>
                    </div>
                    
                    <h2 style="color: #0f172a; font-size: 26px; font-weight: 800; margin-bottom: 8px; letter-spacing: -0.5px;">Transformation Complete</h2>
                    <p style="color: #64748b; font-size: 15px;">Your document is optimized and ready for download.</p>
                    
                    <!-- Premium Dynamic File Preview -->
                    <div class="file-box">
                        <i class="fa-solid fa-file-word"></i>
                        <div class="file-info">
                            <span class="file-name" title="{new_filename}">{new_filename}</span>
                            <span class="file-badge"><i class="fa-solid fa-bolt"></i> LLaMA-3 Processed</span>
                        </div>
                    </div>
                    
                    <!-- Shimmer Action Button -->
                    <a href="/download/{new_filename}" class="btn-download-pro">
                        <i class="fa-solid fa-download"></i> Download Optimized File
                    </a>
                    
                    <br>
                    <!-- JavaScript Page Reload Button -->
                    <button onclick="window.location.reload()" class="btn-restart">
                        <i class="fa-solid fa-rotate-right"></i> Generate another document
                    </button>
                </div>
            """})
        except Exception as e:
            return jsonify({"error": str(e)}), 500

@app.route('/download/<filename>')
def download_file(filename):
    return send_file(os.path.join(app.config['UPLOAD_FOLDER'], filename), as_attachment=True)

# SERVER START
if __name__ == '__main__':
    app.run(debug=True, use_reloader=False, port=5000)