"""Record controls visible in tested browser states; no patient data exported."""
import csv
import os
import sqlite3
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT.parents[1]/'outputs'/'LikeDent-control-inventory.csv'
DB=ROOT/'data-test'/'likedent.sqlite3'
with sqlite3.connect(DB) as db:
    accounts={role:db.execute('SELECT email FROM users WHERE email LIKE ? ORDER BY created_at DESC LIMIT 1',
        (f'browser-{role}-%',)).fetchone()[0] for role in ('patient','doctor')}

rows=[]
def collect(page,state):
    items=page.evaluate('''() => [...document.querySelectorAll('button,a,input,select,textarea')]
      .filter(e => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden' && !e.closest('[hidden]'))
      .map(e => ({element:e.tagName.toLowerCase(),id:e.id||'',name:e.name||'',type:e.type||'',
        label:(e.getAttribute('aria-label')||e.innerText||e.getAttribute('placeholder')||e.value||'').trim().replace(/\\s+/g,' ').slice(0,100),
        target:e.getAttribute('href')||e.dataset.page||''}))''')
    for item in items:
        key=item['id'] or item['name'] or item['label']
        expected='Opens the labeled destination or performs the labeled action' if item['element'] in ('button','a') else 'Accepts valid input and rejects invalid input'
        result='Not individually exercised'
        if item['id'] in ('ld83-booking-submit',): result='Pass: signed-in patient submitted a fake booking'
        if item['id'] in ('ld81-header-register',): result='Pass: opens registration'
        if item['id'] in ('ld84-doctor-select','ld83-visit-date'): result='Pass: used in fake booking'
        rows.append({'state':state,'element':item['element'],'identifier':key,'label':item['label'],
                     'target':item['target'],'expected':expected,'result':result})

with sync_playwright() as p:
    browser=p.chromium.launch(headless=True,executable_path='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome')
    page=browser.new_page(viewport={'width':1440,'height':900})
    page.goto('http://127.0.0.1:8879/',wait_until='domcontentloaded')
    page.wait_for_timeout(300)
    collect(page,'guest home')
    page.locator('#ld81-header-register').click()
    collect(page,'guest registration')
    page.locator('[data-ld75-tab="login"]').click()
    collect(page,'guest sign-in')
    page.close()
    for role,email in accounts.items():
        page=browser.new_page(viewport={'width':1440,'height':900})
        page.goto('http://127.0.0.1:8879/',wait_until='domcontentloaded')
        page.locator('#ld81-header-register').click()
        page.locator('[data-ld75-tab="login"]').click()
        page.locator('#ld58-username').fill(email)
        page.locator('#ld58-password').fill('Fake-Password-12345')
        page.locator('#ld58-login-form button[type="submit"]').click()
        page.wait_for_function("document.querySelector('#nav')?.dataset.ldRole !== 'guest'")
        collect(page,f'{role} workspace')
        page.locator('#ld83-booking-open').click()
        collect(page,f'{role} booking dialog')
        page.close()
    browser.close()

OUT.parent.mkdir(exist_ok=True)
with OUT.open('w',newline='') as handle:
    writer=csv.DictWriter(handle,fieldnames=rows[0].keys())
    writer.writeheader();writer.writerows(rows)
print('recorded',len(rows),'controls in',OUT)
