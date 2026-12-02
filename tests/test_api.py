"""Only generated synthetic data is used in these tests."""
import contextlib
import io
import os
import re
import sqlite3
import sys
from pathlib import Path
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

@pytest.fixture
def env(tmp_path,monkeypatch):
    monkeypatch.setenv('LIKEDENT_DATA_DIR',str(tmp_path))
    monkeypatch.setenv('LIKEDENT_DOCTOR_EMAIL','doctor@example.com')
    monkeypatch.setenv('LIKEDENT_LOCAL_DOCTOR_SELF_ACTIVATE','1')
    import backend.app as module
    monkeypatch.setattr(module,'DATA',tmp_path)
    monkeypatch.setattr(module,'DB_FILE',tmp_path/'likedent.sqlite3')
    monkeypatch.setattr(module,'UPLOADS',tmp_path/'private_uploads')
    # Optional: LIKEDENT_TEST_DATABASE_URL runs the suite on a THROWAWAY Postgres. Each test wipes it.
    pg_url=os.environ.get('LIKEDENT_TEST_DATABASE_URL','')
    if 'supabase' in pg_url:pytest.fail('Refusing to wipe a Supabase database in tests; use a local throwaway Postgres.')
    monkeypatch.setattr(module,'DATABASE_URL',pg_url)
    if pg_url:
        with module.db() as d:d.executescript('DROP SCHEMA public CASCADE; CREATE SCHEMA public;')
    module.init_db()
    # TestClient retains cookies across requests.
    return module,TestClient(module.app)

def register(module,client,email,kind='patient'):
    capture=io.StringIO()
    with contextlib.redirect_stdout(capture):
        res=client.post('/api/register',json={'full_name':'Test Account','email':email,'phone':'+995 555000000','password':'A-safe-test-password-123','account_type':kind,'consent':True})
    assert res.status_code==201,res.text
    code=re.search(r': (\d{6})',capture.getvalue()).group(1)
    result=client.post('/api/verify-email',json={'email':email,'code':code})
    assert result.status_code==200,result.text
    assert result.json()['user']['role']==kind
    return result.json()['csrf']

def post_auth(c,csrf,url,**kwargs):
    return c.post(url,headers={'X-LD-CSRF':csrf},**kwargs)

def register_test_doctor(module,client):
    cs=register(module,client,'doctor@example.com','doctor')
    response=client.put('/api/doctor/public-profile',headers={'X-LD-CSRF':cs},
                        json={'specialty':'Dental','bio':'Test data','is_visible':True})
    assert response.status_code==200,response.text
    assert response.json()['review_status']=='local_testing'
    assert client.get('/api/me').json()['user']['doctor_approved'] is True
    post_auth(client,cs,'/api/logout')

@pytest.mark.parametrize('endpoint',['/api/config','/'])
def test_site_starts(env,endpoint):
    _,c=env
    assert c.get(endpoint).status_code==200


def test_case_reply_notifications_and_private_access(env):
    module,c=env
    register_test_doctor(module,c)
    patient_csrf=register(module,c,'patient1@example.com')
    assert c.get('/api/notifications').json()['unread']==0
    no_csrf=c.post('/api/cases',data={'specialist_id':'mzia','question':'Synthetic inquiry'})
    assert no_csrf.status_code==403
    # A generated image container header is enough for this API's signature check.
    image=b'\x89PNG\r\n\x1a\n'+b'fictional-picture'
    response=post_auth(c,patient_csrf,'/api/cases',data={'specialist_id':'mzia','question':'Synthetic inquiry'},
        files={'photos':('synthetic.png',image,'image/png')})
    assert response.status_code==201,response.text
    case_id=response.json()['case']['id']
    assert c.get('/api/notifications').json()['unread']==0, 'patient notification must not appear on case creation'
    case=c.get('/api/cases').json()['cases'][0]
    assert case['id']==case_id and case['attachments'][0]['kind']=='photo'
    asset=case['attachments'][0]
    assert c.get(f'/api/cases/{case_id}/assets/{asset["id"]}').content==image
    assert c.get(f'/api/cases/{case_id}/replies').json()['replies']==[]
    post_auth(c,patient_csrf,'/api/logout')
    dr=c.post('/api/login',json={'username':'doctor@example.com','password':'A-safe-test-password-123'})
    assert dr.status_code==200
    doctor_csrf=dr.json()['csrf']
    assert c.get('/api/notifications').json()['unread']==1, 'only assigned doctor sees new case notification'
    assert c.get('/api/cases').json()['cases'][0]['id']==case_id
    video=b'\x1a\x45\xdf\xa3'+b'fictional-webm-video'
    r=post_auth(c,doctor_csrf,f'/api/cases/{case_id}/reply',files={'response_video':('reply.webm',video,'video/webm')})
    assert r.status_code==201,r.text
    assert len(c.get(f'/api/cases/{case_id}/replies').json()['replies'])==1
    msg=post_auth(c,doctor_csrf,f'/api/cases/{case_id}/messages',json={'body':'Synthetic answer text'})
    assert msg.status_code==201,msg.text
    post_auth(c,doctor_csrf,'/api/logout')
    pt=c.post('/api/login',json={'username':'patient1@example.com','password':'A-safe-test-password-123'})
    patient_csrf=pt.json()['csrf']
    notices=c.get('/api/notifications').json()
    assert notices['unread']==2
    assert set(x['kind'] for x in notices['notifications'])=={'reply_ready','case_message'}
    assert c.get(f'/api/cases/{case_id}/reply').content==video
    history=c.get(f'/api/cases/{case_id}/messages').json()['messages']
    assert history[0]['body']=='Synthetic answer text'
    assert post_auth(c,patient_csrf,f'/api/notifications/{notices["notifications"][0]["id"]}/read').status_code==200
    assert c.get('/api/notifications').json()['unread']==1
    assert post_auth(c,patient_csrf,'/api/notifications/read-all').status_code==200
    assert c.get('/api/notifications').json()['unread']==0
    post_auth(c,patient_csrf,'/api/logout')
    register(module,c,'patient2@example.com')
    assert c.get('/api/cases').json()['cases']==[]
    assert c.get(f'/api/cases/{case_id}').status_code==403
    assert c.get(f'/api/cases/{case_id}/assets/{asset["id"]}').status_code==403
    assert c.get(f'/api/cases/{case_id}/messages').status_code==403


def test_invalid_photo_and_wrong_verification_attempts(env):
    module,c=env
    # Test security: registration verification attempts are counted and eventually locked.
    capture=io.StringIO()
    with contextlib.redirect_stdout(capture):
        r=c.post('/api/register',json={'full_name':'Another Tester','email':'unverified@example.com','phone':'555123456','password':'A-safe-test-password-123','account_type':'patient','consent':True})
    assert r.status_code==201
    for _ in range(5):
        assert c.post('/api/verify-email',json={'email':'unverified@example.com','code':'999999'}).status_code==400
    with module.db() as d:
        row=d.execute('SELECT failed FROM verification').fetchone()
        assert row['failed']==5
    assert c.post('/api/login',json={'username':'unverified@example.com','password':'A-safe-test-password-123'}).status_code==401


def test_two_role_security_no_admin_frontend_routes(env):
    module,c=env
    assert c.get('/api/admin/doctor-profiles').status_code==404
    with module.db() as d:
        d.execute('INSERT INTO users(id,username,full_name,email,phone,password_hash,role,email_verified,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
                  (module.uid(),'oldadmin@example.com','Legacy Admin','oldadmin@example.com','N/A',module.ph.hash('Legacy-password-12345'),'admin',1,module.now()))
    attempt=c.post('/api/login',json={'username':'oldadmin@example.com','password':'Legacy-password-12345'})
    assert attempt.status_code==401
    assert c.get('/api/me').json()['user'] is None


def test_doctor_requires_external_verification_outside_local_test(env,monkeypatch):
    module,c=env
    monkeypatch.delenv('LIKEDENT_LOCAL_DOCTOR_SELF_ACTIVATE',raising=False)
    code=io.StringIO()
    with contextlib.redirect_stdout(code):
        registered=c.post('/api/register',json={'full_name':'Another Doctor','email':'unapproved@example.com',
              'phone':'555000000','password':'A-safe-test-password-123','account_type':'doctor','consent':True})
    assert registered.status_code==201
    otp=re.search(r': (\d{6})',code.getvalue()).group(1)
    verified=c.post('/api/verify-email',json={'email':'unapproved@example.com','code':otp})
    assert verified.status_code==200
    assert verified.json()['user']['doctor_approved'] is False
    assert c.get('/api/cases').status_code==403


def test_patient_password_recovery_revokes_sessions_and_keeps_old_account(env, monkeypatch):
    module,c=env
    monkeypatch.setenv('LIKEDENT_LOCAL_PASSWORD_RESET','1')
    old_csrf=register(module,c,'recovery-patient@example.com')
    old_me=c.get('/api/me')
    assert old_me.json()['user']['role']=='patient'
    log=io.StringIO()
    with contextlib.redirect_stdout(log):
        requested=c.post('/api/password-reset/request',json={'email':'recovery-patient@example.com'})
    assert requested.status_code==200
    assert 'recovery-patient@example.com' not in requested.text
    code=re.search(r': (\d{6})',log.getvalue()).group(1)
    with module.db() as d:
        row=d.execute('SELECT code_hash FROM password_resets').fetchone()
        assert row and row['code_hash'] != code
    wrong=c.post('/api/password-reset/confirm',json={'email':'recovery-patient@example.com',
        'code':'999999' if code!='999999' else '888888','new_password':'Changed-New-Password-987'})
    assert wrong.status_code==400
    success=c.post('/api/password-reset/confirm',json={'email':'recovery-patient@example.com',
        'code':code,'new_password':'Changed-New-Password-987'})
    assert success.status_code==200,success.text
    assert c.get('/api/me').json()['user'] is None, 'all sessions revoked after reset'
    assert c.post('/api/login',json={'username':'recovery-patient@example.com','password':'A-safe-test-password-123'}).status_code==401
    assert c.post('/api/password-reset/confirm',json={'email':'recovery-patient@example.com',
        'code':code,'new_password':'Another-New-Password-987'}).status_code==400
    new_login=c.post('/api/login',json={'username':'recovery-patient@example.com','password':'Changed-New-Password-987'})
    assert new_login.status_code==200
    assert new_login.json()['user']['role']=='patient'


def test_doctor_recovery_and_rate_limit_no_enumeration(env,monkeypatch):
    module,c=env
    monkeypatch.setenv('LIKEDENT_LOCAL_PASSWORD_RESET','1')
    doctor_csrf=register(module,c,'recovery-doctor@example.com','doctor')
    c.post('/api/logout',headers={'X-LD-CSRF':doctor_csrf})
    # Account enumeration is avoided: an unknown email receives the same response.
    absent=c.post('/api/password-reset/request',json={'email':'unknown@example.com'})
    known_log=io.StringIO()
    with contextlib.redirect_stdout(known_log):
        known=c.post('/api/password-reset/request',json={'email':'recovery-doctor@example.com'})
    assert absent.status_code==known.status_code==200
    assert absent.json()==known.json()
    otp=re.search(r': (\d{6})',known_log.getvalue()).group(1)
    # One request per minute, including for an existing account.
    repeated_log=io.StringIO()
    with contextlib.redirect_stdout(repeated_log):
        repeated=c.post('/api/password-reset/request',json={'email':'recovery-doctor@example.com'})
    assert repeated.json()==known.json()
    assert repeated_log.getvalue()==''
    with module.db() as d:
        reset=d.execute('SELECT COUNT(*) AS n FROM password_resets').fetchone()
        assert reset['n']==1
    assert c.post('/api/password-reset/confirm',json={'email':'recovery-doctor@example.com','code':otp,
        'new_password':'Doctor-New-Password-987'}).status_code==200
    result=c.post('/api/login',json={'username':'recovery-doctor@example.com','password':'Doctor-New-Password-987'})
    assert result.status_code==200
    assert result.json()['user']['role']=='doctor'


def test_password_reset_expiration_and_five_attempt_limit(env,monkeypatch):
    module,c=env
    monkeypatch.setenv('LIKEDENT_LOCAL_PASSWORD_RESET','1')
    csrf=register(module,c,'lockout@example.com')
    captured=io.StringIO()
    with contextlib.redirect_stdout(captured):
        response=c.post('/api/password-reset/request',json={'email':'lockout@example.com'})
    assert response.status_code==200
    otp=re.search(r': (\d{6})',captured.getvalue()).group(1)
    for _ in range(5):
        bad=c.post('/api/password-reset/confirm',json={'email':'lockout@example.com',
            'code':'111111' if otp!='111111' else '222222','new_password':'My-New-Password-000'})
        assert bad.status_code==400
    good=c.post('/api/password-reset/confirm',json={'email':'lockout@example.com',
            'code':otp,'new_password':'My-New-Password-000'})
    assert good.status_code==400
    with module.db() as d:
        d.execute('UPDATE password_resets SET failed=0, expires=?',(module.now()-1,))
    expired=c.post('/api/password-reset/confirm',json={'email':'lockout@example.com',
            'code':otp,'new_password':'My-New-Password-000'})
    assert expired.status_code==400
    # Original password still works if no reset succeeded.
    login=c.post('/api/login',json={'username':'lockout@example.com','password':'A-safe-test-password-123'})
    assert login.status_code==200


def test_password_reset_requires_delivery_configuration(env,monkeypatch):
    module,c=env
    monkeypatch.delenv('LIKEDENT_LOCAL_PASSWORD_RESET',raising=False)
    monkeypatch.delenv('LIKEDENT_SMTP_HOST',raising=False)
    monkeypatch.delenv('LIKEDENT_SMTP_FROM',raising=False)
    assert c.get('/api/config').json()['password_recovery_available'] is False
    req=c.post('/api/password-reset/request',json={'email':'unknown@example.com'})
    assert req.status_code==503


def test_booking_csrf_calendar_and_account_isolation(env):
    module,patient=env
    doctor=TestClient(module.app)
    other=TestClient(module.app)
    doctor_csrf=register(module,doctor,'calendar-doctor@example.com','doctor')
    doctor_id=doctor.get('/api/me').json()['user']['id']
    assert doctor.put('/api/doctor/public-profile',headers={'X-LD-CSRF':doctor_csrf},
        json={'specialty':'Test dentistry','bio':'Synthetic profile','is_visible':True}).status_code==200
    patient_csrf=register(module,patient,'calendar-patient@example.com')
    other_csrf=register(module,other,'calendar-other@example.com')
    assert patient.get('/api/doctor/calendar').status_code==403
    day=date.today()+timedelta(days=7)
    schedule={'days':[{'weekday':i,'morning':i==day.weekday(),'afternoon':False,'evening':False}
                      for i in range(7)]}
    assert doctor.put('/api/doctor/calendar/weekly',headers={'X-LD-CSRF':doctor_csrf},json=schedule).status_code==200
    available=patient.get('/api/clinic/availability',params={'doctor_id':doctor_id,'visit_date':day.isoformat()})
    assert available.status_code==200
    slot=available.json()['slots']['morning'][0]
    booking={'first_name':'Fake','last_name':'Patient','phone':'5550001234',
             'email':'calendar-patient@example.com','doctor_id':doctor_id,'visit_date':day.isoformat(),
             'preferred_slot':'morning','requested_time':slot,'consent':True}
    assert patient.post('/api/clinic-bookings',json=booking).status_code==403
    assert patient.post('/api/clinic-bookings',headers={'X-LD-CSRF':'wrong'},json=booking).status_code==403
    created=patient.post('/api/clinic-bookings',headers={'X-LD-CSRF':patient_csrf},json=booking)
    assert created.status_code==201,created.text
    booking_id=created.json()['booking']['id']
    assert patient.post('/api/clinic-bookings',headers={'X-LD-CSRF':patient_csrf},json=booking).status_code==409
    assert other.get('/api/clinic-bookings').json()['bookings']==[]
    assert other.post(f'/api/clinic-bookings/{booking_id}/cancel',headers={'X-LD-CSRF':other_csrf}).status_code==404
    assert doctor.patch(f'/api/clinic-bookings/{booking_id}',headers={'X-LD-CSRF':doctor_csrf},
        json={'status':'confirmed','confirmed_time':slot}).status_code==200
    assert patient.post(f'/api/clinic-bookings/{booking_id}/cancel',headers={'X-LD-CSRF':patient_csrf}).status_code==200


def test_guest_workspace_links_hidden_before_script_runs(env):
    _,client=env
    html=client.get('/').text
    assert '#nav:not([data-ld-role="patient"]) [data-page="patient"]{display:none!important}' in html
    assert '#nav:not([data-ld-role="doctor"]) [data-page="doctor"]{display:none!important}' in html


def test_upload_restrictions_and_expired_session(env):
    module,c=env
    register_test_doctor(module,c)
    csrf=register(module,c,'upload-test@example.org')
    data={'specialist_id':'mzia','question':'Synthetic test question'}
    bad=post_auth(c,csrf,'/api/cases',data=data,
        files={'photos':('bad.png',b'not-a-png','image/png')})
    assert bad.status_code==415
    wrong_type=post_auth(c,csrf,'/api/cases',data=data,
        files={'photos':('bad.txt',b'text','text/plain')})
    assert wrong_type.status_code==415
    with module.db() as db:
        db.execute('UPDATE sessions SET expires=?',(module.now()-1,))
    assert c.get('/api/profile').status_code==401
    assert post_auth(c,csrf,'/api/cases',data=data).status_code==401


def test_booking_blocks_decline_and_reschedule(env):
    module,c=env
    doctor_csrf=register(module,c,'calendar-2-doctor@example.org','doctor')
    doctor_id=c.get('/api/me').json()['user']['id']
    assert c.put('/api/doctor/public-profile',headers={'X-LD-CSRF':doctor_csrf},
        json={'specialty':'Test','bio':'Fake','is_visible':True}).status_code==200
    day=date.today()+timedelta(days=7)
    next_day=day+timedelta(days=7)
    days={'days':[{'weekday':i,'morning':i==day.weekday(),'afternoon':False,'evening':False}
                  for i in range(7)]}
    assert c.put('/api/doctor/calendar/weekly',headers={'X-LD-CSRF':doctor_csrf},json=days).status_code==200
    block=c.post('/api/doctor/calendar/blocks',headers={'X-LD-CSRF':doctor_csrf},
        json={'visit_date':day.isoformat(),'start_time':'10:00','end_time':'10:30','note':'Fake block'})
    assert block.status_code==201
    block_id=block.json()['block']['id']
    avail=c.get('/api/clinic/availability',params={'doctor_id':doctor_id,'visit_date':day.isoformat()}).json()
    assert '10:00' not in avail['slots']['morning']
    post_auth(c,doctor_csrf,'/api/logout')
    patient_csrf=register(module,c,'calendar-2-patient@example.org')
    booking={'first_name':'Fake','last_name':'Patient','phone':'5550001234',
             'email':'calendar-2-patient@example.org','doctor_id':doctor_id,
             'visit_date':day.isoformat(),'preferred_slot':'morning','requested_time':'10:00','consent':True}
    assert post_auth(c,patient_csrf,'/api/clinic-bookings',json=booking).status_code==409
    booking['requested_time']='10:30'
    created=post_auth(c,patient_csrf,'/api/clinic-bookings',json=booking)
    assert created.status_code==201
    booking_id=created.json()['booking']['id']
    rescheduled=post_auth(c,patient_csrf,f'/api/clinic-bookings/{booking_id}/reschedule',
        json={'doctor_id':doctor_id,'visit_date':next_day.isoformat(),'requested_time':'10:00'})
    assert rescheduled.status_code==200,rescheduled.text
    post_auth(c,patient_csrf,'/api/logout')
    logged=c.post('/api/login',json={'username':'calendar-2-doctor@example.org','password':'A-safe-test-password-123'})
    doctor_csrf=logged.json()['csrf']
    declined=c.patch(f'/api/clinic-bookings/{booking_id}',headers={'X-LD-CSRF':doctor_csrf},
        json={'status':'declined'})
    assert declined.status_code==200
    assert c.delete(f'/api/doctor/calendar/blocks/{block_id}',headers={'X-LD-CSRF':doctor_csrf}).status_code==200


def test_concurrent_requests_cannot_take_same_slot(env):
    module,c=env
    csrf=register(module,c,'race-doctor@example.org','doctor')
    doctor_id=c.get('/api/me').json()['user']['id']
    assert c.put('/api/doctor/public-profile',headers={'X-LD-CSRF':csrf},
        json={'specialty':'Test','bio':'Fake','is_visible':True}).status_code==200
    day=date.today()+timedelta(days=7)
    schedule={'days':[{'weekday':i,'morning':i==day.weekday(),'afternoon':False,'evening':False}
                      for i in range(7)]}
    assert c.put('/api/doctor/calendar/weekly',headers={'X-LD-CSRF':csrf},json=schedule).status_code==200
    payload={'first_name':'Fake','last_name':'Guest','phone':'5550001234',
             'email':'fake-guest@example.org','doctor_id':doctor_id,'visit_date':day.isoformat(),
             'preferred_slot':'morning','requested_time':'10:00','consent':True}
    def submit(_):
        return TestClient(module.app).post('/api/clinic-bookings',json=payload).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        codes=sorted(pool.map(submit,range(2)))
    assert codes==[201,409]
