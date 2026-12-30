// The sheet: a message to the assistant and its answer. Everything the program says is text.

const POLL_MS = 1000;
const ASK = '/api/x/command-bridge/ask';

function node(tag, attributes = {}, ...children) {
  const el = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
  el.append(...children);
  return el;
}

const line = (value) => (typeof value === 'string' ? value : '');
const list = (value) => (Array.isArray(value) ? value : []);

function describeError(error) {
  if (error.status === 429 && error.retryAfter) return `Busy, try again in ${error.retryAfter} s`;
  const code = error.code || error.kind;
  if (code === 'unsupported') return 'Your assistant does not offer this.';
  if (code === 'not_configured') return (error.extra && error.extra.hint) || error.message;
  return error.message || error.error || 'Something went wrong';
}

function renderAnswer(answer) {
  const parts = [];
  const actions = list(answer.actions).map((a) => {
    const took = Number.isInteger(a.ms) ? ` ${a.ms} ms` : '';
    return node('li', {}, `${line(a.name)} ${line(a.status)}${took}`);
  });
  if (actions.length) parts.push(node('ul', { class: 'cb-actions' }, ...actions));
  parts.push(node('div', { class: 'cb-reply' }, line(answer.reply) || '(no reply)'));
  const pending = list(answer.pending).map((p) => line(p.label) || line(p.id));
  if (pending.length) {
    const said = `Running in the background: ${pending.join(', ')}`;
    parts.push(node('p', { class: 'cb-pending' }, said));
  }
  for (const warning of list(answer.warnings)) {
    parts.push(node('p', { class: 'cb-warning' }, line(warning)));
  }
  if (answer.stale) {
    parts.push(node('p', { class: 'cb-pending' }, `Out of date since ${line(answer.stale.since)}`));
  }
  return parts;
}

export function openAsk(sdk, { text = '', agent = null, about = '' } = {}) {
  const box = node('textarea', { rows: '4', class: 'cb-text', 'aria-label': 'Message' });
  box.value = text;
  const fresh = node('input', { type: 'checkbox' });
  const send = node('button', { type: 'button', class: 'btn primary' }, 'Send');
  const cancel = node('button', { type: 'button', class: 'btn' }, 'Cancel');
  const waiting = node('p', { class: 'cb-waiting', role: 'status' }, 'Asking…');
  const result = node('div', { class: 'cb-result', 'aria-live': 'polite' });
  const body = node(
    'div',
    { class: 'cb-ask' },
    ...(about ? [node('p', { class: 'cb-about' }, `About ${about}`)] : []),
    box,
    node(
      'div',
      { class: 'cb-row' },
      node('label', { class: 'check' }, fresh, ' New conversation'),
      node('div', { class: 'cb-buttons' }, cancel, send),
    ),
    waiting,
    result,
  );
  let closed = false;
  let timer = 0;
  const busy = (on) => {
    send.disabled = on;
    waiting.hidden = !on;
    cancel.hidden = !on;
  };
  busy(false);

  const sheet = sdk.ui.sheet('Ask the assistant', body, {
    onClose: () => {
      closed = true; // the call goes on; its answer is dropped
      clearTimeout(timer);
    },
  });

  function fail(error) {
    if (closed) return;
    busy(false);
    result.replaceChildren(node('p', { class: 'cb-error', role: 'alert' }, describeError(error)));
  }

  function done(parts) {
    busy(false);
    result.replaceChildren(...parts);
    box.value = '';
    fresh.checked = false;
    box.focus();
  }

  async function poll(job) {
    try {
      const found = await sdk.api.get(`${ASK}/${job}`);
      if (closed) return;
      if (found.state === 'running') timer = setTimeout(poll, POLL_MS, job);
      else if (found.state === 'done') done(renderAnswer(found.answer));
      else fail(found.error);
    } catch (error) {
      fail(error);
    }
  }

  async function ask(via) {
    const message = box.value.trim();
    if (!message || send.disabled) return;
    busy(true);
    result.replaceChildren();
    const request = { text: message, new: fresh.checked };
    if (agent) request.agent = agent;
    try {
      const started = await sdk.api.post(ASK, request, { via });
      if (closed) return;
      if (started.job) timer = setTimeout(poll, POLL_MS, started.job);
      else done([node('p', { class: 'cb-pending' }, 'New conversation.')]);
    } catch (error) {
      fail(error);
    }
  }

  send.addEventListener('click', (event) => ask(event.detail ? 'click' : 'key'));
  cancel.addEventListener('click', () => sheet.close());
  box.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      ask('key');
    }
  });
  box.focus();
  return sheet;
}
