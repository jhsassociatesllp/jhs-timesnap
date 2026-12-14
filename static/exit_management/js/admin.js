/* admin.js - Control Panel > Employee Exit Management: Dashboard, Employee Exit Details and Abscond Details.
   Everything shown is written with textContent (never innerHTML) because names and remarks come from the database / from people. */
const ExAdmin = {
  partners: [],
  selected: null,           // partner whose Reporting Managers are shown
  payroll: '',              // chosen payroll, e.g. '2026-12' (21 Nov - 20 Dec 2026)
  tab: 'dashboard',
  found: null,              // the answer of the last employee-code lookup in the Add Abscond form
  $(id) { return document.getElementById(id); },
  el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined && text !== null) e.textContent = text; return e; },
  toast(msg) { const t = this.$('exToast'); t.textContent = msg; t.classList.add('show'); setTimeout(() => t.classList.remove('show'), 3200); },
  error(msg) { const b = this.$('adError'); b.textContent = msg || ''; b.classList.toggle('show', !!msg); },
  date(iso) { const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso || ''); return m ? `${m[3]}-${m[2]}-${m[1]}` : (iso || '—'); },

  async guard(task) {
    this.error('');
    try { await task(); }
    catch (e) {
      if (e.status === 403) { window.location.href = '/control-panel'; return; }
      this.error(e.message);
    }
  },

  // ── tabs
  show(tab) {
    this.tab = tab;
    this.$('masterExcel').hidden = tab === 'dashboard';
    document.querySelectorAll('.ex-tab[data-tab]').forEach(b => { const on = b.dataset.tab === tab; b.classList.toggle('active', on); b.setAttribute('aria-selected', on); });
    ['dashboard', 'exits', 'abscond'].forEach(t => { this.$('panel-' + t).hidden = t !== tab; });
    const load = { dashboard: () => this.loadDashboard(), exits: () => this.loadExits(), abscond: () => this.loadAbscond() }[tab];
    this.guard(load);
  },

  // ── payroll drop-down: applies to every tab
  async loadPayrolls() {
    const d = await ExApi.call('/admin/payrolls'), sel = this.$('adPayroll'); sel.innerHTML = '';
    if (!this.payroll || !d.payrolls.some(p => p.id === this.payroll)) this.payroll = d.current;
    d.payrolls.forEach(p => { const o = this.el('option', '', p.label + (p.current ? ' (Current)' : '')); o.value = p.id; sel.appendChild(o); });
    sel.value = this.payroll;
  },
  query() { return '?payroll=' + encodeURIComponent(this.payroll); },

  // ── 1) dashboard
  async loadDashboard() {
    const d = await ExApi.call('/admin/dashboard' + this.query());
    this.$('kpiExits').textContent = d.total_exits;
    this.$('kpiAbscond').textContent = d.abscond_count;
    this.partners = d.partners;
    this.renderChart();
  },
  /** One column per item: the number, the bar (height relative to the largest value) and the label under it. */
  bar(item, max, onClick) {
    const col = this.el(onClick ? 'button' : 'div', 'ad-bar'); if (onClick) { col.type = 'button'; col.addEventListener('click', onClick); }
    const plot = this.el('span', 'ad-bar-plot'), fill = this.el('span', 'ad-bar-fill');
    fill.style.height = `calc((100% - 1.8rem) * ${item.count / max})`;
    plot.append(this.el('span', 'ad-bar-value', item.count), fill);
    const name = this.el('span', 'ad-bar-name', item.name);
    if (item.sub) name.appendChild(this.el('span', 'ad-bar-sub', item.sub));
    col.append(plot, name);
    col.title = `${item.name}: ${item.count} employee${item.count === 1 ? '' : 's'}${item.detail ? '\n' + item.detail : ''}`;
    return col;
  },
  /** One chart card: the Partners, or - after clicking a Partner bar - that Partner's Reporting Managers, with a Back button. */
  renderChart() {
    const box = this.$('chart'), partner = this.partners.find(p => p.name === this.selected);
    if (!partner) this.selected = null;
    this.$('chartTitle').textContent = partner ? `Reporting Managers under ${partner.name}` : 'Resignations by Partner';
    this.$('chartHint').textContent = partner
      ? 'Number of employees who filled the exit form under each Reporting Manager.'
      : 'Number of employees who filled the exit form under each Partner. Click a bar to see the Reporting Managers.';
    this.$('chartBack').hidden = !partner;
    box.innerHTML = ''; box.scrollLeft = 0;
    const items = partner ? partner.managers : this.partners;
    if (!items.length) { box.appendChild(this.el('p', 'ex-empty', 'No employee exit in this payroll.')); return; }
    const max = Math.max(...items.map(i => i.count));
    items.forEach(item => {
      if (partner) {
        const who = item.employees.map(e => `${e.name} (${e.empid})`).join(', ');
        box.appendChild(this.bar({ name: item.name, count: item.count, sub: item.code, detail: who }, max));
      } else box.appendChild(this.bar(item, max, () => this.drill(item.name)));
    });
  },
  drill(name) {
    const from = this.selected;
    this.selected = name; this.renderChart();
    if (name) { this.$('chartBack').focus({ preventScroll: true }); return; }
    const i = this.partners.findIndex(p => p.name === from);              // back: return to the bar that was opened
    if (i >= 0) this.$('chart').children[i].focus({ preventScroll: true });
  },

  // ── 2) and 3) tables
  cells(tr, row, dates = true) {
    [row.empid, row.name, row.reporting_manager || '—', row.partner || '—', ...(dates ? [this.date(row.resignation_date), this.date(row.last_working_date)] : [])]
      .forEach(v => tr.appendChild(this.el('td', '', v)));
    if ('abscond_date' in row) [row.joining_date, row.abscond_date].forEach(v => tr.appendChild(this.el('td', '', this.date(v))));
  },
  fill(prefix, rows, extra, dates = true) {
    const tb = this.$(prefix + 'Table').querySelector('tbody'); tb.innerHTML = '';
    rows.forEach(row => { const tr = document.createElement('tr'); this.cells(tr, row, dates); if (extra) tr.appendChild(extra(row)); tb.appendChild(tr); });
    this.$(prefix + 'Count').textContent = rows.length || '';
    this.$(prefix + 'Empty').hidden = rows.length > 0;
    this.$(prefix + 'Wrap').hidden = rows.length === 0;
  },
  async loadExits() { this.fill('exits', (await ExApi.call('/admin/exits' + this.query())).rows); },
  async loadAbscond() { this.fill('abscond', (await ExApi.call('/admin/abscond' + this.query())).rows, row => this.remarkCell(row), false); },

  /** The remark is edited directly in the table. */
  remarkCell(row) {
    const td = document.createElement('td'), box = this.el('div', 'ad-remark'); td.appendChild(box);
    const view = () => {
      box.innerHTML = '';
      const edit = this.el('button', 'ex-btn sm', 'Edit'); edit.type = 'button'; edit.addEventListener('click', change);
      edit.setAttribute('aria-label', 'Edit remark of ' + row.empid);
      box.append(this.el('span', '', row.remark || '—'), edit);
    };
    const change = () => {
      box.innerHTML = '';
      const input = document.createElement('textarea'); input.rows = 2; input.maxLength = 1000; input.value = row.remark; input.setAttribute('aria-label', 'Remark of ' + row.empid);
      const save = this.el('button', 'ex-btn sm primary', 'Save'), cancel = this.el('button', 'ex-btn sm', 'Cancel'); save.type = cancel.type = 'button';
      cancel.addEventListener('click', view);
      save.addEventListener('click', () => this.guard(async () => {
        save.disabled = true;
        try { row.remark = (await ExApi.call('/admin/abscond/' + encodeURIComponent(row.id), 'PUT', { remark: input.value })).remark; view(); this.toast('Remark saved.'); }
        finally { save.disabled = false; }
      }));
      const btns = this.el('div', 'ad-btns'); btns.append(save, cancel); box.append(input, btns); input.focus();
    };
    view();
    return td;
  },

  async excel(kind, filename) {
    await this.guard(async () => {
      this.saveFile(await ExApi.blob(`/admin/${kind}/excel${this.query()}`), `${filename}_${this.payroll}.xlsx`);
    });
  },

  /** One file with every payroll: completed exits and abscond details. */
  async masterExcel() {
    const btn = this.$('masterExcel'); btn.disabled = true;
    await this.guard(async () => this.saveFile(await ExApi.blob('/admin/master/excel'), `Exit_Management_Master_${new Date().toLocaleDateString('en-CA')}.xlsx`));
    btn.disabled = false;
  },
  saveFile(blob, filename) {
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = filename;
    document.body.appendChild(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  },

  // ── Add Abscond form
  openForm() {
    this.$('abForm').reset(); this.resetFound(); this.$('abPopup').hidden = false; this.$('abEmpid').focus();
    const list = this.$('abPartners'); list.innerHTML = '';
    this.partners.filter(p => p.name !== 'Not specified').forEach(p => { const o = document.createElement('option'); o.value = p.name; list.appendChild(o); });
  },
  closeForm() { this.$('abPopup').hidden = true; },
  formError(msg) { const b = this.$('abError'); b.textContent = msg || ''; b.classList.toggle('show', !!msg); },
  resetFound() {
    this.found = null; this.formError('');
    ['abInfo', 'abFields', 'abActions'].forEach(id => { this.$(id).hidden = true; });
    ['abName', 'abManager', 'abPartner', 'abJoin', 'abDate', 'abRemark'].forEach(id => { this.$(id).value = ''; this.$(id).readOnly = false; this.$(id).disabled = false; });
  },
  /** Look the code up: what the database knows is filled in (and locked); the rest is typed by the admin. */
  async find() {
    const code = this.$('abEmpid').value.trim().toUpperCase(); this.resetFound();
    if (!code) { this.formError('Enter the employee code.'); return; }
    const btn = this.$('abFind'); btn.disabled = true;
    try {
      const d = await ExApi.call('/admin/abscond/lookup/' + encodeURIComponent(code));
      if (this.$('abEmpid').value.trim().toUpperCase() !== code) return;          // the code was changed meanwhile
      const info = this.$('abInfo'); info.hidden = false;
      if (d.exit_form_filled) { info.textContent = `${d.empid} has already submitted the exit form, so they cannot be added to the Abscond list.`; return; }
      if (d.already_added) { info.textContent = `${d.empid} is already in the Abscond list. You can edit its remark in the table.`; return; }
      this.found = d;
      info.textContent = d.found
        ? 'Employee found: the details are filled from the records. Add a remark and save.'
        : 'This employee code was not found in the records. Please fill in the details manually.';
      [['abName', d.name], ['abManager', d.reporting_manager], ['abPartner', d.partner]].forEach(([id, v]) => { this.$(id).value = v; this.$(id).readOnly = !!v; });
      this.$('abFields').hidden = false; this.$('abActions').hidden = false;
      this.$('abJoin').value = d.joining_date; this.$('abJoin').disabled = !!d.joining_date;   // from the records, or typed by the admin
      this.$(d.found ? 'abRemark' : 'abName').focus();
    } catch (e) { this.formError(e.message); }
    finally { btn.disabled = false; }
  },
  async save() {
    if (!this.found) { await this.find(); return; }
    const val = id => this.$(id).value.trim();
    if (!val('abName')) { this.formError('Employee name is required.'); return; }
    if (!val('abRemark')) { this.formError('Remark is required.'); return; }
    this.formError(''); this.$('abSave').disabled = true;
    try {
      const added = await ExApi.call('/admin/abscond', 'POST', { empid: this.found.empid, name: val('abName'), reporting_manager: val('abManager'), partner: val('abPartner'),
        joining_date: val('abJoin'), abscond_date: val('abDate'), remark: val('abRemark') });
      this.closeForm();
      await this.guard(async () => {                    // show the payroll the new record belongs to
        this.payroll = added.payroll || this.payroll; await this.loadPayrolls(); await this.loadAbscond();
        this.toast('Added to Abscond Details: payroll ' + this.$('adPayroll').selectedOptions[0].textContent);
      });
    } catch (e) { this.formError(e.message); }
    finally { this.$('abSave').disabled = false; }
  },
};

if (ExApi.requireLogin()) {
  const $ = id => document.getElementById(id);
  $('exEmpBadge').textContent = ExApi.empId;
  $('exLogout').addEventListener('click', () => ExApi.logout());
  document.querySelectorAll('.ex-tab[data-tab]').forEach(b => b.addEventListener('click', () => ExAdmin.show(b.dataset.tab)));
  $('chartBack').addEventListener('click', () => ExAdmin.drill(null));
  $('masterExcel').addEventListener('click', () => ExAdmin.masterExcel());
  $('exitsExcel').addEventListener('click', () => ExAdmin.excel('exits', 'Employee_Exit_Details'));
  $('abscondExcel').addEventListener('click', () => ExAdmin.excel('abscond', 'Abscond_Details'));
  $('abscondAdd').addEventListener('click', () => ExAdmin.openForm());
  $('abClose').addEventListener('click', () => ExAdmin.closeForm());
  $('abPopup').addEventListener('mousedown', e => { if (e.target.id === 'abPopup') ExAdmin.closeForm(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !$('abPopup').hidden) ExAdmin.closeForm(); });
  $('abFind').addEventListener('click', () => ExAdmin.find());
  $('abEmpid').addEventListener('input', () => ExAdmin.resetFound());
  $('abEmpid').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); ExAdmin.find(); } });
  $('abForm').addEventListener('submit', e => { e.preventDefault(); ExAdmin.save(); });
  $('adPayroll').addEventListener('change', e => { ExAdmin.payroll = e.target.value; ExAdmin.selected = null; ExAdmin.show(ExAdmin.tab); });
  ExAdmin.guard(() => ExAdmin.loadPayrolls()).then(() => ExAdmin.show('dashboard'));
}
