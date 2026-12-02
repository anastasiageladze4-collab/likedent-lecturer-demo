"""Like Dent two-role LOCAL development API (patient and doctor only).

Development-only doctor activation is explicitly enabled by run_local.py.
It verifies an email code printed on the same laptop, NOT clinical credentials.
Never deploy this mode or use real patient records with it.
"""
import hashlib
import hmac
import smtplib
import ssl
from email.message import EmailMessage
import json
import os
import re
import secrets
import sqlite3
import binascii
import time
import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, EmailStr, Field

try:  # Optional: only needed when LIKEDENT_DATABASE_URL points at Postgres (e.g. Supabase).
    import psycopg
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool
except ImportError:  # pragma: no cover - SQLite-only installs
    psycopg = None

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get('LIKEDENT_DATA_DIR', str(ROOT / 'data'))).resolve()
DB_FILE = DATA / 'likedent.sqlite3'
# When set (e.g. a Supabase session-pooler URI), Postgres replaces the local SQLite file.
# Uploaded files still live in UPLOADS on local disk.
DATABASE_URL = os.environ.get('LIKEDENT_DATABASE_URL', '').strip()
UPLOADS = DATA / 'private_uploads'
COOKIE = 'ld_session'
SESSION_AGE = 12 * 3600
MAX_FILE = 20 * 1024 * 1024
MAX_TOTAL = 60 * 1024 * 1024
MAX_FILES = 10
RESET_TTL = 10 * 60  # 10 minutes
RESET_COOLDOWN = 60
RESET_MAX_PER_HOUR = 4
RESET_MAX_WRONG_CODES = 5
# An ephemeral key invalidates outstanding reset codes if the local server restarts.
# For a multi-worker service, configure one secret shared across workers.
RESET_SECRET = os.environ.get('LIKEDENT_RESET_PEPPER', '').encode() or secrets.token_bytes(32)
CLINIC_TZ = ZoneInfo('Asia/Tbilisi')


def local_reset_testing():
    return os.environ.get('LIKEDENT_LOCAL_PASSWORD_RESET') == '1'


def reset_delivery_available():
    return local_reset_testing() or bool(os.environ.get('LIKEDENT_SMTP_HOST') and os.environ.get('LIKEDENT_SMTP_FROM'))


def reset_code_hash(user_id, code):
    return hmac.new(RESET_SECRET, (user_id + ':' + code).encode(), hashlib.sha256).hexdigest()


def deliver_reset_code(email, code):
    """Send a code to the account email; local test mode prints it on THIS computer.

    Never put a reset code in an HTTP response or store it in plaintext.
    """
    if local_reset_testing():
        print(f'[LOCAL DEV PASSWORD RESET] {email}: {code}', flush=True)
        return
    host = os.environ.get('LIKEDENT_SMTP_HOST', '').strip()
    sender = os.environ.get('LIKEDENT_SMTP_FROM', '').strip()
    if not host or not sender:
        raise RuntimeError('Password reset email delivery is not configured.')
    port = int(os.environ.get('LIKEDENT_SMTP_PORT', '587'))
    secure_mode = os.environ.get('LIKEDENT_SMTP_SECURITY', 'starttls').strip().lower()
    if secure_mode not in ('starttls', 'ssl'):
        raise RuntimeError('SMTP must use STARTTLS or TLS/SSL.')
    msg = EmailMessage()
    msg['From'] = sender
    msg['To'] = email
    msg['Subject'] = 'Like Dent — პაროლის აღდგენის კოდი'
    msg.set_content(f'Like Dent-ის პაროლის აღდგენის კოდია: {code}\n\nკოდი მოქმედებს 10 წუთის განმავლობაში. თუ ეს მოთხოვნა თქვენ არ გაგიგზავნიათ, უგულებელყავით წერილი.\n')
    context = ssl.create_default_context()
    if secure_mode == 'ssl':
        client = smtplib.SMTP_SSL(host, port, context=context, timeout=12)
    else:
        client = smtplib.SMTP(host, port, timeout=12)
    with client as smtp:
        if secure_mode == 'starttls':
            smtp.ehlo()
            smtp.starttls(context=context)
            smtp.ehlo()
        user = os.environ.get('LIKEDENT_SMTP_USERNAME', '')
        password = os.environ.get('LIKEDENT_SMTP_PASSWORD', '')
        if user:
            smtp.login(user, password)
        smtp.send_message(msg)

def local_doctor_testing():
    """Explicit opt-in: only the supplied loopback launcher enables local test doctors."""
    return os.environ.get('LIKEDENT_LOCAL_DOCTOR_SELF_ACTIVATE') == '1'
ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2)

STAGING_DEMO = os.environ.get('LIKEDENT_STAGING_DEMO') == '1'
ALLOWED_HOSTS = [host.strip() for host in os.environ.get(
    'LIKEDENT_ALLOWED_HOSTS', 'localhost,127.0.0.1,testserver').split(',') if host.strip()]
app = FastAPI(title='Like Dent local API', docs_url='/api/docs', redoc_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)

@app.middleware('http')
async def staging_gate(req: Request, call_next):
    if STAGING_DEMO and req.url.path != '/healthz':
        username = os.environ.get('LIKEDENT_DEMO_GATE_USER', '')
        password = os.environ.get('LIKEDENT_DEMO_GATE_PASSWORD', '')
        if not username and not password:
            # Gate deliberately switched off: the demo opens without the browser login prompt.
            return await call_next(req)
        if not username or not password:
            return PlainTextResponse('Staging access is not configured.', status_code=503)
        import base64
        try:
            scheme, encoded = req.headers.get('Authorization', '').split(' ', 1)
            supplied = base64.b64decode(encoded, validate=True).decode('utf-8')
            supplied_user, supplied_password = supplied.split(':', 1)
            authorized = scheme.lower() == 'basic' and secrets.compare_digest(supplied_user, username) and secrets.compare_digest(supplied_password, password)
        except (ValueError, UnicodeDecodeError, binascii.Error):
            authorized = False
        if not authorized:
            return PlainTextResponse('Staging demo: use the access details supplied by the owner.', status_code=401,
                                     headers={'WWW-Authenticate': 'Basic realm="Like Dent staging demo"', 'Cache-Control': 'no-store'})
    return await call_next(req)

SCHEMA = '''
PRAGMA foreign_keys=ON;
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE, full_name TEXT NOT NULL,
 email TEXT NOT NULL UNIQUE, phone TEXT NOT NULL, city TEXT NOT NULL DEFAULT '', birth_date TEXT NOT NULL DEFAULT '',
 password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('patient','doctor','admin')),
 email_verified INTEGER NOT NULL DEFAULT 0, doctor_approved INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS verification(user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 code_hash TEXT NOT NULL, expires REAL NOT NULL, failed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS password_resets(user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 code_hash TEXT NOT NULL, expires REAL NOT NULL, failed INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS password_reset_limits(email_hash TEXT PRIMARY KEY,
 window_start REAL NOT NULL, requests INTEGER NOT NULL DEFAULT 0, last_requested REAL NOT NULL);
CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY, csrf TEXT NOT NULL,
 user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS cases(id TEXT PRIMARY KEY, patient_id TEXT NOT NULL REFERENCES users(id),
 doctor_id TEXT NOT NULL REFERENCES users(id), specialist_id TEXT NOT NULL, question TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'new', created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS assets(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, original_name TEXT NOT NULL, mime TEXT NOT NULL, stored TEXT NOT NULL, bytes INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS replies(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
 doctor_id TEXT NOT NULL REFERENCES users(id), stored TEXT NOT NULL, mime TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY, case_id TEXT NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
 sender_id TEXT NOT NULL REFERENCES users(id), sender_role TEXT NOT NULL, body TEXT NOT NULL, created_at REAL NOT NULL,
 read_by_patient REAL, read_by_doctor REAL);
CREATE TABLE IF NOT EXISTS notifications(id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 case_id TEXT REFERENCES cases(id) ON DELETE CASCADE, kind TEXT NOT NULL, message TEXT NOT NULL,
 created_at REAL NOT NULL, read_at REAL);
CREATE TABLE IF NOT EXISTS doctor_profiles(user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 specialty TEXT NOT NULL DEFAULT '', bio TEXT NOT NULL DEFAULT '', is_visible INTEGER NOT NULL DEFAULT 0,
 review_status TEXT NOT NULL DEFAULT 'pending', review_note TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS doctor_weekly_availability(
 doctor_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 weekday INTEGER NOT NULL CHECK(weekday BETWEEN 0 AND 6),
 morning INTEGER NOT NULL DEFAULT 0, afternoon INTEGER NOT NULL DEFAULT 0, evening INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(doctor_id, weekday));
CREATE TABLE IF NOT EXISTS doctor_time_blocks(
 id TEXT PRIMARY KEY, doctor_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 visit_date TEXT NOT NULL, start_time TEXT NOT NULL, end_time TEXT NOT NULL,
 note TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_doctor_blocks_date ON doctor_time_blocks(doctor_id, visit_date);
CREATE TABLE IF NOT EXISTS clinic_bookings(
 id TEXT PRIMARY KEY, patient_id TEXT REFERENCES users(id) ON DELETE SET NULL,
 doctor_id TEXT NOT NULL REFERENCES users(id), first_name TEXT NOT NULL, last_name TEXT NOT NULL,
 phone TEXT NOT NULL, email TEXT NOT NULL, visit_date TEXT NOT NULL,
 preferred_slot TEXT NOT NULL CHECK(preferred_slot IN ('morning','afternoon','evening')),
 requested_time TEXT NOT NULL, confirmed_time TEXT, comment TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL CHECK(status IN ('requested','confirmed','declined','cancelled')),
 created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_bookings_doctor_date ON clinic_bookings(doctor_id, visit_date, status);
CREATE INDEX IF NOT EXISTS idx_bookings_patient ON clinic_bookings(patient_id, created_at);
CREATE INDEX IF NOT EXISTS idx_cases_patient ON cases(patient_id, created_at);
CREATE INDEX IF NOT EXISTS idx_cases_doctor ON cases(doctor_id, created_at);
CREATE INDEX IF NOT EXISTS idx_notifications_user ON notifications(user_id, created_at);
'''

# Postgres variant of SCHEMA: 8-byte floats for epoch timestamps (Postgres REAL is 4-byte),
# an explicit insertion order for assets (no rowid), and an advisory lock so several
# workers starting at once do not race on CREATE TABLE IF NOT EXISTS.
PG_SCHEMA = ('SELECT pg_advisory_xact_lock(727274);\n' + re.sub(r'\bREAL\b', 'DOUBLE PRECISION', SCHEMA)
             .replace('PRAGMA foreign_keys=ON;\n', '')
             .replace('bytes INTEGER NOT NULL);', 'bytes INTEGER NOT NULL, seq BIGINT GENERATED ALWAYS AS IDENTITY);'))
BOOKING_LOCK_KEY = 727275
INTEGRITY_ERRORS = (sqlite3.IntegrityError,) + ((psycopg.IntegrityError,) if psycopg else ())

def _pg_sql(sql):
    """Translate the app's SQLite dialect to Postgres."""
    sql = sql.replace('ORDER BY rowid', 'ORDER BY seq').replace('u.full_name COLLATE NOCASE', 'lower(u.full_name)')
    return sql.replace('%', '%%').replace('?', '%s')

class _PgConnection:
    """Expose the small sqlite3.Connection surface the app uses on top of psycopg."""
    def __init__(self, con): self._con = con
    def execute(self, sql, params=()):
        if sql.strip().upper() == 'BEGIN IMMEDIATE':
            # SQLite takes the database write lock here; serialize booking checks the same way.
            return self._con.execute('SELECT pg_advisory_xact_lock(%s)', (BOOKING_LOCK_KEY,))
        return self._con.execute(_pg_sql(sql), tuple(params))
    def executescript(self, script): return self._con.execute(script)

_pg_pools = {}
def _pg_pool():
    if psycopg is None:
        raise RuntimeError('LIKEDENT_DATABASE_URL is set but psycopg is not installed: pip install -r requirements.txt')
    pool = _pg_pools.get(DATABASE_URL)
    if pool is None:
        # prepare_threshold=None keeps it compatible with Supabase's transaction pooler too.
        pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=int(os.environ.get('LIKEDENT_DB_POOL_SIZE', '5')),
                              kwargs={'row_factory': dict_row, 'prepare_threshold': None},
                              check=ConnectionPool.check_connection, open=True)
        _pg_pools[DATABASE_URL] = pool
    return pool

def init_db():
    DATA.mkdir(parents=True, exist_ok=True)
    UPLOADS.mkdir(parents=True, exist_ok=True, mode=0o700)
    try: os.chmod(DATA, 0o700); os.chmod(UPLOADS, 0o700)
    except OSError: pass
    with db() as con:
        con.executescript(PG_SCHEMA if DATABASE_URL else SCHEMA)
        # Migrate verified doctors already created in v110.4, for LOCAL TESTING ONLY.
        # This is not a professional license check and never runs without opt-in.
        if local_doctor_testing():
            con.execute("UPDATE users SET doctor_approved=1 WHERE role='doctor' AND email_verified=1")
            con.execute("UPDATE doctor_profiles SET review_status='local_testing',review_note='' "
                        "WHERE user_id IN (SELECT id FROM users WHERE role='doctor' AND email_verified=1)")

@contextmanager
def db():
    if DATABASE_URL:
        # Commits on success, rolls back on any exception (including HTTPException).
        with _pg_pool().connection() as con:
            yield _PgConnection(con)
        return
    con = sqlite3.connect(DB_FILE, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA foreign_keys=ON')
    try:
        yield con
        con.commit()
    except:
        con.rollback()
        raise
    finally:
        con.close()

def now(): return time.time()
def uid(): return str(uuid.uuid4())
def sha(t): return hashlib.sha256(t.encode('utf-8')).hexdigest()
def err(code, msg): raise HTTPException(status_code=code, detail=msg)
def user_json(r):
    return {'id':r['id'], 'username':r['username'], 'full_name':r['full_name'],
            'role':r['role'], 'doctor_approved':bool(r['doctor_approved']), 'email_verified':bool(r['email_verified'])}

def session_data(req: Request):
    token=req.cookies.get(COOKIE)
    if not token:return None
    with db() as c:
        s=c.execute('SELECT * FROM sessions WHERE token_hash=? AND expires>?', (sha(token),now())).fetchone()
        if not s:return None
        u=c.execute('SELECT * FROM users WHERE id=?', (s['user_id'],)).fetchone()
        return (u,s) if u else None

def auth(req: Request):
    v=session_data(req)
    if not v:err(401,'გთხოვთ შეხვიდეთ ანგარიშში.')
    user,session=v
    if req.method not in ('GET','HEAD','OPTIONS'):
        csrf=req.headers.get('X-LD-CSRF','')
        if not csrf or not secrets.compare_digest(csrf,session['csrf']):err(403,'უსაფრთხოების ტოკენი არასწორია. განაახლეთ გვერდი.')
    return user

def role(user, *roles):
    if user['role'] not in roles:err(403,'ამ მოქმედებაზე წვდომა არ გაქვთ.')

def approved(user):
    role(user,'doctor')
    if not user['doctor_approved']:err(403,'ექიმის პროფესიული უფლებამოსილება ჯერ არ არის დადასტურებული.')

def login_cookie(response:Response,user):
    token=secrets.token_urlsafe(48); csrf=secrets.token_urlsafe(32)
    with db() as c:
        c.execute('INSERT INTO sessions(token_hash,csrf,user_id,expires) VALUES(?,?,?,?)',(sha(token),csrf,user['id'],now()+SESSION_AGE))
    response.set_cookie(COOKIE,token,httponly=True,samesite='lax',secure=STAGING_DEMO or os.environ.get('LIKEDENT_SECURE_COOKIES') == '1',max_age=SESSION_AGE,path='/')
    response.headers['Cache-Control']='no-store'
    return {'user':user_json(user),'csrf':csrf}

@app.middleware('http')
async def secure_headers(req, call_next):
    res=await call_next(req)
    res.headers['X-Content-Type-Options']='nosniff'
    res.headers['Referrer-Policy']='no-referrer'
    res.headers['X-Frame-Options']='DENY'
    res.headers['Cache-Control']='no-store' if req.url.path.startswith('/api/') else 'no-cache'
    res.headers['Permissions-Policy']='geolocation=(), microphone=(self), camera=(self)'
    return res

@app.get('/', include_in_schema=False)
def home(): return FileResponse(ROOT/'public'/'index.html',media_type='text/html')

@app.get('/healthz', include_in_schema=False)
def healthz(): return {'ok': True}

@app.get('/favicon.ico', include_in_schema=False)
def favicon(): return Response(status_code=204)

@app.get('/api/config')
def config():return {'connected':True,'signup_enabled':not STAGING_DEMO,'turnstile_required':False,'environment':'staging-demo' if STAGING_DEMO else 'local-development','doctor_testing_mode':local_doctor_testing(),'password_recovery_available':reset_delivery_available() and not STAGING_DEMO,'password_recovery_local':local_reset_testing() and not STAGING_DEMO}

@app.get('/api/me')
def me(req:Request):
    v=session_data(req)
    if not v: return {'user':None,'csrf':''}
    return {'user':user_json(v[0]),'csrf':v[1]['csrf']}

class Register(BaseModel):
    full_name:str=Field(min_length=5,max_length=100)
    email:EmailStr
    phone:str=Field(min_length=5,max_length=35)
    password:str=Field(min_length=10,max_length=128)
    account_type:str='patient'
    consent:bool=False
    website:str=''
    turnstile_token:str=''

@app.post('/api/register', status_code=201)
def register(body:Register):
    if STAGING_DEMO:err(403,'საჩვენებელ ონლაინ გარემოში რეგისტრაცია გამორთულია. გამოიყენეთ გამოგონილი დემო ანგარიშები.')
    if body.website or not body.consent:err(400,'გთხოვთ დაადასტუროთ პირობები.')
    if body.account_type not in ('patient','doctor'):err(400,'ანგარიშის ტიპი არასწორია.')
    email=str(body.email).strip().lower(); code=f'{secrets.randbelow(1000000):06d}'
    try:
        with db() as c:
            u=uid()
            c.execute('INSERT INTO users(id,username,full_name,email,phone,password_hash,role,created_at) VALUES(?,?,?,?,?,?,?,?)',
                (u,email,body.full_name.strip(),email,body.phone.strip(),ph.hash(body.password),body.account_type,now()))
            c.execute('INSERT INTO verification(user_id,code_hash,expires) VALUES(?,?,?)',(u,sha(code),now()+600))
            if body.account_type=='doctor':c.execute('INSERT INTO doctor_profiles(user_id) VALUES(?)',(u,))
    except INTEGRITY_ERRORS:err(409,'ამ ელფოსტით ანგარიში უკვე არსებობს.')
    # Local-only developer workflow; never expose verification codes in public responses or logs.
    print(f'[LOCAL DEV EMAIL VERIFICATION] {email}: {code}',flush=True)
    return {'account':email,'message':'დადასტურების კოდი ნაჩვენებია ლოკალური სერვერის ტერმინალში.'}

class Verify(BaseModel):
    email:EmailStr
    code:str=Field(pattern=r'^\d{6}$')

@app.post('/api/verify-email')
def verify(body:Verify,response:Response):
    email=str(body.email).lower()
    with db() as c:
        u=c.execute('SELECT * FROM users WHERE email=?',(email,)).fetchone()
        if not u:err(400,'კოდი არასწორია ან ვადა გასულია.')
        row=c.execute('SELECT * FROM verification WHERE user_id=?',(u['id'],)).fetchone()
        if not row or row['expires']<now() or row['failed']>=5:err(400,'კოდი არასწორია ან ვადა გასულია.')
        wrong = not secrets.compare_digest(row['code_hash'],sha(body.code))
        if wrong:
            c.execute('UPDATE verification SET failed=failed+1 WHERE user_id=?',(u['id'],))
        else:
            if u['role']=='doctor' and local_doctor_testing():
                # LOCAL DEVELOPMENT ONLY: never equate email verification with medical accreditation.
                c.execute('UPDATE users SET email_verified=1,doctor_approved=1 WHERE id=?',(u['id'],))
                c.execute("UPDATE doctor_profiles SET review_status='local_testing',review_note='' WHERE user_id=?",(u['id'],))
            else:
                c.execute('UPDATE users SET email_verified=1 WHERE id=?',(u['id'],))
            c.execute('DELETE FROM verification WHERE user_id=?',(u['id'],))
            u=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
    if wrong:err(400,'კოდი არასწორია ან ვადა გასულია.')
    return login_cookie(response,u)

# Password recovery does not require an active session: both patient and doctor accounts
# may use the same flow. Resetting a password revokes every existing session.
class PasswordResetRequest(BaseModel):
    email: EmailStr

class PasswordResetConfirm(BaseModel):
    email: EmailStr
    code: str = Field(pattern=r'^\d{6}$')
    new_password: str = Field(min_length=12, max_length=128)

RESET_REQUEST_MESSAGE = 'თუ ამ ელფოსტით დადასტურებული ანგარიში არსებობს, აღდგენის კოდს მიიღებთ.'

@app.post('/api/password-reset/request')
def request_password_reset(body: PasswordResetRequest, req: Request):
    if STAGING_DEMO:err(503,'საჩვენებელ ონლაინ გარემოში პაროლის აღდგენა გამორთულია.')
    if not reset_delivery_available():
        err(503, 'პაროლის აღდგენა ჯერ არ არის კონფიგურირებული. დაუკავშირდით მხარდაჭერას.')
    email = str(body.email).strip().lower()
    t = now()
    limit_key = sha(email)
    should_send = False
    code = None
    u = None
    with db() as c:
        lim = c.execute('SELECT * FROM password_reset_limits WHERE email_hash=?', (limit_key,)).fetchone()
        if lim is None or t - lim['window_start'] >= 3600:
            requests = 0
            start = t
            last = 0
        else:
            requests = lim['requests']
            start = lim['window_start']
            last = lim['last_requested']
        if requests < RESET_MAX_PER_HOUR and t - last >= RESET_COOLDOWN:
            c.execute('INSERT INTO password_reset_limits(email_hash,window_start,requests,last_requested) VALUES(?,?,?,?) '
                      'ON CONFLICT(email_hash) DO UPDATE SET window_start=excluded.window_start, requests=excluded.requests, last_requested=excluded.last_requested',
                      (limit_key, start, requests + 1, t))
            u = c.execute("SELECT id,email FROM users WHERE email=? AND role IN ('patient','doctor') AND email_verified=1", (email,)).fetchone()
            if u:
                code = f'{secrets.randbelow(1000000):06d}'
                c.execute('INSERT INTO password_resets(user_id,code_hash,expires,failed) VALUES(?,?,?,0) '
                          'ON CONFLICT(user_id) DO UPDATE SET code_hash=excluded.code_hash, expires=excluded.expires,failed=0',
                          (u['id'],reset_code_hash(u['id'],code),t+RESET_TTL))
                should_send = True
    if should_send:
        try:
            deliver_reset_code(email, code)
        except Exception:
            # Never keep an undelivered code active; never expose account existence.
            with db() as c:
                c.execute('DELETE FROM password_resets WHERE user_id=? AND code_hash=?',
                          (u['id'], reset_code_hash(u['id'], code)))
            # Intentionally do not log SMTP credentials or one-time codes.
    return {'ok': True, 'message': RESET_REQUEST_MESSAGE}

@app.post('/api/password-reset/confirm')
def confirm_password_reset(body: PasswordResetConfirm):
    email = str(body.email).strip().lower()
    t = now()
    successful = False
    with db() as c:
        u = c.execute("SELECT id FROM users WHERE email=? AND role IN ('patient','doctor') AND email_verified=1", (email,)).fetchone()
        row = c.execute('SELECT * FROM password_resets WHERE user_id=?', (u['id'],)).fetchone() if u else None
        if row and row['expires'] >= t and row['failed'] < RESET_MAX_WRONG_CODES:
            valid = secrets.compare_digest(row['code_hash'],reset_code_hash(u['id'],body.code))
            if valid:
                # Hash before the update so a failure cannot leave a partial reset.
                hashed = ph.hash(body.new_password)
                c.execute('UPDATE users SET password_hash=? WHERE id=?',(hashed,u['id']))
                c.execute('DELETE FROM password_resets WHERE user_id=?',(u['id'],))
                c.execute('DELETE FROM sessions WHERE user_id=?',(u['id'],))
                successful = True
            else:
                c.execute('UPDATE password_resets SET failed=failed+1 WHERE user_id=?',(u['id'],))
    if not successful:
        err(400,'კოდი არასწორია ან ვადა გასულია. ახალი კოდის მოთხოვნა შეგიძლიათ.')
    return {'ok': True, 'message': 'პაროლი შეიცვალა. შედით ანგარიშში ახალი პაროლით.'}

class Login(BaseModel):
    username:str
    password:str

_failures={}
@app.post('/api/login')
def login(body:Login,response:Response,req:Request):
    key=(req.client.host if req.client else '')+'|'+body.username.lower().strip()
    recent=[t for t in _failures.get(key,[]) if now()-t<300]
    if len(recent)>=8:err(429,'შესვლის ძალიან ბევრი მცდელობა. სცადეთ მოგვიანებით.')
    with db() as c: u=c.execute('SELECT * FROM users WHERE username=?',(body.username.lower().strip(),)).fetchone()
    try: good=bool(u and ph.verify(u['password_hash'],body.password))
    except (VerifyMismatchError,VerificationError):good=False
    if not good or not u['email_verified'] or u['role'] not in ('patient','doctor'):
        _failures[key]=recent+[now()]
        err(401,'ელფოსტა ან პაროლი არასწორია, ან ანგარიში დაუდასტურებელია.')
    _failures.pop(key,None)
    return login_cookie(response,u)

@app.post('/api/logout')
def logout(req:Request,response:Response,user=Depends(auth)):
    token=req.cookies.get(COOKIE)
    with db() as c:c.execute('DELETE FROM sessions WHERE token_hash=?',(sha(token),))
    response.delete_cookie(COOKIE,path='/')
    return {'ok':True}

@app.get('/api/profile')
def get_profile(user=Depends(auth)):
    return {'profile':{k:user[k] for k in ('full_name','email','phone','city','birth_date')}}

class ProfileUpdate(BaseModel):
    full_name:str=Field(min_length=3,max_length=100)
    phone:str=Field(min_length=5,max_length=35)
    city:str=Field(default='',max_length=80)
    birth_date:str=Field(default='',max_length=30)

@app.patch('/api/profile')
def change_profile(data:ProfileUpdate,user=Depends(auth)):
    with db() as c:
        c.execute('UPDATE users SET full_name=?,phone=?,city=?,birth_date=? WHERE id=?',
                 (data.full_name.strip(),data.phone.strip(),data.city.strip(),data.birth_date.strip(),user['id']))
        r=c.execute('SELECT * FROM users WHERE id=?',(user['id'],)).fetchone()
    return {'profile':{k:r[k] for k in ('full_name','email','phone','city','birth_date')}}

# Current HTML still offers one specialist ID ('mzia'). For LOCAL TESTING with exactly
# one verified test doctor, route automatically; otherwise require explicit matching.
# Future production: specialist -> verified doctor mapping and clinician credential checks.
DOCTOR_SPECIALISTS={'mzia'}
def find_doctor(c,specialist_id):
    if specialist_id not in DOCTOR_SPECIALISTS:err(400,'არჩეული სპეციალისტი ჯერ არ არის დაკავშირებული.')
    doctor_email=os.environ.get('LIKEDENT_DOCTOR_EMAIL','').strip().lower()
    if doctor_email:
        doc=c.execute("SELECT * FROM users WHERE email=? AND role='doctor' AND email_verified=1 AND doctor_approved=1",(doctor_email,)).fetchone()
        if not doc:err(503,'არჩეული ექიმის ანგარიში ჯერ არ არის აქტიური.')
        return doc
    doctors=c.execute("SELECT * FROM users WHERE role='doctor' AND email_verified=1 AND doctor_approved=1 ORDER BY created_at,id").fetchall()
    if len(doctors)==1:
        return doctors[0]
    if not doctors:
        err(503,'მიმართვის მისაღებად აქტიური ექიმი ჯერ არ არის დაკავშირებული.')
    err(503,'რამდენიმე ექიმია რეგისტრირებული. მიმართვების განაწილებისთვის საჭიროა სპეციალისტის არჩევანის დაკავშირება.')

def own_case(c,user,case_id):
    item=c.execute('SELECT * FROM cases WHERE id=?',(case_id,)).fetchone()
    if not item:err(404,'მიმართვა ვერ მოიძებნა.')
    if user['role']=='patient' and item['patient_id']==user['id']:return item
    if user['role']=='doctor' and item['doctor_id']==user['id'] and user['doctor_approved']:return item
    err(403,'ამ მიმართვაზე წვდომა არ გაქვთ.')

def serialize_case(c,item,for_doctor=False,user=None):
    files=c.execute('SELECT id,kind,original_name,mime FROM assets WHERE case_id=? ORDER BY rowid',(item['id'],)).fetchall()
    reply=c.execute('SELECT id,created_at,mime FROM replies WHERE case_id=? ORDER BY created_at DESC LIMIT 1',(item['id'],)).fetchone()
    count=c.execute('SELECT COUNT(*) AS n FROM messages WHERE case_id=?',(item['id'],)).fetchone()['n']
    unread=0
    if user:
        column='read_by_doctor' if user['role']=='doctor' else 'read_by_patient'
        unread=c.execute(f'SELECT COUNT(*) AS n FROM messages WHERE case_id=? AND {column} IS NULL AND sender_id<>?',(item['id'],user['id'])).fetchone()['n']
    data={'id':item['id'],'status':item['status'],'specialist_id':item['specialist_id'],
      'question':item['question'],'created_at':item['created_at'],'attachments':[dict(x) for x in files],
      'reply':dict(reply) if reply else None,'message_count':count,'message_unread':unread}
    if for_doctor:
        p=c.execute('SELECT * FROM users WHERE id=?',(item['patient_id'],)).fetchone()
        data['sender']={k:p[k] for k in ('id','full_name','email','phone','city','birth_date')}|{'email_verified':bool(p['email_verified'])}
    return data

@app.get('/api/cases')
def list_cases(user=Depends(auth)):
    if user['role']=='doctor':
        approved(user);field='doctor_id'
    else:role(user,'patient');field='patient_id'
    with db() as c:
        cases=c.execute(f'SELECT * FROM cases WHERE {field}=? ORDER BY created_at DESC',(user['id'],)).fetchall()
        return {'cases':[serialize_case(c,x,user['role']=='doctor',user) for x in cases]}

@app.get('/api/cases/{case_id}')
def case_detail(case_id:str,user=Depends(auth)):
    with db() as c:return serialize_case(c,own_case(c,user,case_id),user['role']=='doctor',user)

ALLOWED={'photo':{'image/jpeg':('.jpg','.jpeg'),'image/png':('.png',),'image/webp':('.webp',)},
         'video':{'video/mp4':('.mp4',),'video/webm':('.webm',)}}
def inspect_content(blob,mime,kind):
    if kind=='photo':
        if mime=='image/jpeg':return blob[:3]==b'\xff\xd8\xff'
        if mime=='image/png':return blob[:8]==b'\x89PNG\r\n\x1a\n'
        if mime=='image/webp':return blob[:4]==b'RIFF' and blob[8:12]==b'WEBP'
    if kind=='video':
        if mime=='video/mp4':return blob[4:8]==b'ftyp'
        if mime=='video/webm':return blob[:4]==b'\x1a\x45\xdf\xa3'
    return False

async def prepare_files(uploads,kind):
    out=[]
    for f in uploads:
        content_type=(f.content_type or '').split(';',1)[0].strip().lower()
        if content_type not in ALLOWED[kind]:err(415,'ფაილის ფორმატი არ არის მხარდაჭერილი.')
        file_name=Path(f.filename or '').name[:120]
        if not file_name or Path(file_name).suffix.lower() not in ALLOWED[kind][content_type]:err(415,'ფაილის გაფართოება არასწორია.')
        b=await f.read(MAX_FILE+1)
        if len(b)>MAX_FILE:err(413,'ერთ ფაილზე დასაშვები ზომა გადაჭარბებულია.')
        if not inspect_content(b,content_type,kind):err(415,'ფაილის შიგთავსი არ ემთხვევა ფორმატს.')
        out.append((kind,file_name,content_type,b))
    return out

@app.post('/api/cases',status_code=201)
async def create_case(specialist_id:str=Form(...),question:str=Form(...),schema_version:str=Form('1'),
                      photos:list[UploadFile]=File(default=[]),videos:list[UploadFile]=File(default=[]),user=Depends(auth)):
    role(user,'patient')
    if len(question.strip())<2 or len(question)>2500:err(422,'შეკითხვის სიგრძე არასწორია.')
    if not photos and not videos:err(422,'დაამატეთ ფოტო ან ვიდეო.')
    if len(photos)+len(videos)>MAX_FILES:err(413,'ფაილების რაოდენობის ლიმიტი გადაჭარბებულია.')
    parts=await prepare_files(photos,'photo')+await prepare_files(videos,'video')
    if sum(len(p[3]) for p in parts)>MAX_TOTAL:err(413,'ფაილების ჯამური ზომა გადაჭარბებულია.')
    cid=uid();stored=[]
    try:
        with db() as c:
            doc=find_doctor(c,specialist_id)
            c.execute('INSERT INTO cases(id,patient_id,doctor_id,specialist_id,question,status,created_at) VALUES(?,?,?,?,?,?,?)',
                      (cid,user['id'],doc['id'],specialist_id,question.strip(),'new',now()))
            for kind,name,mime,blob in parts:
                aid=uid();fid=uid()
                path=UPLOADS/fid
                with path.open('xb') as handle:handle.write(blob)
                stored.append(path)
                c.execute('INSERT INTO assets(id,case_id,kind,original_name,mime,stored,bytes) VALUES(?,?,?,?,?,?,?)',
                          (aid,cid,kind,name,mime,fid,len(blob)))
            create_notice(c,doc['id'],cid,'new_case','ახალი მიმართვა მიღებულია.')
    except:
        for p in stored:p.unlink(missing_ok=True)
        raise
    return {'case':{'id':cid,'attachments':len(parts),'status':'new'}}

@app.get('/api/cases/{case_id}/assets/{asset_id}')
def get_asset(case_id:str,asset_id:str,user=Depends(auth)):
    with db() as c:
        own_case(c,user,case_id)
        a=c.execute('SELECT * FROM assets WHERE case_id=? AND id=?',(case_id,asset_id)).fetchone()
    if not a:err(404,'ფაილი ვერ მოიძებნა.')
    return FileResponse(stored_file(a['stored']),media_type=a['mime'],headers={'Content-Disposition':'inline','X-Content-Type-Options':'nosniff','Cache-Control':'private, no-store'})

def stored_file(name):
    # Hosts with a temporary disk (e.g. Render free) lose uploads on restart while DB rows remain.
    path=UPLOADS/name
    if not path.is_file():err(404,'ფაილი სერვერზე აღარ არის ხელმისაწვდომი.')
    return path

def create_notice(c,user_id,case_id,kind,message):
    c.execute('INSERT INTO notifications(id,user_id,case_id,kind,message,created_at) VALUES(?,?,?,?,?,?)',
              (uid(),user_id,case_id,kind,message[:400],now()))

@app.post('/api/cases/{case_id}/reply',status_code=201)
async def publish_reply(case_id:str,response_video:UploadFile=File(...),user=Depends(auth)):
    approved(user)
    parts=await prepare_files([response_video],'video'); blob=parts[0][3]
    with db() as c: item=own_case(c,user,case_id)
    stored_id=uid();path=UPLOADS/stored_id
    path.write_bytes(blob)
    try:
        with db() as c:
            reply=uid()
            c.execute('INSERT INTO replies(id,case_id,doctor_id,stored,mime,created_at) VALUES(?,?,?,?,?,?)',
                      (reply,case_id,user['id'],stored_id,parts[0][2],now()))
            c.execute('UPDATE cases SET status=? WHERE id=?',('answered',case_id))
            create_notice(c,item['patient_id'],case_id,'reply_ready','ექიმის ვიდეოპასუხი მზადაა.')
    except:
        path.unlink(missing_ok=True);raise
    return {'reply':{'id':reply,'created_at':now()},'ok':True}

@app.get('/api/cases/{case_id}/reply')
def latest_reply(case_id:str,user=Depends(auth)):
    with db() as c:
        own_case(c,user,case_id)
        r=c.execute('SELECT * FROM replies WHERE case_id=? ORDER BY created_at DESC LIMIT 1',(case_id,)).fetchone()
    if not r:err(404,'პასუხი ჯერ არ არის.')
    return FileResponse(stored_file(r['stored']),media_type=r['mime'],headers={'Content-Disposition':'inline','Cache-Control':'private, no-store'})

@app.get('/api/cases/{case_id}/replies')
def reply_history(case_id:str,user=Depends(auth)):
    with db() as c:
        own_case(c,user,case_id)
        rows=c.execute('SELECT id,created_at,mime FROM replies WHERE case_id=? ORDER BY created_at DESC',(case_id,)).fetchall()
    return {'replies':[dict(r) for r in rows]}

@app.get('/api/cases/{case_id}/replies/{reply_id}')
def reply_video(case_id:str,reply_id:str,user=Depends(auth)):
    with db() as c:
        own_case(c,user,case_id)
        r=c.execute('SELECT * FROM replies WHERE case_id=? AND id=?',(case_id,reply_id)).fetchone()
    if not r:err(404,'პასუხი ვერ მოიძებნა.')
    return FileResponse(stored_file(r['stored']),media_type=r['mime'],headers={'Content-Disposition':'inline','Cache-Control':'private, no-store'})

class MessageIn(BaseModel):
    body:str=Field(min_length=2,max_length=2000)

@app.get('/api/cases/{case_id}/messages')
def list_messages(case_id:str,user=Depends(auth)):
    with db() as c:
        own_case(c,user,case_id)
        rows=c.execute('SELECT id,body,sender_role,created_at FROM messages WHERE case_id=? ORDER BY created_at,id',(case_id,)).fetchall()
    return {'messages':[dict(r) for r in rows]}

@app.post('/api/cases/{case_id}/messages',status_code=201)
def send_message(case_id:str,body:MessageIn,user=Depends(auth)):
    with db() as c:
        item=own_case(c,user,case_id);mid=uid()
        c.execute('INSERT INTO messages(id,case_id,sender_id,sender_role,body,created_at) VALUES(?,?,?,?,?,?)',
                  (mid,case_id,user['id'],user['role'],body.body.strip(),now()))
        recipient=item['doctor_id'] if user['role']=='patient' else item['patient_id']
        create_notice(c,recipient,case_id,'case_message','ახალი შეტყობინება მიმართვის მიმოწერაში.')
    return {'id':mid,'ok':True}

class ReadMessages(BaseModel):
    last_id:str

@app.post('/api/cases/{case_id}/messages/read')
def read_messages(case_id:str,body:ReadMessages,user=Depends(auth)):
    col='read_by_patient' if user['role']=='patient' else 'read_by_doctor'
    with db() as c:
        own_case(c,user,case_id)
        last=c.execute('SELECT created_at FROM messages WHERE case_id=? AND id=?',(case_id,body.last_id)).fetchone()
        if not last:err(404,'შეტყობინება ვერ მოიძებნა.')
        c.execute(f'UPDATE messages SET {col}=? WHERE case_id=? AND created_at<=? AND sender_id<>? AND {col} IS NULL',
                  (now(),case_id,last['created_at'],user['id']))
    return {'ok':True}

@app.get('/api/notifications')
def notifications(user=Depends(auth)):
    with db() as c:
        items=[dict(x) for x in c.execute('SELECT id,case_id,kind,message,created_at,read_at FROM notifications WHERE user_id=? ORDER BY created_at DESC LIMIT 200',(user['id'],))]
    return {'unread':sum(1 for n in items if n['read_at'] is None),'notifications':items}

@app.post('/api/notifications/read-all')
def read_all_notifications(user=Depends(auth)):
    with db() as c:c.execute('UPDATE notifications SET read_at=? WHERE user_id=? AND read_at IS NULL',(now(),user['id']))
    return {'ok':True}

@app.post('/api/notifications/{notification_id}/read')
def mark_notification(notification_id:str,user=Depends(auth)):
    with db() as c:
        cur=c.execute('UPDATE notifications SET read_at=COALESCE(read_at,?) WHERE id=? AND user_id=?',
                      (now(),notification_id,user['id']))
        if cur.rowcount==0:err(404,'შეტყობინება ვერ მოიძებნა.')
    return {'ok':True}

@app.get('/api/doctor/patients/{patient_id}')
def doctor_patient(patient_id:str,user=Depends(auth)):
    approved(user)
    with db() as c:
        p=c.execute('SELECT * FROM users WHERE id=?',(patient_id,)).fetchone()
        cases=c.execute('SELECT * FROM cases WHERE doctor_id=? AND patient_id=? ORDER BY created_at DESC',(user['id'],patient_id)).fetchall()
        if not p or not cases:err(404,'პაციენტი ვერ მოიძებნა.')
        return {'patient':{k:p[k] for k in ('full_name','email','phone','city','birth_date')},
                'cases':[serialize_case(c,r,True,user) for r in cases]}

@app.get('/api/doctor/public-profile')
def doctor_profile(user=Depends(auth)):
    role(user,'doctor')
    with db() as c:
        r=c.execute('SELECT * FROM doctor_profiles WHERE user_id=?',(user['id'],)).fetchone()
    return (dict(r) | {'id':r['user_id']}) if r else {}

class DoctorProfile(BaseModel):
    specialty:str=Field(default='',max_length=120)
    bio:str=Field(default='',max_length=1500)
    is_visible:bool=False

@app.put('/api/doctor/public-profile')
def save_doctor_profile(body:DoctorProfile,user=Depends(auth)):
    role(user,'doctor')
    with db() as c:
        status='local_testing' if local_doctor_testing() else 'awaiting_external_verification'
        c.execute('UPDATE doctor_profiles SET specialty=?,bio=?,is_visible=?,review_status=?,review_note=? WHERE user_id=?',
                  (body.specialty.strip(),body.bio.strip(),int(body.is_visible),status,'',user['id']))
    return {'ok':True,'is_visible':body.is_visible,'review_status':status}

# No administrator routes. Production doctor credential verification must be integrated
# with an external trusted verification provider before real cases can be accepted.

BOOKING_PARTS = {'morning': (600, 720), 'afternoon': (720, 960), 'evening': (960, 1140)}

def clinic_date(value):
    try:
        day = date.fromisoformat(value)
    except (TypeError, ValueError):
        err(422, 'Enter a valid visit date.')
    today = datetime.now(CLINIC_TZ).date()
    if day < today or day > today + timedelta(days=180):
        err(422, 'Choose a date within the next 180 days.')
    return day

def clinic_time(value, end=False):
    if not isinstance(value, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', value):
        err(422, 'Enter a valid time.')
    hour, minute = map(int, value.split(':'))
    total = hour * 60 + minute
    if minute not in (0, 30) or total < 600 or total > 1140 or (total == 1140 and not end):
        err(422, 'Choose a 30-minute time between 10:00 and 19:00.')
    return total

def clinic_time_text(value):
    return f'{value // 60:02d}:{value % 60:02d}'

def clinic_doctor(c, doctor_id):
    row = c.execute("""SELECT u.* FROM users u JOIN doctor_profiles p ON p.user_id=u.id
        WHERE u.id=? AND u.role='doctor' AND u.email_verified=1 AND u.doctor_approved=1 AND p.is_visible=1""",
        (doctor_id,)).fetchone()
    if not row:
        err(404, 'This dentist is not currently accepting online bookings.')
    return row

def clinic_slots(c, doctor_id, day, exclude_id=None):
    schedule = c.execute('SELECT * FROM doctor_weekly_availability WHERE doctor_id=? AND weekday=?',
                          (doctor_id, day.weekday())).fetchone()
    if not schedule:
        return {'status': 'unconfigured', 'slots': {part: [] for part in BOOKING_PARTS}}
    blocks = c.execute('SELECT start_time,end_time FROM doctor_time_blocks WHERE doctor_id=? AND visit_date=?',
                       (doctor_id, day.isoformat())).fetchall()
    sql = "SELECT requested_time,confirmed_time,status FROM clinic_bookings WHERE doctor_id=? AND visit_date=? AND status IN ('requested','confirmed')"
    args = [doctor_id, day.isoformat()]
    if exclude_id:
        sql += ' AND id<>?'; args.append(exclude_id)
    taken = set()
    for item in c.execute(sql, args):
        taken.add(item['confirmed_time'] if item['status'] == 'confirmed' and item['confirmed_time'] else item['requested_time'])
    slots, current = {}, datetime.now(CLINIC_TZ)
    for part, (start, end) in BOOKING_PARTS.items():
        slots[part] = []
        if not schedule[part]:
            continue
        for value in range(start, end, 30):
            first, last = clinic_time_text(value), clinic_time_text(value + 30)
            if day == current.date() and value <= current.hour * 60 + current.minute:
                continue
            if first in taken or any(first < b['end_time'] and last > b['start_time'] for b in blocks):
                continue
            slots[part].append(first)
    return {'status': 'configured', 'slots': slots}

def optional_clinic_user(req):
    found = session_data(req)
    if not found:
        return None
    user, session = found
    if req.method not in ('GET', 'HEAD', 'OPTIONS'):
        csrf = req.headers.get('X-LD-CSRF', '')
        if not csrf or not secrets.compare_digest(csrf, session['csrf']):
            err(403, 'Your session expired. Refresh the page and try again.')
    return user

class ClinicBookingIn(BaseModel):
    first_name: str = Field(min_length=1, max_length=60)
    last_name: str = Field(min_length=1, max_length=60)
    phone: str = Field(min_length=5, max_length=35)
    email: EmailStr
    doctor_id: str = Field(min_length=1, max_length=80)
    visit_date: str
    preferred_slot: str
    requested_time: str
    comment: str = Field(default='', max_length=1000)
    website: str = ''
    consent: bool = False
    turnstile_token: str = ''

@app.get('/api/clinic/doctors')
def clinic_doctors():
    with db() as c:
        rows = c.execute("""SELECT u.id,u.full_name,p.specialty FROM users u JOIN doctor_profiles p ON p.user_id=u.id
            WHERE u.role='doctor' AND u.email_verified=1 AND u.doctor_approved=1 AND p.is_visible=1
            ORDER BY u.full_name COLLATE NOCASE,u.id""").fetchall()
    return {'doctors': [{'id': r['id'], 'name': r['full_name'], 'specialty': r['specialty']} for r in rows]}

@app.get('/api/clinic/availability')
def clinic_availability(doctor_id: str, visit_date: str):
    day = clinic_date(visit_date)
    with db() as c:
        clinic_doctor(c, doctor_id)
        return {'doctor_id': doctor_id, 'visit_date': day.isoformat(), **clinic_slots(c, doctor_id, day)}

@app.post('/api/clinic-bookings', status_code=201)
def create_clinic_booking(body: ClinicBookingIn, req: Request):
    user = optional_clinic_user(req)
    if user and user['role'] != 'patient':
        err(403, 'Only patients can submit a booking while signed in.')
    if body.website or not body.consent:
        err(400, 'Please complete the required booking fields and consent.')
    if body.preferred_slot not in BOOKING_PARTS:
        err(422, 'Choose a valid appointment period.')
    day, minutes = clinic_date(body.visit_date), clinic_time(body.requested_time)
    start, end = BOOKING_PARTS[body.preferred_slot]
    if not start <= minutes < end:
        err(422, 'The time does not match the selected appointment period.')
    booking_id, stamp = uid(), now()
    with db() as c:
        # Serialize availability checks and inserts across local SQLite connections.
        c.execute('BEGIN IMMEDIATE')
        clinic_doctor(c, body.doctor_id)
        available = clinic_slots(c, body.doctor_id, day)
        if body.requested_time not in available['slots'][body.preferred_slot]:
            err(409, 'That time is no longer available. Choose another time.')
        c.execute('''INSERT INTO clinic_bookings(id,patient_id,doctor_id,first_name,last_name,phone,email,
            visit_date,preferred_slot,requested_time,comment,status,created_at,updated_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,'requested',?,?)''',
            (booking_id, user['id'] if user else None, body.doctor_id, body.first_name.strip(), body.last_name.strip(),
             body.phone.strip(), str(body.email).strip().lower(), day.isoformat(), body.preferred_slot,
             body.requested_time, body.comment.strip(), stamp, stamp))
        create_notice(c, body.doctor_id, None, 'clinic_booking', 'A new appointment request is waiting for review.')
    return {'booking': {'id': booking_id, 'status': 'requested'}}

def clinic_booking_json(row, contact=False):
    data = {key: row[key] for key in ('id','visit_date','preferred_slot','requested_time','confirmed_time','status','comment','created_at')}
    if contact:
        data.update({key: row[key] for key in ('first_name','last_name','phone','email','doctor_id')})
    return data

@app.get('/api/clinic-bookings')
def list_clinic_bookings(user=Depends(auth)):
    if user['role'] == 'doctor':
        approved(user); field = 'doctor_id'
    else:
        role(user, 'patient'); field = 'patient_id'
    with db() as c:
        rows = c.execute(f'SELECT * FROM clinic_bookings WHERE {field}=? ORDER BY visit_date,requested_time,created_at',
                          (user['id'],)).fetchall()
    return {'bookings': [clinic_booking_json(row, user['role'] == 'doctor') for row in rows]}

@app.get('/api/doctor/calendar')
def doctor_calendar(user=Depends(auth)):
    role(user, 'doctor')
    with db() as c:
        rows = c.execute('SELECT * FROM doctor_weekly_availability WHERE doctor_id=? ORDER BY weekday', (user['id'],)).fetchall()
        by_day = {r['weekday']: r for r in rows}
        days = [{'weekday': d, 'morning': bool(by_day.get(d) and by_day[d]['morning']),
                 'afternoon': bool(by_day.get(d) and by_day[d]['afternoon']),
                 'evening': bool(by_day.get(d) and by_day[d]['evening'])} for d in range(7)]
        blocks = c.execute('''SELECT id,visit_date,start_time,end_time,note FROM doctor_time_blocks
            WHERE doctor_id=? AND visit_date>=? ORDER BY visit_date,start_time''', (user['id'], datetime.now(CLINIC_TZ).date().isoformat())).fetchall()
    return {'configured': bool(rows), 'days': days, 'blocks': [dict(r) for r in blocks]}

class ClinicWeekDay(BaseModel):
    weekday: int = Field(ge=0, le=6)
    morning: bool = False
    afternoon: bool = False
    evening: bool = False

class ClinicWeekIn(BaseModel):
    days: list[ClinicWeekDay] = Field(min_length=7, max_length=7)

@app.put('/api/doctor/calendar/weekly')
def save_doctor_calendar(body: ClinicWeekIn, user=Depends(auth)):
    approved(user)
    if sorted(day.weekday for day in body.days) != list(range(7)):
        err(422, 'Provide exactly one schedule row for each weekday.')
    with db() as c:
        for day in body.days:
            c.execute('''INSERT INTO doctor_weekly_availability(doctor_id,weekday,morning,afternoon,evening)
                VALUES(?,?,?,?,?) ON CONFLICT(doctor_id,weekday) DO UPDATE SET morning=excluded.morning,
                afternoon=excluded.afternoon,evening=excluded.evening''',
                (user['id'], day.weekday, int(day.morning), int(day.afternoon), int(day.evening)))
    return {'ok': True, 'configured': True}

class ClinicBlockIn(BaseModel):
    visit_date: str
    start_time: str
    end_time: str
    note: str = Field(default='', max_length=120)

@app.post('/api/doctor/calendar/blocks', status_code=201)
def create_doctor_block(body: ClinicBlockIn, user=Depends(auth)):
    approved(user)
    day = clinic_date(body.visit_date)
    start, end = clinic_time(body.start_time), clinic_time(body.end_time, end=True)
    if end <= start:
        err(422, 'The block end must be later than its start.')
    block_id = uid()
    with db() as c:
        c.execute('INSERT INTO doctor_time_blocks(id,doctor_id,visit_date,start_time,end_time,note,created_at) VALUES(?,?,?,?,?,?,?)',
                  (block_id, user['id'], day.isoformat(), body.start_time, body.end_time, body.note.strip(), now()))
    return {'ok': True, 'block': {'id': block_id, 'visit_date': day.isoformat(), 'start_time': body.start_time,
                                  'end_time': body.end_time, 'note': body.note.strip()}}

@app.delete('/api/doctor/calendar/blocks/{item_id}')
def delete_doctor_block(item_id: str, user=Depends(auth)):
    approved(user)
    with db() as c:
        cur = c.execute('DELETE FROM doctor_time_blocks WHERE id=? AND doctor_id=?', (item_id, user['id']))
        if not cur.rowcount:
            err(404, 'The selected calendar block was not found.')
    return {'ok': True}

class ClinicBookingDecision(BaseModel):
    status: str
    confirmed_time: str | None = None

@app.patch('/api/clinic-bookings/{item_id}')
def decide_clinic_booking(item_id: str, body: ClinicBookingDecision, user=Depends(auth)):
    approved(user)
    if body.status not in ('confirmed', 'declined'):
        err(422, 'Choose confirmed or declined.')
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        item = c.execute('SELECT * FROM clinic_bookings WHERE id=? AND doctor_id=?', (item_id, user['id'])).fetchone()
        if not item:
            err(404, 'The booking was not found.')
        if item['status'] != 'requested':
            err(409, 'Only pending booking requests can be reviewed.')
        chosen = None
        if body.status == 'confirmed':
            if not body.confirmed_time:
                err(422, 'Choose a confirmation time.')
            clinic_time(body.confirmed_time)
            day = clinic_date(item['visit_date'])
            times = clinic_slots(c, user['id'], day, exclude_id=item_id)['slots']
            if body.confirmed_time not in {t for group in times.values() for t in group}:
                err(409, 'That time is no longer available. Choose another time.')
            chosen = body.confirmed_time
        c.execute('UPDATE clinic_bookings SET status=?,confirmed_time=?,updated_at=? WHERE id=?',
                  (body.status, chosen, now(), item_id))
        if item['patient_id']:
            create_notice(c, item['patient_id'], None, 'clinic_booking_update', 'Your appointment request was ' + body.status + '.')
    return {'ok': True, 'status': body.status, 'confirmed_time': chosen}

class ClinicRescheduleIn(BaseModel):
    doctor_id: str = Field(min_length=1, max_length=80)
    visit_date: str
    requested_time: str

@app.post('/api/clinic-bookings/{item_id}/{action}')
def manage_clinic_booking(item_id: str, action: str, req: Request, body: ClinicRescheduleIn | None = None):
    user = auth(req)
    if user['role'] == 'patient':
        with db() as c:
            c.execute('BEGIN IMMEDIATE')
            item = c.execute('SELECT * FROM clinic_bookings WHERE id=? AND patient_id=?', (item_id, user['id'])).fetchone()
            if not item:
                err(404, 'The booking was not found.')
            if action == 'cancel':
                if item['status'] not in ('requested', 'confirmed'):
                    err(409, 'This booking can no longer be cancelled.')
                c.execute("UPDATE clinic_bookings SET status='cancelled',updated_at=? WHERE id=?", (now(), item_id))
                create_notice(c, item['doctor_id'], None, 'clinic_booking_update', 'A patient cancelled an appointment.')
                return {'ok': True, 'status': 'cancelled'}
            if action == 'reschedule':
                if not body or item['status'] not in ('requested', 'confirmed'):
                    err(409, 'This booking cannot be rescheduled.')
                day, minutes = clinic_date(body.visit_date), clinic_time(body.requested_time)
                clinic_doctor(c, body.doctor_id)
                available = clinic_slots(c, body.doctor_id, day, exclude_id=item_id)['slots']
                part = next((p for p,(lo,hi) in BOOKING_PARTS.items() if lo <= minutes < hi), None)
                if not part or body.requested_time not in available[part]:
                    err(409, 'That time is no longer available. Choose another time.')
                c.execute('''UPDATE clinic_bookings SET doctor_id=?,visit_date=?,preferred_slot=?,requested_time=?,
                    confirmed_time=NULL,status='requested',updated_at=? WHERE id=?''',
                    (body.doctor_id, day.isoformat(), part, body.requested_time, now(), item_id))
                create_notice(c, body.doctor_id, None, 'clinic_booking', 'A rescheduled appointment request is waiting for review.')
                return {'ok': True, 'status': 'requested'}
        err(404, 'Unsupported booking action.')
    if user['role'] == 'doctor' and action == 'doctor-cancel':
        approved(user)
        with db() as c:
            item = c.execute('SELECT * FROM clinic_bookings WHERE id=? AND doctor_id=?', (item_id, user['id'])).fetchone()
            if not item:
                err(404, 'The booking was not found.')
            if item['status'] != 'confirmed':
                err(409, 'Only confirmed bookings can be cancelled.')
            c.execute("UPDATE clinic_bookings SET status='cancelled',updated_at=? WHERE id=?", (now(), item_id))
            if item['patient_id']:
                create_notice(c, item['patient_id'], None, 'clinic_booking_update', 'Your dentist cancelled the appointment.')
        return {'ok': True, 'status': 'cancelled'}
    err(403, 'You cannot perform this booking action.')

init_db()
