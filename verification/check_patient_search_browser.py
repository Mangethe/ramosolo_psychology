"""Verify the deployed Flask asset and patient search behavior with synthetic records."""
import argparse
import threading
import time
from datetime import timedelta

from check_auth_expiry_browser import PASSWORD, authenticate, synthetic_app

from cryptography.fernet import Fernet
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

import multi_factor
from extensions import db
from models import Institution, Patient, User

PATIENTS = '/med/patients'
SEARCH = PATIENTS + '/search'
SCRIPT = '/static/js/patient-search.js'


def seed_patients(app):
    with app.app_context():
        institution = Institution.query.one()
        doctor = User.query.one()
        colleague = User(name='Synthetic colleague', email='colleague@example.test')
        colleague.set_password(PASSWORD)
        foreign = Institution(name='Synthetic separate institution', kind='medical')
        db.session.add_all((colleague, foreign))
        db.session.flush()
        db.session.add_all(
            Patient(name=f'Synthetic batch {number:02}', doctor_id=doctor.id, institution_id=institution.id)
            for number in range(1, 27)
        )
        db.session.add_all((
            Patient(name='Synthetic batch unassigned', doctor_id=colleague.id, institution_id=institution.id),
            Patient(name='Synthetic batch other institution', doctor_id=colleague.id, institution_id=foreign.id),
            Patient(name='Synthetic older result', doctor_id=doctor.id, institution_id=institution.id),
        ))
        db.session.commit()


def verify_search(context, origin):
    page = context.new_page()
    # Keep one real Flask response pending even after the app aborts, to exercise
    # the sequence guard independently of Chromium's cancellation behavior.
    page.add_init_script("""(() => {
      const fetch = window.fetch.bind(window);
      window.fetch = (url, options = {}) => {
        if (options.body instanceof FormData && options.body.get('q') === 'older') {
          return fetch(url, {...options, signal: undefined});
        }
        return fetch(url, options);
      };
    })()""")
    delayed = []

    def handle_search(route):
        if 'older' in route.request.post_data:
            delayed.append((route, route.fetch()))
        else:
            route.continue_()

    page.route('**' + SEARCH, handle_search)
    with page.expect_response('**' + SCRIPT) as script:
        page.goto(origin + PATIENTS, wait_until='commit')
    assert script.value.ok and script.value.headers['content-type'].startswith('text/javascript')
    search = page.get_by_role('textbox', name='Search patients')
    results = page.locator('#patient-search-results')
    expect(search).to_be_visible()
    search.press_sequentially('older')
    expect(page.locator('#patient-search-status')).to_have_text('Searching patients…')
    with page.expect_request(lambda request: request.url.endswith(SEARCH)):
        search.fill('batch')
    assert len(delayed) == 1
    older_route, older_response = delayed.pop()
    assert 'Synthetic older result' in older_response.text()
    with page.expect_response(lambda response: response.url.endswith(SEARCH) and
                              'older' in response.request.post_data):
        older_route.fulfill(response=older_response)
    expect(results.locator('a.patient-link')).to_have_count(25)
    expect(results).to_contain_text('Synthetic batch 01')
    expect(results).not_to_contain_text('Synthetic older result')
    expect(results).not_to_contain_text('Synthetic batch unassigned')
    expect(results).not_to_contain_text('Synthetic batch other institution')
    expect(page.locator('#patient-search-status')).to_have_text('Patient results updated.')

    results.get_by_role('button', name='Next').click()
    expect(results).to_contain_text('Synthetic batch 26')
    expect(results).to_contain_text('Page 2 of 2')
    expect(results.get_by_role('button', name='Previous')).to_be_focused()
    results.get_by_role('button', name='Previous').click()
    expect(results).to_contain_text('Page 1 of 2')
    expect(results.get_by_role('button', name='Next')).to_be_focused()
    assert page.url == origin + PATIENTS
    print('Typing, stale response, institution and assignment scope, pagination passed', flush=True)
    page.unroute_all(behavior='wait')
    page.close()


def verify_fallbacks(browser, origin, storage):
    with browser.new_context(storage_state=storage) as fallback:
        page = fallback.new_page()
        page.route('**' + SCRIPT, lambda route: route.abort())
        page.goto(origin + PATIENTS, wait_until='commit')
        page.get_by_role('textbox', name='Search patients').fill('Synthetic batch 26')
        page.get_by_role('button', name='Search', exact=True).click()
        expect(page).to_have_url(origin + SEARCH)
        expect(page.locator('#patient-search-results a.patient-link')).to_have_count(1)
        expect(page.locator('#patient-search-results')).to_contain_text('Synthetic batch 26')

    with browser.new_context(java_script_enabled=False, storage_state=storage) as no_scripts:
        page = no_scripts.new_page()
        page.goto(origin + PATIENTS, wait_until='commit')
        expect(page.get_by_role('heading', name='JavaScript is required for private portal pages')).to_be_visible()
        expect(page.locator('#patient-search-form')).not_to_be_visible()
        expect(page.get_by_text('Synthetic batch 01', exact=False)).not_to_be_visible()
        assert no_scripts.request.post(origin + '/auth/logout', form={}).status == 400
        assert no_scripts.request.get(origin + '/auth/session-status').status == 200
        page.get_by_role('button', name='Sign out').click()
        assert no_scripts.request.get(origin + '/auth/session-status').status == 401


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', required=True)
    args = parser.parse_args()
    app, seed, clinical_path = synthetic_app(Fernet.generate_key())
    app.config['AUTH_IDLE_TIMEOUT'] = timedelta(minutes=3)
    seed_patients(app)
    original_clock = multi_factor.clock
    now = int(time.time())
    multi_factor.clock = lambda: now
    server = make_server('127.0.0.1', 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=args.browser,
                args=['--disable-background-networking'])
            with browser.new_context() as context:
                authenticate(context, origin, seed, now, clinical_path)
                verify_search(context, origin)
                verify_fallbacks(browser, origin, context.storage_state())
            browser.close()
    finally:
        multi_factor.clock = original_clock
        server.shutdown()
    print('Flask asset, typing, stale responses, scope, pagination and both fallbacks verified')


if __name__ == '__main__':
    main()
