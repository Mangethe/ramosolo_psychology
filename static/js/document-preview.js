const previewDialog = document.querySelector('.pdf-modal');
if (previewDialog && typeof previewDialog.showModal === 'function') {
  const frame = previewDialog.querySelector('iframe');
  let opener;
  for (const link of document.querySelectorAll('a[data-pdf]')) {
    link.setAttribute('aria-haspopup', 'dialog');
    link.addEventListener('click', event => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      opener = link;
      previewDialog.querySelector('h2').textContent = link.dataset.title;
      previewDialog.querySelector('a').href = link.href;
      frame.src = link.dataset.pdf;
      previewDialog.showModal();
    });
  }
  previewDialog.querySelector('button').addEventListener('click', () => previewDialog.close());
  function clearPreview() {
    frame.removeAttribute('src');
    previewDialog.querySelector('a').removeAttribute('href');
    previewDialog.querySelector('h2').textContent = 'PDF preview';
    if (previewDialog.open) previewDialog.close();
    opener?.focus({preventScroll: true});
    opener = null;
  }
  previewDialog.addEventListener('close', clearPreview);
  document.addEventListener('portal-session-ended', clearPreview);
  window.addEventListener('pagehide', clearPreview);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearPreview();
  });
}
