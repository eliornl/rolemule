import { getApiBase, getAuthToken } from '../shared/auth';
import { redirectIfUnauthorized } from '../shared/api';
import { el } from './dom';
import { setUserHasPassword } from './state-access';
import type { UserProfilePayload } from './types';

export async function loadAccountStatus(): Promise<void> {
  try {
    const response = await fetch(`${getApiBase()}/profile/`, {
      headers: { Authorization: `Bearer ${getAuthToken()}` },
    });
    redirectIfUnauthorized(response);
    if (!response.ok) {
      const ps = el('passwordSection');
      if (ps) ps.style.display = 'block';
      return;
    }
    const data = (await response.json()) as UserProfilePayload;
    const userInfo = data.user_info || {};
    const hasPassword =
      userInfo.auth_method === 'local' || Boolean(userInfo.has_password);
    setUserHasPassword(hasPassword);
    const passwordSection = el('passwordSection');
    if (passwordSection) {
      passwordSection.style.display = hasPassword ? 'block' : 'none';
    }
  } catch (error) {
    console.error('Error loading account status:', error);
    const ps = el('passwordSection');
    if (ps) ps.style.display = 'block';
  }
}
