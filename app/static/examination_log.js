(() => {
  const form = document.querySelector('[data-column-form]');
  if (!form) return;
  const list = form.querySelector('[data-column-list]');
  const layout = form.querySelector('[data-column-layout]');
  const frozen = form.querySelector('[name=frozen]');
  const sync = () => {
    layout.value = [...list.querySelectorAll('[data-column]')]
      .map((row) => row.dataset.column).join(',');
    const widths = new Map();
    for (const row of list.querySelectorAll('[data-column]')) {
      const value = row.querySelector('[data-width]').value;
      if (value) widths.set(row.dataset.column, Number(value));
    }
    form.querySelector('[data-widths]').value = [...widths].map(([k,v]) => k+'='+v).join(',');
    const table = document.querySelector('.exam-table table');
    const headers = [...table.querySelectorAll('thead th[data-column]')];
    let offset = table.querySelector('.select-column').getBoundingClientRect().width;
    for (const [i, th] of headers.entries()) {
      const key=th.dataset.column;
      const width = widths.get(key);
      const fixed = i < Number(table.dataset.freeze);
      const size = width >= 96 && width <= 480 ? width+'px' : (fixed ? '12rem' : '');
      for (const cell of table.querySelectorAll('[data-column="'+key+'"]')) {
        cell.style.width = cell.style.minWidth = cell.style.maxWidth = size;
        cell.style.whiteSpace = size ? 'normal' : '';
        cell.style.overflowWrap = size ? 'anywhere' : '';
        if (fixed) cell.style.left = offset+'px';
      }
      if (fixed) offset += th.getBoundingClientRect().width;
    }
    const visible = list.querySelectorAll('[name=column]:checked').length;
    [...frozen.options].forEach((option) => {
      option.disabled = Number(option.value) > visible;
    });
    if (frozen.selectedOptions[0]?.disabled) frozen.value = '0';
  };
  list.addEventListener('click', (event) => {
    const button = event.target.closest('[data-move]');
    if (!button) return;
    const row = button.closest('[data-column]');
    if (button.dataset.move === 'up' && row.previousElementSibling) {
      list.insertBefore(row, row.previousElementSibling);
    } else if (button.dataset.move === 'down' && row.nextElementSibling) {
      list.insertBefore(row.nextElementSibling, row);
    }
    sync();
    button.focus();
  });
  list.addEventListener('change', sync);
  form.querySelector('[data-auto-width]').addEventListener('click',()=>{
    list.querySelectorAll('[data-width]').forEach(input=>{input.value='';});
    sync();
  });
  form.addEventListener('submit', sync);
  sync();

  const selection = document.querySelector('[data-selection-form]');
  if (!selection) return;
  const dialog = document.querySelector('[data-fpr-dialog]');
  if (dialog && typeof dialog.showModal === 'function') {
    dialog.querySelector('[data-fpr-cancel]').addEventListener('click', () => dialog.close());
    selection.querySelectorAll('a[data-fpr-edit]').forEach(link => {
      link.addEventListener('click',event => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        const field = dialog.querySelector('[data-fpr-number]');
        dialog.querySelector('form').reset();
        dialog.querySelector('[data-case-summary]').textContent = link.dataset.incident+
          ' · Current FPR '+(link.dataset.number || 'unrecorded');
        field.name = 'fpr_'+link.dataset.fprEdit;
        field.value = link.dataset.number;
        dialog.querySelector('[name=revision]').value = link.dataset.revision;
        dialog.showModal();
        field.focus();
      });
    });
  }
  const rows = [...selection.querySelectorAll('[data-select-row]')];
  const all = selection.querySelector('[data-select-all]');
  const submit = selection.querySelector('[data-export-selected]');
  const count = selection.querySelector('[data-selected-count]');

  const review = selection.querySelector('[data-review-fpr]');
  const info = selection.querySelector('[data-selection-info]');
  const previous = () => [...selection.querySelectorAll('[data-off-page]')];
  const selectionState = () => {
    const offPage = previous().length;
    const onPage = rows.filter(row => row.checked).length;
    const total = offPage + onPage;
    count.textContent = String(total);
    submit.disabled = review.disabled = total === 0 || total > 100;
    all.disabled = rows.length === 0;
    all.checked = onPage > 0 && onPage === rows.length;
    all.indeterminate = onPage > 0 && onPage < rows.length;
    info.textContent = total > 100 ? 'Choose at most 100 sessions. Deselect rows to continue.' :
      onPage+' on this page, '+offPage+' elsewhere. Limit 100. Applying filters clears selection.';
    selection.querySelectorAll('[data-page]').forEach(btn => {btn.disabled = total > 100;});
  };
  all.addEventListener('change', () => {
    rows.forEach(row => {row.checked = all.checked;});
    selectionState();
  });
  selection.querySelector('[data-clear-selection]').addEventListener('click',()=>{
    previous().forEach(el=>el.remove());
    rows.forEach(row=>{row.checked=false;});
    selectionState();
  });
  selection.querySelectorAll('[data-parent]').forEach(button=>{
    button.addEventListener('click',()=>{
      const hide = button.getAttribute('aria-expanded')==='true';
      button.setAttribute('aria-expanded',String(!hide));
      rows.filter(el=>el.dataset.item===button.dataset.parent).forEach(el=>{el.closest('tr').hidden=hide;});
    });
  });
  rows.forEach(row=>row.addEventListener('change',selectionState));
  window.addEventListener('pageshow',selectionState);
  selectionState();
})();
