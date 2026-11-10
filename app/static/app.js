// Small progressive enhancements. Every page also works without JavaScript.
(function () {
  // Confirm before destructive actions.
  document.querySelectorAll('form[data-confirm]').forEach(f =>
    f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));

  // Show a busy label on slow buttons.
  document.querySelectorAll('button[data-busy]').forEach(b =>
    b.form && b.form.addEventListener('submit', () => {
      setTimeout(() => { b.disabled = true; b.innerHTML = b.dataset.busy; }, 0);
    }));

  // Clickable table rows.
  document.querySelectorAll('tr[data-href]').forEach(tr =>
    tr.addEventListener('click', e => { if (!e.target.closest('a,button,input')) location.href = tr.dataset.href; }));

  // Table filter.
  document.querySelectorAll('input[data-filter]').forEach(input => {
    const rows = document.querySelectorAll(input.dataset.filter + ' tbody tr');
    input.addEventListener('input', () => {
      const q = input.value.toLowerCase();
      rows.forEach(r => { r.style.display = r.textContent.toLowerCase().includes(q) ? '' : 'none'; });
    });
  });

  // Copy to clipboard.
  document.querySelectorAll('[data-copy]').forEach(b => b.addEventListener('click', () => {
    navigator.clipboard.writeText(b.dataset.copy).then(() => {
      const old = b.textContent; b.textContent = 'Copied'; setTimeout(() => b.textContent = old, 1200);
    });
  }));

  // Reveal a saved username/password (recorded in the activity log).
  document.querySelectorAll('[data-reveal]').forEach(b => b.addEventListener('click', async () => {
    const box = document.getElementById('reveal-' + b.dataset.reveal);
    if (box.textContent) { box.textContent = ''; b.textContent = b.dataset.label || 'Show'; return; }
    const res = await fetch('/api/credentials/' + b.dataset.reveal + '/reveal', {method: 'POST'});
    if (!res.ok) { box.textContent = 'Could not load (locked?)'; return; }
    const data = await res.json();
    b.dataset.label = b.textContent;
    b.textContent = 'Hide';
    box.textContent = 'Username: ' + data.username + '\nPassword: ' + data.password;
    box.style.whiteSpace = 'pre';
    setTimeout(() => { box.textContent = ''; b.textContent = b.dataset.label; }, 30000);
  }));

  // Select-all checkbox.
  document.querySelectorAll('[data-check-all]').forEach(all => all.addEventListener('change', () =>
    document.querySelectorAll('input[name="' + all.dataset.checkAll + '"]').forEach(c => c.checked = all.checked)));

  // Live dashboard refresh.
  const dash = document.getElementById('dash');
  if (dash) {
    setInterval(async () => {
      try {
        const res = await fetch(dash.dataset.refresh);
        if (res.ok && !res.redirected) dash.innerHTML = await res.text();
      } catch (e) { /* app closed; keep the last view */ }
    }, 5000);
  }

  // Discovery progress.
  const job = document.getElementById('job');
  if (job && job.dataset.status === 'running') {
    const timer = setInterval(async () => {
      const res = await fetch('/api/discovery/' + job.dataset.job);
      if (!res.ok) { clearInterval(timer); return; }
      const s = await res.json();
      document.getElementById('job-progress').value = s.done;
      document.getElementById('job-text').textContent = s.done + ' of ' + s.total + ' addresses checked';
      if (s.status !== 'running') { clearInterval(timer); location.reload(); }
    }, 1000);
  }
})();

// Switch page: show/hide ports with nothing connected.
document.querySelectorAll('[data-toggle-unused]').forEach(b => {
  const label = b.textContent;
  b.addEventListener('click', () => {
    const t = document.querySelector('table.ports');
    t.classList.toggle('hide-unused');
    b.textContent = t.classList.contains('hide-unused') ? label : 'Hide unused ports';
  });
});
