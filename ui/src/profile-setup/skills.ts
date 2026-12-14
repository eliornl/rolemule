import { getSkills, setSkills } from './state-access';
import { skillsContainer } from './dom';
import { showError, hideAlerts } from './alerts';

// Mirrors backend SKILL_PATTERN (api/profile.py) — the server rejects
// anything else at save time, so fail fast here instead of losing the
// whole profile save later.
const SKILL_PATTERN = /^[a-zA-Z0-9\s\-\.\+\#\&\(\)\/]+$/;

export function addSkill(skill: string): void {
  const trimmed = skill.trim();
  if (!trimmed) return;
  if (!SKILL_PATTERN.test(trimmed)) {
    showError('Skills may only contain letters, numbers, spaces, and - . + # & ( ) / characters.');
    return;
  }
  hideAlerts();
  const exists = getSkills().some((s) => s.toLowerCase() === trimmed.toLowerCase());
  if (!exists) {
    getSkills().push(trimmed);
    renderSkills();
  }
}

export function removeSkill(skill: string): void {
  setSkills(getSkills().filter((s) => s !== skill));
  renderSkills();
}

export function renderSkills(): void {
  const container =
    skillsContainer || document.getElementById('skills-container');
  if (!container) return;
  container.innerHTML = '';

  getSkills().forEach((skill) => {
    const tag = document.createElement('div');
    tag.className = 'skill-tag';
    const span = document.createElement('span');
    span.textContent = skill;
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'skill-remove';
    btn.setAttribute('aria-label', `Remove skill: ${skill}`);
    btn.innerHTML = '<i class="fas fa-times"></i>';
    btn.addEventListener('click', () => removeSkill(skill));
    tag.appendChild(span);
    tag.appendChild(btn);
    container.appendChild(tag);
  });
}
