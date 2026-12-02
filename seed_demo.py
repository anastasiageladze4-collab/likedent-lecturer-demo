"""Create synthetic local-only demo accounts and sample content once."""
import contextlib
import io
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from backend.envfile import load_env_file

load_env_file()

os.environ['LIKEDENT_LOCAL_DOCTOR_SELF_ACTIVATE'] = '1'
os.environ['LIKEDENT_LOCAL_PASSWORD_RESET'] = '1'
from backend import app as backend

ROOT = Path(__file__).resolve().parent
PASSWORD = 'DemoOnly12345!'
DEMO_QUESTION = 'Synthetic test case: please review this drawn tooth icon.'


def restore_demo_files():
    """Re-create the seeded case's photo/video on disk when the database outlives the disk.

    On hosts with a temporary disk (Render free) the database (Supabase) keeps the rows
    but the uploaded files vanish on every restart.
    """
    with backend.db() as db:
        photos = db.execute("SELECT a.stored FROM assets a JOIN cases c ON c.id=a.case_id "
                            "WHERE c.question=? AND a.original_name='fake-tooth.png'", (DEMO_QUESTION,)).fetchall()
        videos = db.execute('SELECT r.stored FROM replies r JOIN cases c ON c.id=r.case_id WHERE c.question=?',
                            (DEMO_QUESTION,)).fetchall()
    backend.UPLOADS.mkdir(parents=True, exist_ok=True)
    restored = 0
    for rows, source in ((photos, 'fake-tooth.png'), (videos, 'fake-reply.webm')):
        for row in rows:
            target = backend.UPLOADS / row['stored']
            if not target.exists():
                target.write_bytes((ROOT / 'demo-assets' / source).read_bytes())
                restored += 1
    if restored:
        print(f'Restored {restored} demo media file(s) on this server.')


def create(role, email):
    client = TestClient(backend.app)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        registered = client.post('/api/register', json={
            'full_name': f'Fake {role.title()}', 'email': email,
            'phone': '5550001234', 'password': PASSWORD,
            'account_type': role, 'consent': True})
    assert registered.status_code == 201, registered.text
    code = re.search(r': (\d{6})', output.getvalue()).group(1)
    verified = client.post('/api/verify-email', json={'email': email, 'code': code})
    assert verified.status_code == 200, verified.text
    return client, verified.json()


def main():
    with backend.db() as db:
        existing = db.execute('SELECT COUNT(*) AS n FROM users').fetchone()['n']
    if existing:
        print('Demo data already exists; leaving it unchanged.')
        restore_demo_files()
        return

    doctor_client, doctor = create('doctor', 'demo-doctor@example.org')
    patient_client, patient = create('patient', 'demo-patient@example.org')
    create('patient', 'demo-other@example.org')
    doctor_id = doctor['user']['id']
    doctor_headers = {'X-LD-CSRF': doctor['csrf']}
    patient_headers = {'X-LD-CSRF': patient['csrf']}

    response = doctor_client.put('/api/doctor/public-profile', headers=doctor_headers,
        json={'specialty':'Synthetic test dentist', 'bio':'Local demonstration account. No real patients.', 'is_visible':True})
    assert response.status_code == 200, response.text
    response = doctor_client.put('/api/doctor/calendar/weekly', headers=doctor_headers,
        json={'days':[{'weekday':day,'morning':True,'afternoon':True,'evening':True} for day in range(7)]})
    assert response.status_code == 200, response.text
    response = patient_client.patch('/api/profile', headers=patient_headers,
        json={'full_name':'Fake Patient','phone':'5550001234','city':'Demo City','birth_date':''})
    assert response.status_code == 200, response.text

    day = (datetime.now(ZoneInfo('Asia/Tbilisi')).date() + timedelta(days=7)).isoformat()
    booking = {'first_name':'Fake','last_name':'Patient','phone':'5550001234',
               'email':'demo-patient@example.org','doctor_id':doctor_id,'visit_date':day,
               'preferred_slot':'morning','requested_time':'10:00','consent':True,
               'comment':'Synthetic demonstration booking'}
    created = patient_client.post('/api/clinic-bookings', headers=patient_headers, json=booking)
    assert created.status_code == 201, created.text
    item_id = created.json()['booking']['id']
    confirmed = doctor_client.patch(f'/api/clinic-bookings/{item_id}', headers=doctor_headers,
        json={'status':'confirmed','confirmed_time':'10:00'})
    assert confirmed.status_code == 200, confirmed.text
    booking['requested_time'] = '10:30'
    booking['comment'] = 'Synthetic pending request for lecturer review'
    pending = patient_client.post('/api/clinic-bookings', headers=patient_headers, json=booking)
    assert pending.status_code == 201, pending.text

    image = (ROOT/'demo-assets/fake-tooth.png').read_bytes()
    case = patient_client.post('/api/cases', headers=patient_headers,
        data={'specialist_id':'mzia','question':DEMO_QUESTION},
        files={'photos':('fake-tooth.png', image, 'image/png')})
    assert case.status_code == 201, case.text
    case_id = case.json()['case']['id']
    reply = doctor_client.post(f'/api/cases/{case_id}/reply', headers=doctor_headers,
        files={'response_video':('fake-reply.webm', (ROOT/'demo-assets/fake-reply.webm').read_bytes(), 'video/webm')})
    assert reply.status_code == 201, reply.text
    sent = patient_client.post(f'/api/cases/{case_id}/messages', headers=patient_headers,
        json={'body':'Synthetic patient message for the demonstration.'})
    assert sent.status_code == 201, sent.text
    sent = doctor_client.post(f'/api/cases/{case_id}/messages', headers=doctor_headers,
        json={'body':'Synthetic doctor response. This is not medical advice.'})
    assert sent.status_code == 201, sent.text

    print('Created local synthetic demo: doctor, patient, second patient, confirmed and pending bookings, case, file, video reply, messages and notifications.')


if __name__ == '__main__':
    main()
