"""Browser role and booking smoke flow, using generated local test accounts."""
import contextlib
import io
import os
import re
from datetime import date, timedelta
from uuid import uuid4

from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

os.environ['LIKEDENT_DATA_DIR'] = os.path.abspath('data-test')
os.environ['LIKEDENT_LOCAL_DOCTOR_SELF_ACTIVATE'] = '1'
from backend.app import app

def account(role, email):
    client = TestClient(app)
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        response = client.post('/api/register', json={
            'full_name': f'Fake {role.title()}', 'email': email, 'phone': '5550001234',
            'password': 'Fake-Password-12345', 'account_type': role, 'consent': True})
    assert response.status_code == 201, response.text
    code = re.search(r': (\d{6})', output.getvalue()).group(1)
    response = client.post('/api/verify-email', json={'email': email, 'code': code})
    assert response.status_code == 200, response.text
    return client, response.json()

run_id = uuid4().hex[:8]
doctor_email = f'browser-doctor-{run_id}@example.org'
patient_email = f'browser-patient-{run_id}@example.org'
doctor_client, doctor = account('doctor', doctor_email)
patient_client, patient = account('patient', patient_email)
doctor_id = doctor['user']['id']
assert doctor_client.put('/api/doctor/public-profile', headers={'X-LD-CSRF': doctor['csrf']},
    json={'specialty':'Test dentist','bio':'Only fake data','is_visible':True}).status_code == 200
day = date.today() + timedelta(days=7)
days = [{'weekday':i,'morning':i == day.weekday(),'afternoon':False,'evening':False} for i in range(7)]
assert doctor_client.put('/api/doctor/calendar/weekly', headers={'X-LD-CSRF': doctor['csrf']},
    json={'days':days}).status_code == 200

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True, executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    for role, email in [('patient',patient_email),('doctor',doctor_email)]:
        page = browser.new_page(viewport={'width':1440,'height':900})
        errors=[]
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto('http://127.0.0.1:8879/', wait_until='domcontentloaded')
        page.locator('#ld81-header-register').click()
        page.locator('[data-ld75-tab="login"]').click()
        page.locator('#ld58-username').fill(email)
        page.locator('#ld58-password').fill('Fake-Password-12345')
        page.locator('#ld58-login-form button[type="submit"]').click()
        page.wait_for_function("document.querySelector('#nav')?.dataset.ldRole !== 'guest'", timeout=10000)
        nav=page.locator('#nav')
        print(role,'nav',nav.get_attribute('data-ld-role'),
              'patient_link',nav.locator('[data-page="patient"]').is_visible(),
              'doctor_link',nav.locator('[data-page="doctor"]').is_visible(),
              'page_errors',errors[:3])
        if role == 'patient':
            page.locator('#ld83-booking-open').click()
            page.locator('#ld84-doctor-select option[value="'+doctor_id+'"]').wait_for(state='attached')
            page.locator('#ld84-doctor-select').select_option(doctor_id)
            page.locator('#ld83-visit-date').fill(day.isoformat())
            page.locator('#ld83-visit-date').dispatch_event('change')
            page.locator('input[name="preferred_slot"][value="morning"]').check()
            page.locator('input[name="requested_time"]').first.wait_for()
            page.locator('input[name="requested_time"]').first.check()
            form = page.locator('#ld83-booking-overlay form').first
            form.locator('[name="first_name"]').fill('Fake')
            form.locator('[name="last_name"]').fill('Patient')
            form.locator('[name="phone"]').fill('5550001234')
            form.locator('[name="email"]').fill(email)
            form.locator('[name="consent"]').check()
            page.locator('#ld83-booking-submit').click()
            page.wait_for_timeout(1000)
            booking_status=page.locator('#ld83-booking-status').inner_text()
            assert booking_status.startswith('✓ მოთხოვნა მიღებულია'),booking_status
            print('browser_booking','status',booking_status,'page_errors',errors[:3])
        page.screenshot(path=f'../browser-{role}.png',full_page=False)
        page.close()
    browser.close()
