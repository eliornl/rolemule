import { getApiBase, getAuthToken } from '../shared/auth';
import { redirectIfUnauthorized } from '../shared/api';
import { showAlert } from './notify';

export async function handleResumeUpload(input: HTMLInputElement): Promise<void> {
  const file = input.files?.[0];
  if (!file) return;

  const ext = `.${file.name.split('.').pop()?.toLowerCase() ?? ''}`;
  if (ext === '.doc') {
    showAlert(
      'Older Word (.doc) files are not supported. Save as .docx or PDF, then upload again.',
      'danger',
    );
    input.value = '';
    return;
  }
  if (!['.pdf', '.docx', '.txt'].includes(ext)) {
    showAlert('Please upload a PDF, Word (.docx), or TXT file.', 'danger');
    input.value = '';
    return;
  }
  // Server caps files and the whole multipart body at 10 MiB — leave
  // overhead headroom so near-limit files don't 413 opaquely.
  if (file.size > 10 * 1024 * 1024 - 64 * 1024) {
    showAlert('File size must be less than 10MB.', 'danger');
    input.value = '';
    return;
  }

  const formData = new FormData();
  formData.append('resume', file);
  showAlert('Parsing your resume...', 'info', { loading: true });

  try {
    const response = await fetch(`${getApiBase()}/profile/parse-resume`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${getAuthToken()}` },
      body: formData,
    });
    redirectIfUnauthorized(response);
    if (response.ok) {
      const result = (await response.json()) as {
        success?: boolean;
        message?: string;
        data?: unknown;
      };
      if (result.success) {
        showAlert('Resume parsed! Redirecting to update your profile...', 'success');
        if (result.data != null) {
          sessionStorage.setItem('parsedResumeData', JSON.stringify(result.data));
        }
        window.setTimeout(() => {
          window.location.href = '/profile/setup?edit=true&fromResume=true';
        }, 1500);
      } else {
        throw new Error(result.message || 'Failed to parse resume');
      }
    } else {
      const errorData = (await response.json()) as { message?: string; detail?: string };
      throw new Error(errorData.message || errorData.detail || 'Failed to parse resume');
    }
  } catch (error) {
    const err = error as Error;
    console.error('Error uploading resume:', err);
    showAlert(err.message || 'Error parsing resume. Please try again.', 'danger');
  }
  input.value = '';
}

export async function deleteStoredResume(): Promise<void> {
  const showConfirm = window.showConfirm;
  if (!showConfirm) return; // fail closed: never delete without confirmation
  if (showConfirm) {
    const confirmed = await showConfirm({
      title: 'Delete Stored Resume',
      message: 'This permanently deletes the resume file stored on this instance. Your parsed profile fields stay as they are.',
      confirmText: 'Delete Resume',
      type: 'danger',
    });
    if (!confirmed) return;
  }
  try {
    const response = await fetch(`${getApiBase()}/profile/resume`, {
      method: 'DELETE',
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(response);
    if (response.status === 404) {
      showAlert('No stored resume to delete.', 'info');
      return;
    }
    if (!response.ok) throw new Error('Failed to delete stored resume');
    showAlert('Stored resume deleted.', 'success');
  } catch (error) {
    const err = error as Error;
    console.error('Error deleting stored resume:', err);
    showAlert(err.message || 'Could not delete stored resume.', 'danger');
  }
}
