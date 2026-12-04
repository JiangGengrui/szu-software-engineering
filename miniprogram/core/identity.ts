import { auth, AuthManager } from './auth';
import { errorMessage } from './transport';
import { UserPublic } from './types';

export type IdentityState = 'checking' | 'authenticated' | 'anonymous' | 'expired' | 'offline';
export type IdentityResult =
  | { state: 'authenticated'; user: UserPublic; error: null }
  | { state: 'anonymous' | 'expired'; user: null; error: null }
  | { state: 'offline'; user: null; error: unknown };

// Reads and writes share one confirmation entry point so every page tells apart
// "not signed in", "credential no longer valid" and "network cannot confirm".
export async function confirmIdentity(manager: AuthManager = auth): Promise<IdentityResult> {
  const hadCredential = manager.hasCredential();
  try {
    const user = await manager.confirm();
    if (user) return { state: 'authenticated', user, error: null };
    return { state: hadCredential ? 'expired' : 'anonymous', user: null, error: null };
  } catch (error) {
    return { state: 'offline', user: null, error };
  }
}

export function identityMessage(state: IdentityState, error: unknown): string {
  if (state === 'offline') return `网络异常，暂时无法确认登录状态。${errorMessage(error)}`;
  if (state === 'expired') return '原登录凭据已失效，请重新登录';
  if (state === 'anonymous') return '当前未登录，登录后不会自动提交本次操作';
  return '';
}
