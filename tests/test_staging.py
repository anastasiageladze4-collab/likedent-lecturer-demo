"""Staging refuses new accounts; the access gate works when configured and can be switched off."""
import os
import subprocess
import sys
from pathlib import Path


def test_staging_gate_and_disabled_account_creation(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    env.update({
        'LIKEDENT_STAGING_DEMO': '1',
        'LIKEDENT_DEMO_GATE_USER': 'fake-gate-user',
        'LIKEDENT_DEMO_GATE_PASSWORD': 'fake-gate-password',
        'LIKEDENT_DATA_DIR': str(tmp_path),
        'LIKEDENT_ALLOWED_HOSTS': '*.onrender.com,localhost,127.0.0.1,testserver',
    })
    script = '''
from fastapi.testclient import TestClient
from backend.app import app
c = TestClient(app, base_url='https://likedent-staging-demo.onrender.com')
assert c.get('/healthz').status_code == 200
assert c.get('/').status_code == 401
assert c.get('/', headers={'Authorization':'Basic invalid!'}).status_code == 401
auth = ('fake-gate-user', 'fake-gate-password')
assert c.get('/', auth=auth).status_code == 200
cfg = c.get('/api/config', auth=auth).json()
assert cfg['environment'] == 'staging-demo'
assert cfg['signup_enabled'] is False
assert cfg['password_recovery_available'] is False
signup = c.post('/api/register', auth=auth, json={'full_name':'Fake Patient',
    'email':'fake@example.org','phone':'5550001234','password':'FakePassword123',
    'account_type':'patient','consent':True})
assert signup.status_code == 403
assert c.post('/api/password-reset/request', auth=auth,
    json={'email':'fake@example.org'}).status_code == 503
'''
    result = subprocess.run([sys.executable, '-c', script], cwd=root, env=env,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr or result.stdout


def test_staging_without_gate_opens_directly(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith('LIKEDENT_DEMO_GATE_')}
    env.update({'LIKEDENT_STAGING_DEMO': '1', 'LIKEDENT_DATA_DIR': str(tmp_path),
                'LIKEDENT_ALLOWED_HOSTS': '*.onrender.com,testserver'})
    script = '''
from fastapi.testclient import TestClient
from backend.app import app
c = TestClient(app, base_url='https://likedent-staging-demo.onrender.com')
assert c.get('/').status_code == 200
cfg = c.get('/api/config').json()
assert cfg['environment'] == 'staging-demo' and cfg['signup_enabled'] is False
'''
    result = subprocess.run([sys.executable, '-c', script], cwd=root, env=env,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr or result.stdout
