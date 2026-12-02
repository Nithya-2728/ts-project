async function generate(form) {
  const button = form.querySelector('button[type="submit"], button');
  const statusEl = document.getElementById('generate-status');
  const originalText = button.textContent;

  button.disabled = true;
  button.textContent = 'Generating...';
  if (statusEl) {
    statusEl.textContent = 'Running CP-SAT solver...';
    statusEl.className = 'status-text';
  }

  try {
    const response = await fetch('/api/generate', {
      method: 'POST',
      body: new FormData(form),
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.message || 'Generation failed');
    }
    if (statusEl) {
      statusEl.textContent = `Draft #${data.schedule_id} created (${data.status}). Reloading...`;
      statusEl.className = 'flash flash-success';
    }
    window.location.reload();
  } catch (error) {
    if (statusEl) {
      statusEl.textContent = error.message;
      statusEl.className = 'flash flash-error';
    } else {
      alert(error.message);
    }
  } finally {
    button.disabled = false;
    button.textContent = originalText;
  }
}

document.addEventListener('DOMContentLoaded', () => {
  const form = document.getElementById('generate-form');
  if (form) {
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      generate(form);
    });
  }
});
