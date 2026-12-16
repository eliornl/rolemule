import { VALIDATION_RULES } from './state';
import { getSkills } from './state-access';
import {
  validateBasicInfo,
  validateCareerPreferences,
  validateEducation,
  validateWorkExperience,
} from './validation';
import { escapeHtml } from '../shared/dom-security';

/**
 * Renders the passive completion checklist shown on the final step.
 * Validators run silently: arriving at step 5 must not pop the error
 * alert (or mark fields invalid) for sections that are simply not
 * filled in yet — errors are only shown on Next/Complete attempts.
 * Returns whether Career Preferences is currently complete.
 */
export function updateCompletionSummary(): boolean {
  const container = document.getElementById('completion-items');
  if (!container) return false;

  container.innerHTML = '';

  const careerPreferencesCompleted = validateCareerPreferences({ silent: true });

  const items = [
    { name: 'Basic Information', completed: validateBasicInfo({ silent: true }) },
    { name: 'Work Experience', completed: validateWorkExperience({ silent: true }) },
    { name: 'Education', completed: validateEducation({ silent: true }) },
    {
      name: 'Skills',
      completed: getSkills().length >= VALIDATION_RULES.MIN_SKILLS,
    },
    { name: 'Career Preferences', completed: careerPreferencesCompleted },
  ];

  items.forEach((item) => {
    const div = document.createElement('div');
    div.className = 'completion-item';
    div.innerHTML = `
        <span>${escapeHtml(item.name)}</span>
        <span class="completion-status">
            ${item.completed ? '<i class="fas fa-check text-success"></i> Complete' : '<i class="fas fa-times text-danger"></i> Incomplete'}
        </span>
    `;
    container.appendChild(div);
  });

  return careerPreferencesCompleted;
}
