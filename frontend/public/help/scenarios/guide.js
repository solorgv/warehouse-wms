const $ = (selector) => document.querySelector(selector);
const esc = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const key = 'warehouse-scenario-guide:v1';
const statuses = {
  untested: 'Не проверял',
  passed: 'Пройден вручную',
  failed: 'Есть ошибка',
  blocked: 'Нужны условия',
};
let catalog,
  active,
  source = 'routes',
  progress = { scenarios: {}, notebook: {} },
  messageTimer;
let storageAvailable = true;
try {
  const saved = JSON.parse(localStorage.getItem(key) || 'null');
  if (
    saved?.scenarios &&
    typeof saved.scenarios === 'object' &&
    saved?.notebook &&
    typeof saved.notebook === 'object'
  )
    progress = saved;
} catch {
  storageAvailable = false;
}
function message(text) {
  $('#message').textContent = text;
  $('#message').classList.add('visible');
  clearTimeout(messageTimer);
  messageTimer = setTimeout(() => $('#message').classList.remove('visible'), 4500);
}
function save() {
  progress.updated_at = new Date().toISOString();
  progress.catalog_revision = catalog.revision;
  try {
    localStorage.setItem(key, JSON.stringify(progress));
  } catch {
    if (storageAvailable) message('Браузер не сохраняет отметки. Скачайте их кнопкой вверху.');
    storageAvailable = false;
  }
}
const all = () => [...catalog.routes, ...catalog.manual, ...catalog.acceptance];
const byId = (id) => all().find((item) => item.id === id);
const stateFor = (id) => {
  const value = progress.scenarios[id];
  if (!value || typeof value !== 'object' || !Array.isArray(value.checked))
    return { checked: [], status: 'untested', note: '' };
  return value;
};
const roleName = (id) => catalog.roles[id] || id;
const stepLabel = (count) => {
  const last = count % 10,
    two = count % 100;
  return `${count} ${two >= 11 && two <= 14 ? 'шагов' : last === 1 ? 'шаг' : last >= 2 && last <= 4 ? 'шага' : 'шагов'}`;
};
const routeButton = (id, text, className = '') =>
  byId(id)
    ? `<a class="${className}" href="#${encodeURIComponent(id)}" data-route="${esc(id)}">${esc(text || byId(id).title)}</a>`
    : '';
function workspaceUrl(step, item) {
  const url = new URL(step.workspace_href, location.href);
  if (url.origin === location.origin) {
    url.searchParams.set('guide_role', step.role);
    url.searchParams.set('guide_section', url.pathname === '/tsd' ? 'tsd' : url.hash.slice(1));
    url.searchParams.set('guide_scenario', item.id);
  }
  return url.href;
}
function workspaceLink(step, item, text, className = '') {
  if (!step.workspace_href) return '';
  const market = step.workspace_href.startsWith('http://127.0.0.1:8770');
  // These two named targets belong to our local apps. Keeping their opener allows
  // the browser to reuse the working tab instead of spawning one for every step.
  return `<a class="${className}" href="${esc(workspaceUrl(step, item))}" target="${market ? 'marketplace-work' : 'warehouse-work'}">${esc(text)}</a>`;
}
function stepText(step, item) {
  const text = esc(step.text);
  if (!step.workspace_href || !step.workspace_label) return text;
  const label = `«${step.workspace_label}»`;
  return text.split(esc(label)).join(workspaceLink(step, item, label, 'inline-work-link'));
}
function stepActions(step, item) {
  const workspace = step.workspace_href
    ? workspaceLink(
        step,
        item,
        `Открыть ${step.workspace_href.startsWith('http://127.0.0.1:8770') ? 'маркетплейс' : 'WMS'} · ${step.workspace_label} ↗`,
        'workspace-link',
      )
    : '';
  const guide =
    step.href &&
    step.href !== step.workspace_href &&
    !step.href.startsWith('/#') &&
    step.href !== '/tsd' &&
    !step.href.startsWith('http://127.0.0.1:8770/#')
      ? `<a href="${esc(step.href)}" target="_blank" rel="noopener">Подробная инструкция ↗</a>`
      : '';
  const route = step.route
    ? routeButton(step.route, 'Подробно: ' + byId(step.route)?.title, 'step-route')
    : '';
  return workspace || guide || route
    ? `<div class="step-actions">${workspace}${guide}${route}</div>`
    : '';
}
function buildFilters() {
  $('#sources').innerHTML = [
    ['routes', 'Маршруты', catalog.routes.length],
    ['manual', 'Проверки', catalog.manual.length],
    ['acceptance', 'ТЗ', catalog.acceptance.length],
  ]
    .map(
      ([id, label, count]) =>
        `<button data-source="${id}" aria-pressed="${source === id}">${label} · ${count}</button>`,
    )
    .join('');
  const items = catalog[source];
  const oldCategory = $('#category').value,
    oldRole = $('#role').value;
  $('#category').innerHTML =
    '<option value="">Все процессы</option>' +
    [...new Set(items.map((i) => i.category))].map((c) => `<option>${esc(c)}</option>`).join('');
  $('#role').innerHTML =
    '<option value="">Все роли</option>' +
    [...new Set(items.flatMap((i) => i.roles))]
      .map((id) => `<option value="${esc(id)}">${esc(roleName(id))}</option>`)
      .join('');
  if ([...$('#category').options].some((o) => o.value === oldCategory))
    $('#category').value = oldCategory;
  if ([...$('#role').options].some((o) => o.value === oldRole)) $('#role').value = oldRole;
}
function filtered() {
  const needle = $('#search').value.toLocaleLowerCase('ru').trim();
  return catalog[source].filter(
    (item) =>
      (!$('#category').value || item.category === $('#category').value) &&
      (!$('#role').value || item.roles.includes($('#role').value)) &&
      (!needle ||
        `${JSON.stringify(item)} ${item.roles.map(roleName).join(' ')}`
          .toLocaleLowerCase('ru')
          .includes(needle)),
  );
}
function renderList() {
  const scrollTop = $('#scenario-list').scrollTop;
  const items = filtered();
  $('#count').textContent = `${items.length} из ${catalog[source].length}`;
  $('#scenario-list').innerHTML = items.length
    ? items
        .map((item) => {
          const state = stateFor(item.id),
            count = item.steps.filter((_, i) => state.checked.includes(i)).length;
          return `<a class="route-item" href="#${encodeURIComponent(item.id)}" data-route="${esc(item.id)}" aria-current="${active?.id === item.id}"><span class="item-group"><span>${esc(item.category)}</span><span>${item.kind === 'route' ? stepLabel(item.steps.length) : esc(item.id)}</span></span><strong>${esc(item.title)}</strong>${count || state.status !== 'untested' ? `<small class="item-status">${count}/${item.steps.length} отмечено · ${esc(statuses[state.status] || statuses.untested)}</small>` : ''}</a>`;
        })
        .join('')
    : '<p class="empty">Ничего не найдено. Измените поиск или сбросьте фильтры.</p>';
  $('#scenario-list').scrollTop = scrollTop;
}
function renderScenario() {
  const item = active,
    state = stateFor(item.id);
  const count = item.steps.filter((_, i) => state.checked.includes(i)).length;
  const refs = [...(item.manual || []), ...(item.acceptance || [])];
  $('#scenario').innerHTML = `
    <header class="scenario-head"><div class="badges"><span class="badge ${item.kind === 'route' ? '' : 'test'}">${esc(item.kind === 'route' ? 'Пошаговый маршрут' : item.kind === 'manual' ? 'Проверочная карта · ' + item.id : 'Приёмочный сценарий · ' + item.id)}</span><span class="badge ${['external', 'partial'].includes(item.availability) ? 'external' : 'test'}">${esc(item.availability === 'external' ? 'Нужен отдельный стенд / оборудование' : item.availability === 'partial' ? 'Часть шагов требует внешних условий' : item.kind === 'route' ? 'Ручная проверка на учебном стенде' : 'Исходный критерий, результат не подтверждён')}</span>${item.duration ? `<span class="badge test">${esc(item.duration)}</span>` : ''}</div><h2>${esc(item.title)}</h2><p class="description">${esc(item.description)}</p><div class="role-chips">${item.roles.map((id) => `<span class="role-chip">${esc(roleName(id))}</span>`).join('')}</div></header>
    ${item.notice ? `<aside class="notice">${esc(item.notice)}</aside>` : ''}
    <section class="condition"><h3>Что нужно до начала</h3><ul>${item.prerequisites.map((text) => `<li>${esc(text)}</li>`).join('')}</ul>${item.requires?.length ? `<div class="prereq">${item.requires.map((id) => routeButton(id, 'Сначала: ' + byId(id)?.title)).join('')}</div>` : ''}</section>
    <div class="progress-row"><strong id="step-count">${count} из ${item.steps.length} шагов отмечено</strong><span>Отмечайте после действия в системе</span></div><progress id="step-progress" max="${item.steps.length}" value="${count}" aria-label="Прогресс сценария"></progress>
    <ol class="steps">${item.steps.map((step, i) => `<li class="step ${state.checked.includes(i) ? 'completed' : ''}"><span class="step-number" aria-hidden="true"></span><div><div class="step-top"><span class="actor">${esc(roleName(step.role || ''))}</span><label class="step-check"><input type="checkbox" data-step="${i}" ${state.checked.includes(i) ? 'checked' : ''} aria-label="Шаг ${i + 1} выполнен" />Сделано</label></div><p class="step-text">${stepText(step, item)}</p>${step.expected ? `<p class="expected"><strong>Проверьте:</strong> ${esc(step.expected)}</p>` : ''}${stepActions(step, item)}</div></li>`).join('')}</ol>
    <section class="result"><h3>Ожидаемый итог</h3><p>${esc(item.result)}</p></section>
    ${item.checks?.length ? `<h3>Проверьте также</h3><ul class="checks">${item.checks.map((text) => `<li>${esc(text)}</li>`).join('')}</ul>` : ''}
    ${item.branches?.length ? `<section class="branches"><h3>Какой путь дальше?</h3><div class="branch-grid">${item.branches.map((b) => routeButton(b.id, null, 'branch-link').replace('</a>', `<small>${esc(b.when)}</small></a>`)).join('')}</div></section>` : ''}
    <section class="record"><h3>Мой результат этого сценария</h3><label>Результат ручной проверки<select id="result-status">${Object.entries(
      statuses,
    )
      .map(
        ([id, label]) =>
          `<option value="${id}" ${state.status === id ? 'selected' : ''}>${esc(label)}</option>`,
      )
      .join(
        '',
      )}</select></label><label>Что получилось / где остановился<textarea id="result-note" maxlength="8000" placeholder="Номер документа, шаг, фактический результат. Без паролей и персональных данных.">${esc(state.note)}</textarea></label><div class="record-row"><p>Сохранение в этом браузере. Итоги не передаются в WMS и не заменяют акт приёмки.</p><button class="text-button" id="reset-route">Очистить отметки этого сценария</button></div></section>
    ${refs.length ? `<details class="reference"><summary>Связанные проверки и исходные сценарии · ${refs.length}</summary><div class="ref-links">${refs.map((id) => routeButton(id, id + ' · ' + byId(id)?.title)).join('')}</div></details>` : ''}
    ${item.original ? `<details class="reference"><summary>Исходный текст и критерии без сокращений</summary><div class="ref-content"><p>${esc(item.original.title || item.original.scenario)}</p>${item.original.steps ? `<ol>${item.original.steps.map((s) => `<li>${esc(s)}</li>`).join('')}</ol>` : ''}<p><strong>Ожидается:</strong> ${esc(item.original.expected)}</p>${item.original.negative ? `<p><strong>Негативный случай:</strong> ${esc(item.original.negative)}</p>` : ''}${item.original.evidence ? `<p><strong>Доказательства:</strong> ${esc(item.original.evidence)}</p>` : ''}${item.original.requirements ? `<p>Требования: ${esc(item.original.requirements.join(', '))}</p>` : ''}${item.original.source_time ? `<p>Источник видео: ${esc(item.original.source_time)}</p>` : ''}</div></details>` : ''}`;
  $('#result-status').addEventListener('change', (event) =>
    updateState({ status: event.target.value }),
  );
  $('#result-note').addEventListener('input', (event) =>
    updateState({ note: event.target.value }, false),
  );
  $('#reset-route').addEventListener('click', () => {
    delete progress.scenarios[item.id];
    save();
    renderScenario();
    renderList();
    message('Отметки выбранного сценария очищены. Документы WMS не изменены.');
  });
}
function updateState(patch, updateList = true) {
  progress.scenarios[active.id] = {
    ...stateFor(active.id),
    ...patch,
    updated_at: new Date().toISOString(),
  };
  save();
  if (updateList) renderList();
}
function select(id, scroll = false) {
  const item = byId(id);
  if (!item) {
    message('Такого сценария нет. Выберите сценарий из библиотеки.');
    return;
  }
  active = item;
  source = item.kind === 'route' ? 'routes' : item.kind === 'manual' ? 'manual' : 'acceptance';
  buildFilters();
  if (!filtered().some((i) => i.id === id)) {
    $('#search').value = '';
    $('#category').value = '';
    $('#role').value = '';
  }
  renderList();
  renderScenario();
  const list = $('#scenario-list');
  const selected = list.querySelector('[aria-current="true"]');
  if (selected) {
    const bounds = list.getBoundingClientRect(),
      row = selected.getBoundingClientRect();
    if (row.top < bounds.top) list.scrollTop += row.top - bounds.top;
    else if (row.bottom > bounds.bottom) list.scrollTop += row.bottom - bounds.bottom;
  }
  if (location.hash !== `#${id}`) history.pushState(null, '', `#${encodeURIComponent(id)}`);
  if (scroll) {
    $('#scenario').focus({ preventScroll: true });
    $('#scenario').scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}
function fromHash() {
  let id;
  try {
    id = decodeURIComponent(location.hash.slice(1));
  } catch {
    id = '';
  }
  if (id === 'products-receipts') id = 'goods-receipt';
  if (id === 'scenario') return;
  select(byId(id) ? id : 'full-cycle');
}
async function start() {
  try {
    const response = await fetch('scenarios/catalog.json', { cache: 'no-cache' });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    catalog = await response.json();
    buildFilters();
    fromHash();
    document.addEventListener('click', (event) => {
      const route = event.target.closest('[data-route]');
      if (route && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
        event.preventDefault();
        select(route.dataset.route, true);
      }
      const sourceButton = event.target.closest('[data-source]');
      if (sourceButton) {
        source = sourceButton.dataset.source;
        $('#search').value = '';
        $('#category').value = '';
        $('#role').value = '';
        buildFilters();
        renderList();
      }
    });
    document.addEventListener('change', (event) => {
      if (!event.target.matches('[data-step]')) return;
      const index = Number(event.target.dataset.step),
        checked = new Set(stateFor(active.id).checked);
      if (event.target.checked) checked.add(index);
      else checked.delete(index);
      updateState({ checked: [...checked] });
      event.target.closest('.step').classList.toggle('completed', event.target.checked);
      const count = active.steps.filter((_, i) => checked.has(i)).length;
      $('#step-count').textContent = `${count} из ${active.steps.length} шагов отмечено`;
      $('#step-progress').value = count;
    });
    for (const selector of ['#search', '#category', '#role'])
      $(selector).addEventListener(selector === '#search' ? 'input' : 'change', renderList);
    $('#clear-filters').addEventListener('click', () => {
      $('#search').value = '';
      $('#category').value = '';
      $('#role').value = '';
      renderList();
    });
    document.querySelectorAll('[data-note]').forEach((input) => {
      input.value =
        typeof progress.notebook[input.dataset.note] === 'string'
          ? progress.notebook[input.dataset.note]
          : '';
      input.maxLength = 500;
      input.addEventListener('input', () => {
        progress.notebook[input.dataset.note] = input.value;
        save();
      });
    });
    $('#print').addEventListener('click', () => window.print());
    $('#export').addEventListener('click', () => {
      const blob = new Blob(
        [
          JSON.stringify(
            {
              ...progress,
              catalog_revision: catalog.revision,
              notice: 'Личный черновик ручной проверки, не акт приёмки',
            },
            null,
            2,
          ),
        ],
        { type: 'application/json' },
      );
      const url = URL.createObjectURL(blob),
        link = document.createElement('a');
      link.href = url;
      link.download = `warehouse-scenarios-${new Date().toISOString().slice(0, 10)}.json`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    window.addEventListener('hashchange', fromHash);
    window.addEventListener('popstate', fromHash);
    if (!storageAvailable)
      message('Хранилище браузера недоступно. Скачайте отметки до закрытия страницы.');
  } catch (error) {
    $('#scenario').innerHTML =
      `<h2>Не удалось загрузить сценарии</h2><p>${esc(error.message)}</p><p>Обновите страницу. <a href="quick-walkthrough.html">Обычная инструкция</a> доступна отдельно.</p>`;
    $('#count').textContent = 'Ошибка загрузки';
  }
}
start();
