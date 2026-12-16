import { debounce, readSalaryField } from './utils';
import { initializeResumeUpload } from './resume-upload';
import { addSkill } from './skills';
import { addWorkExperience } from './work-experience';
import { addEducation } from './education';
import { educationContainer, errorAlert, experienceContainer } from './dom';
import { hideAlerts } from './alerts';
import { updateCompletionSummary } from './completion-summary';

export function initializeEventListeners(): void {
  // Keyboard activation for div-based "add entry" buttons (role=button):
  // Enter/Space triggers the same click path mouse users get.
  ['add-experience-btn', 'add-education-btn'].forEach((id) => {
    document.getElementById(id)?.addEventListener('keydown', (e) => {
      const ev = e as KeyboardEvent;
      if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        (ev.currentTarget as HTMLElement).click();
      }
    });
  });
  initializeResumeUpload();

  // Wizard sections are <form>s for semantics only — never submit natively
  // (Enter in a text field would reload and lose unsaved step state).
  document.querySelectorAll('form').forEach((form) => {
    form.addEventListener('submit', (e) => e.preventDefault());
  });

  const skillsInput = document.getElementById(
    'skills-input',
  ) as HTMLInputElement | null;
  skillsInput?.addEventListener('keypress', function (e: KeyboardEvent) {
    if (e.key === 'Enter') {
      e.preventDefault();
      addSkill(this.value.trim());
      this.value = '';
    }
  });

  const debouncedSalaryValidate = debounce(() => {
    const minEl = document.getElementById(
      'min-salary',
    ) as HTMLInputElement | null;
    const maxEl = document.getElementById(
      'max-salary',
    ) as HTMLInputElement | null;
    const min = readSalaryField(minEl);
    const max = readSalaryField(maxEl);
    if (maxEl && max > 0 && min > 0 && max <= min) {
      maxEl.setCustomValidity(
        'Maximum salary must be greater than minimum salary.',
      );
    } else if (maxEl) {
      maxEl.setCustomValidity('');
    }
  }, 300);

  ['min-salary', 'max-salary'].forEach((id) => {
    const salaryInput = document.getElementById(id) as HTMLInputElement | null;
    salaryInput?.addEventListener('input', debouncedSalaryValidate);
    salaryInput?.addEventListener('blur', () => {
      if (!salaryInput) return;
      const n = readSalaryField(salaryInput);
      salaryInput.value = n > 0 ? String(n) : '';
      debouncedSalaryValidate();
    });
  });

  document
    .getElementById('add-experience-btn')
    ?.addEventListener('click', addWorkExperience);

  // Keep the completion summary on step 5 in sync as preferences change.
  // Without this it only reflected the state from when the step was first
  // shown, so selecting every required option still left Career
  // Preferences marked Incomplete. When a previously shown
  // career-preferences error is resolved, clear it too.
  const careerPreferencesStep = document.getElementById('step-5');
  const refreshCompletionSummary = () => {
    const careerPreferencesComplete = updateCompletionSummary();
    if (
      careerPreferencesComplete &&
      errorAlert &&
      !errorAlert.classList.contains('d-none')
    ) {
      hideAlerts();
    }
  };
  careerPreferencesStep?.addEventListener('change', refreshCompletionSummary);
  careerPreferencesStep?.addEventListener('input', refreshCompletionSummary);

  const noExperienceCheckbox = document.getElementById(
    'no-experience',
  ) as HTMLInputElement | null;
  const addExperienceBtn = document.getElementById('add-experience-btn');
  if (noExperienceCheckbox) {
    noExperienceCheckbox.addEventListener('change', function () {
      const container =
        experienceContainer ||
        document.getElementById('experience-container');
      if (this.checked) {
        if (addExperienceBtn) {
          addExperienceBtn.style.opacity = '0.5';
          addExperienceBtn.style.pointerEvents = 'none';
        }
        if (container) container.style.opacity = '0.5';
      } else {
        if (addExperienceBtn) {
          addExperienceBtn.style.opacity = '1';
          addExperienceBtn.style.pointerEvents = 'auto';
        }
        if (container) container.style.opacity = '1';
      }
    });
  }

  document
    .getElementById('add-education-btn')
    ?.addEventListener('click', addEducation);

  const noEducationCheckbox = document.getElementById(
    'no-education',
  ) as HTMLInputElement | null;
  const addEducationBtn = document.getElementById('add-education-btn');
  if (noEducationCheckbox) {
    noEducationCheckbox.addEventListener('change', function () {
      const ec =
        educationContainer || document.getElementById('education-container');
      if (this.checked) {
        if (addEducationBtn) {
          addEducationBtn.style.opacity = '0.5';
          addEducationBtn.style.pointerEvents = 'none';
        }
        if (ec) ec.style.opacity = '0.5';
      } else {
        if (addEducationBtn) {
          addEducationBtn.style.opacity = '1';
          addEducationBtn.style.pointerEvents = 'auto';
        }
        if (ec) ec.style.opacity = '1';
      }
    });
  }
}
