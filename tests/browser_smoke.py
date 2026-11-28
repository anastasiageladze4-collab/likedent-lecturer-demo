"""Headless local browser checks using only synthetic data."""
from pathlib import Path
from playwright.sync_api import sync_playwright

URL = 'http://127.0.0.1:8879/'
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(headless=True, executable_path=CHROME)
    for width, height in [(1440, 900), (390, 844)]:
        page = browser.new_page(viewport={'width': width, 'height': height})
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(URL, wait_until='domcontentloaded', timeout=30000)
        page.wait_for_timeout(500)
        nav = page.locator('#nav')
        patient = nav.locator('[data-page="patient"]')
        doctor = nav.locator('[data-page="doctor"]')
        print(width, 'title', page.title(), 'role', nav.get_attribute('data-ld-role'),
              'patient_visible', patient.is_visible(), 'doctor_visible', doctor.is_visible(),
              'horizontal_overflow', page.evaluate('document.documentElement.scrollWidth > innerWidth'),
              'page_errors', errors[:3])
        page.screenshot(path=f'../browser-guest-{width}.png', full_page=False)
        page.close()
    browser.close()
