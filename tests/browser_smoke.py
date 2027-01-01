"""Exercise a fresh demo in Chromium. Run from the repository root."""
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time

import uvicorn
from playwright.sync_api import sync_playwright

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from network_dashboard.__main__ import configuration, initialize
from network_dashboard.demo import SampleHome
from network_dashboard.web import create_app

with tempfile.TemporaryDirectory() as folder, socket.socket() as sock:
    sock.bind(("127.0.0.1",0))
    base = f'http://127.0.0.1:{sock.getsockname()[1]}'
    root = Path(folder)
    initialize(root, "sample-home-only")
    app = create_app(configuration(root,base),SampleHome(root))
    server = uvicorn.Server(uvicorn.Config(app,access_log=False))
    thread = threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(.05)
        else:
            raise RuntimeError("Demo unavailable")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=os.getenv('TEST_CHANNEL'))
            page = browser.new_page(viewport={'width': 1320, 'height': 980})
            page.set_default_timeout(5000)
            errors = []
            page.on('response', lambda r: errors.append(f"{r.status} {r.url}") if r.status>=400 and '/api/auth/session' not in r.url and '/favicon.ico' not in r.url else None)
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.on('console', lambda m: print(m.text[:180]) if m.type=='error' else None)
            page.goto(base)
            page.fill('#password','sample-home-only')
            page.click('button[type=submit]')
            page.wait_for_selector('.pump-graph')
            assert page.locator('#mode').inner_text() == 'Demo · Sample data'
            assert page.locator('.room').count() == 3
            assert page.locator('.estimated-curve').count() == 2
            if '--screenshot' in sys.argv:
                page.screenshot(path='docs/dashboard.png', full_page=True)
            curve = page.locator('.pump-graph').first
            curve.focus()
            page.keyboard.press('ArrowRight')
            page.keyboard.press('Enter')
            before = curve.locator('.estimated-curve').get_attribute('d')
            page.locator('.preview input').first.fill('7')
            assert curve.locator('.estimated-curve').get_attribute('d') != before
            assert curve.locator('.curve-pin').count() > 0
            page.locator('.room button').first.click()
            page.wait_for_selector('#history-chart svg')
            box = page.locator('#history-controls input[type=checkbox]')
            assert not box.is_checked()
            box.check()
            page.wait_for_selector('.history-outside-axis')
            page.click('#history-close')
            page.set_viewport_size({'width':390,'height':844})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.click('a[href="#agents"]')
            page.click('a[href="/agent-permissions"]')
            page.wait_for_selector('#permission-summary')
            page.fill('#agent-name','Sample Reader')
            assert not page.locator('#agent-name').evaluate("e => e.validity.valid")
            page.fill('#agent-name','Sample-Reader')
            page.locator('label[for=quick-read-all]').click()
            page.click('#save')
            page.wait_for_selector('#issued')
            assert page.locator('#issued-token').evaluate("e => e.value.length >= 32")
            page.goto(base+'/#agents')
            page.get_by_text('Sample-Reader').wait_for()
            page.goto(base+'/api-docs')
            page.wait_for_selector('#operations section')
            page.goto(base+'/approvals')
            page.wait_for_load_state('networkidle')
            browser.close()
            assert not errors, errors
            print("Browser smoke passed")
    finally:
        server.should_exit = True
        thread.join(timeout=10)
