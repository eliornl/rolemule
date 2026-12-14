// @vitest-environment happy-dom
import { describe, it, expect, beforeEach } from 'vitest';
import { switchTab, switchSubTab } from './tabs';

describe('switchTab aria state', () => {
  beforeEach(() => {
    document.body.innerHTML = `
      <div role="tablist">
        <button class="page-tab active" data-tab="fit" role="tab" aria-selected="true" tabindex="0">Fit</button>
        <button class="page-tab" data-tab="cover" role="tab" aria-selected="false" tabindex="-1">Cover</button>
      </div>
      <div class="tab-pane active" id="pane-fit" role="tabpanel"></div>
      <div class="tab-pane" id="pane-cover" role="tabpanel"></div>`;
  });

  it('moves active class + aria-selected + roving tabindex', () => {
    switchTab('cover');
    const tabs = document.querySelectorAll<HTMLElement>('.page-tab');
    expect(tabs[0]!.classList.contains('active')).toBe(false);
    expect(tabs[0]!.getAttribute('aria-selected')).toBe('false');
    expect(tabs[0]!.tabIndex).toBe(-1);
    expect(tabs[1]!.classList.contains('active')).toBe(true);
    expect(tabs[1]!.getAttribute('aria-selected')).toBe('true');
    expect(tabs[1]!.tabIndex).toBe(0);
  });

  it('toggles pane visibility + aria-hidden', () => {
    switchTab('cover');
    expect(document.getElementById('pane-cover')!.classList.contains('active')).toBe(true);
    expect(document.getElementById('pane-fit')!.getAttribute('aria-hidden')).toBe('true');
    expect(document.getElementById('pane-cover')!.getAttribute('aria-hidden')).toBe('false');
  });

  it('is a no-op for empty tab ids', () => {
    switchTab(null);
    switchTab(undefined);
    expect(document.querySelector('.page-tab.active')?.getAttribute('data-tab')).toBe('fit');
  });
});

describe('switchSubTab', () => {
  it('activates the requested sub-pane', () => {
    document.body.innerHTML = `
      <div id="pane-interview">
        <div class="sub-tabs" data-parent="interview">
          <button class="sub-tab active" data-subtab="process">Process</button>
          <button class="sub-tab" data-subtab="questions">Questions</button>
        </div>
        <div class="sub-pane active" id="sub-interview-process"></div>
        <div class="sub-pane" id="sub-interview-questions"></div>
      </div>`;
    switchSubTab('interview', 'questions');
    expect(document.getElementById('sub-interview-questions')!.classList.contains('active')).toBe(true);
    expect(document.getElementById('sub-interview-process')!.classList.contains('active')).toBe(false);
  });
});
