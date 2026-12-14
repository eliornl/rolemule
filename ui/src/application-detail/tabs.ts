export function switchTab(tabId: string | null | undefined): void {
  if (!tabId) return;
  document.querySelectorAll('.page-tab').forEach((btn) => {
    const el = btn as HTMLElement;
    const selected = el.dataset.tab === tabId;
    el.classList.toggle('active', selected);
    el.setAttribute('aria-selected', String(selected));
    el.tabIndex = selected ? 0 : -1;
  });
  document.querySelectorAll('.tab-pane').forEach((pane) => {
    pane.classList.toggle('active', pane.id === `pane-${tabId}`);
    pane.setAttribute('aria-hidden', String(pane.id !== `pane-${tabId}`));
  });
}

export function switchSubTab(
  parentId: string | null | undefined,
  subTabId: string | null | undefined,
): void {
  if (!parentId || !subTabId) return;
  const parent =
    document.getElementById(`pane-${parentId}`) ||
    document.getElementById(`${parentId}Content`);
  if (!parent) return;
  parent.querySelectorAll(`.sub-tabs[data-parent="${parentId}"] .sub-tab`).forEach((btn) => {
    const el = btn as HTMLElement;
    const selected = el.dataset.subtab === subTabId;
    el.classList.toggle('active', selected);
    el.setAttribute('aria-selected', String(selected));
    el.tabIndex = selected ? 0 : -1;
  });
  parent.querySelectorAll('.sub-pane').forEach((pane) => {
    pane.classList.toggle('active', pane.id === `sub-${parentId}-${subTabId}`);
  });
}
