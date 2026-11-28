"""Local-only UI signup and verification using synthetic accounts."""
import hashlib
import os
import sqlite3
from uuid import uuid4

from playwright.sync_api import sync_playwright

DB = os.path.abspath('data-test/likedent.sqlite3')
URL = 'http://127.0.0.1:8879/'
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'

def local_code(email):
    with sqlite3.connect(DB) as db:
        expected = db.execute('SELECT v.code_hash FROM verification v JOIN users u ON u.id=v.user_id WHERE u.email=?', (email,)).fetchone()[0]
    for number in range(1_000_000):
        code = f'{number:06d}'
        if hashlib.sha256(code.encode()).hexdigest() == expected:
            return code
    raise AssertionError('Synthetic verification code not found')

with sync_playwright() as p:
    browser=p.chromium.launch(headless=True,executable_path=CHROME)
    for role in ('patient','doctor'):
        email=f'signup-{role}-{uuid4().hex[:8]}@example.org'
        page=browser.new_page()
        errors=[]
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(URL,wait_until='domcontentloaded')
        page.locator('#ld81-header-register').click()
        page.locator('#ld98-account-type').select_option(role)
        form=page.locator('#ld75-register-form')
        form.locator('[name="full_name"]').fill('Fake Signup User')
        form.locator('[name="email"]').fill(email)
        form.locator('[name="phone"]').fill('5550001234')
        form.locator('[name="password"]').fill('Fake-Password-12345')
        form.locator('[name="consent"]').check()
        page.locator('#ld75-register-submit').click()
        page.locator('#ld75-code').wait_for(state='visible',timeout=10000)
        page.locator('#ld75-code').fill(local_code(email))
        page.locator('#ld75-verify-submit').click()
        page.wait_for_function("document.querySelector('#nav')?.dataset.ldRole !== 'guest'",timeout=10000)
        actual=page.locator('#nav').get_attribute('data-ld-role')
        assert actual == role,(role,actual)
        assert not errors,errors
        print('signup_verified',role,'nav',actual,'errors',len(errors))
        page.close()
    browser.close()
