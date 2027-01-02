/**
 * What Floor Plan 3D shows while something loads: how long it has taken,
 * how long it took last time, and the tile pictures themselves.
 */

const clock = (ms) => { const s = Math.floor(ms / 1000); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
const stored = (key, value) => {
  try {
    if (value === undefined) return Number(localStorage.getItem('fp-time-' + key)) || 0;
    localStorage.setItem('fp-time-' + key, String(Math.round(value)));
  } catch { /* A private window keeps nothing: then only the running time shows. */ }
  return 0;
};

/**
 * "Label… 0:12 · last time 0:48", counting, in an element or through a function.
 * `key` is what the last time is remembered under; `after` holds it back for quick work.
 */
export function timing(target, label, { key, after = 0 } = {}) {
  const show = typeof target === 'function' ? target : (text) => { target.textContent = text; };
  const start = performance.now();
  const before = key ? stored(key) : 0;
  let words = label;
  const tick = () => {
    const spent = performance.now() - start;
    if (spent >= after) show(words + ' ' + clock(spent) + (before >= 1000 ? ' · last time ' + clock(before) : ''));
  };
  tick();
  const timer = setInterval(tick, 500);
  return {
    say(next) { words = next; tick(); },
    /** `worked` is false when it failed: that is not how long it takes. */
    stop(worked = true) {
      clearInterval(timer);
      if (worked && key) stored(key, performance.now() - start);
    },
  };
}

/**
 * Pictures in `host`: each shows how long it has been loading. One marked
 * data-tile-pic that the browser cannot open itself is asked for through
 * `load(ids)`, which answers { id: { src } | { reason } }; if that has none
 * either, the reason is shown in its place.
 */
export function watchPictures(host, load) {
  const waiting = new Map();
  const answers = new Map();
  let queue = [];
  let timer = null;

  const settle = (image) => {
    waiting.delete(image);
    if (image.parentElement) delete image.parentElement.dataset.loading;
  };
  const flush = () => {
    timer = null;
    const batch = queue.splice(0, 12);
    if (queue.length) timer = setTimeout(flush, 0);
    load(batch.map((q) => q.id)).catch((err) => ({ failed: err.message })).then((got) => {
      for (const { id, resolve } of batch) {
        const answer = got[id] || { reason: got.failed || 'This tile is no longer in the catalog.' };
        // A failed request may do better next time; an answer stands.
        if (!got[id]) answers.delete(id);
        resolve(answer);
      }
    });
  };
  const ask = (id) => {
    if (!answers.has(id)) {
      answers.set(id, new Promise((resolve) => {
        queue.push({ id, resolve });
        if (!timer) timer = setTimeout(flush, 60);
      }));
    }
    return answers.get(id);
  };
  const none = (image, reason) => {
    settle(image);
    image.replaceWith(Object.assign(document.createElement('span'), { className: 'nopic', textContent: 'No picture', title: reason }));
  };
  const seen = new IntersectionObserver((entries) => entries.forEach((e) => {
    if (!e.isIntersecting) return;
    seen.unobserve(e.target);
    if (waiting.has(e.target)) waiting.set(e.target, performance.now());
  }));
  const watch = (image) => {
    if (image.complete && image.naturalWidth) return;
    waiting.set(image, 0);
    seen.observe(image);
  };
  const found = (node) => {
    if (node.nodeType !== 1) return;
    if (node.matches('img')) watch(node);
    node.querySelectorAll('img').forEach(watch);
  };

  found(host);
  new MutationObserver((changes) => changes.forEach((c) => c.addedNodes.forEach(found))).observe(host, { childList: true, subtree: true });
  host.addEventListener('load', (e) => { if (e.target.matches('img')) settle(e.target); }, true);
  host.addEventListener('error', async (e) => {
    const image = e.target;
    if (!image.matches('img')) return;
    const id = image.dataset.tilePic;
    if (!id) { settle(image); return; }
    if (image.dataset.tried) { none(image, 'The picture could not be opened.'); return; }
    image.dataset.tried = '1';
    const answer = await ask(id);
    if (answer.src) image.src = answer.src; else none(image, answer.reason);
  }, true);
  setInterval(() => {
    for (const [image, since] of waiting) {
      if (!image.isConnected) waiting.delete(image);
      else if (since) image.parentElement.dataset.loading = 'Loading ' + clock(performance.now() - since);
    }
  }, 500);

  /** Why this tile has no picture, if that is known. */
  return { ask };
}
