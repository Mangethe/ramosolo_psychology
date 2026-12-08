(() => {
  const form = document.getElementById('patient-search-form');
  const input = document.getElementById('q');
  const region = document.getElementById('patient-search-results');
  const status = document.getElementById('patient-search-status');
  if (!form || !input || !region || !status || !window.fetch || !window.AbortController) return;

  let timer = null;
  let controller = null;
  let sequence = 0;
  const announce = message => { status.textContent = message; };
  async function search(page = 1) {
    window.clearTimeout(timer);
    const requestId = ++sequence;
    const activeElement = document.activeElement;
    const paginationAction = activeElement && activeElement.closest('.patient-page-form')
      ? activeElement.textContent.trim() : null;
    if (controller) controller.abort();
    controller = new AbortController();
    const body = new FormData(form);
    body.set('q', input.value.trim());
    body.set('page', String(page));
    region.setAttribute('aria-busy', 'true');
    announce('Searching patients…');
    try {
      const response = await fetch(form.action, {
        method: 'POST', body, credentials: 'same-origin', signal: controller.signal,
        headers: { 'X-Requested-With': 'XMLHttpRequest' }
      });
      if (!response.ok || response.redirected) throw new Error('Search unavailable');
      const html = await response.text();
      if (requestId !== sequence) return;
      region.innerHTML = html;
      if (paginationAction) {
        const buttons = Array.from(region.querySelectorAll('.patient-page-form button'));
        const button = buttons.find(item => item.textContent.trim() === paginationAction) || buttons[0];
        if (button) button.focus();
        else {
          region.tabIndex = -1;
          region.focus();
        }
      }
      announce(region.querySelector('.empty') ? 'No matching patients.' : 'Patient results updated.');
    } catch (error) {
      if (error.name !== 'AbortError' && requestId === sequence) announce('Search failed. Submit the form to try again.');
    } finally {
      if (requestId === sequence) region.setAttribute('aria-busy', 'false');
    }
  }
  form.addEventListener('submit', event => { event.preventDefault(); search(1); });
  input.addEventListener('input', () => {
    ++sequence;
    if (controller) controller.abort();
    window.clearTimeout(timer);
    timer = window.setTimeout(() => search(1), 300);
  });
  region.addEventListener('submit', event => {
    const pageForm = event.target.closest('.patient-page-form');
    if (!pageForm) return;
    event.preventDefault();
    search(Number(new FormData(pageForm).get('page')) || 1);
  });
})();
