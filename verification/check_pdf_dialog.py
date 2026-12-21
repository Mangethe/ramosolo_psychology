"""Optional local Edge check using Flask test requests and synthetic PDF bytes."""
from pathlib import Path
import sys

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / 'tests')]
from test_patient_overview_release import env, release, path, send_document, recent_document, decide, as_user
from playwright.sync_api import sync_playwright


def check(browser, width, height, expiry):
    fixture = env.__wrapped__()
    context = release.__wrapped__(next(fixture))
    root = path(context, 'documents')
    client = as_user(context, 'dr')
    assert send_document(client, root).status_code == 303
    decide(client, root, recent_document(), 'scan')
    expired = False

    def route(r):
        req = r.request
        if not req.url.startswith('http://localhost/'):
            return r.abort()
        if expired:
            return r.fulfill(status=401)
        response = client.open(req.url[len('http://localhost'):], method=req.method,
                               headers={'Accept': req.headers.get('accept', '*/*'),
                                        'Sec-Fetch-Dest': req.resource_type if not req.frame.parent_frame else 'iframe'})
        r.fulfill(status=response.status_code, body=response.data,
                  headers={k: v for k, v in response.headers.items() if k.lower() not in ('set-cookie', 'content-length')})

    page = browser.new_page(viewport=dict(width=width, height=height))
    page.route('**/*', route)
    page.goto('http://localhost'+root, wait_until='domcontentloaded')
    link = page.locator('[data-pdf]')
    link.focus()
    link.press('Enter')
    dialog = page.locator('.pdf-modal')
    dialog.wait_for()
    if width == 390:
        assert dialog.bounding_box()['height'] == height and dialog.bounding_box()['width'] == width
    page.keyboard.press('Escape')
    dialog.wait_for(state='hidden')
    assert link.evaluate('(e)=>document.activeElement===e')
    link.press('Enter')
    image = page.frame_locator('.pdf-modal iframe').locator('img')
    image.wait_for()
    page.frame_locator('.pdf-modal iframe').get_by_text('No text layer', exact=False).wait_for()
    assert image.evaluate('(e)=>e.naturalWidth > 0')
    page.evaluate("window.savedDialog = document.querySelector('.pdf-modal')")
    if expiry:
        expired = True
        page.evaluate("window.dispatchEvent(new Event('pageshow'))")
    else:
        page.evaluate("document.getElementById('session-logout').click()")
    page.wait_for_selector('html.session-screen-ended')
    assert page.evaluate("""!savedDialog.open && !savedDialog.isConnected &&
        !savedDialog.querySelector('iframe').hasAttribute('src') &&
        !savedDialog.querySelector('a').hasAttribute('href')""")
    assert len(page.frames) == 1
    page.close()
    fixture.close()


with sync_playwright() as pw:
    browser = pw.chromium.launch(channel='msedge', headless=True)
    check(browser, 1280, 850, False)
    check(browser, 390, 844, True)
    browser.close()
    print('Document modal logout and expiry checks passed.')
