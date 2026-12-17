import { ApiError, errorMessage } from './transport';

export type IdentityState = 'checking' | 'guest' | 'expired' | 'network' | 'ready';

export interface IdentityView {
  identity: IdentityState;
  identityTitle: string;
  identityError: string;
}

const TITLES: Record<IdentityState, string> = {
  checking: '正在确认登录状态…',
  guest: '请先登录',
  expired: '登录凭据已失效，请重新登录',
  network: '身份确认未完成',
  ready: ''
};

export function identityView(identity: IdentityState, identityError = ''): IdentityView {
  return { identity, identityTitle: TITLES[identity], identityError };
}

export function identityOutcome(hadCredential: boolean, error?: unknown): IdentityView {
  if (error === undefined || error === null)
    return identityView(hadCredential ? 'expired' : 'guest');
  if (error instanceof ApiError && [401, 403].includes(error.status))
    return identityView('expired', errorMessage(error));
  return identityView('network', `身份确认失败：${errorMessage(error)}`);
}

export function shouldPromptLogin(identity: IdentityState): boolean {
  return identity === 'guest' || identity === 'expired';
}
