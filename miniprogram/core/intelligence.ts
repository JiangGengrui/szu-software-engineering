import { api, ApiOptions } from './api';
import { auth } from './auth';
import { mediaUrl, publicCard } from './presentation';
import { ApiError, send } from './transport';
import {
  AiCaptionResult,
  AiSearchResult,
  IntelligenceFeedResult,
  MemoryAlbum,
  MemoryAlbumsResult,
  RecommendedWorkCard,
  SocialFeedResult,
  SocialSummary,
  SocialWorkCard,
  UserProfileView,
  UserRelation
} from './types';

export interface CaptionPayload {
  media_keys?: string[];
  hint?: string;
  activity_date?: string;
}

export type ProtectedCallOptions = Pick<ApiOptions, 'source' | 'redirect' | 'isCurrent'>;

const AI_REQUEST_TIMEOUT = 30000;

export function normalizeSearchQuery(value: string): string {
  if (typeof value !== 'string') return '';
  const collapsed = value.replace(/[\s\u3000]+/g, ' ').trim();
  return Array.from(collapsed).slice(0, 100).join('').trim();
}

export function recommendedCard(work: RecommendedWorkCard) {
  const base = publicCard(work);
  const pushReason = typeof work.push_reason === 'string' ? work.push_reason.trim() : '';
  const matchedGroup = work.matched_group || null;
  const semanticExpanded = Boolean(work.semantic_expanded);
  const pushBadge =
    semanticExpanded && matchedGroup
      ? `✦ 语义扩展 · ${matchedGroup}`
      : matchedGroup
        ? `✦ ${matchedGroup}`
        : pushReason
          ? '✦ 推送理由'
          : '✦ 校园精选';
  return {
    ...base,
    push_reason: pushReason,
    match_score: Number.isFinite(work.match_score) ? work.match_score : 0,
    matched_group: matchedGroup,
    matched_tags: Array.isArray(work.matched_tags) ? work.matched_tags.slice() : [],
    semantic_expanded: semanticExpanded,
    pushBadge
  };
}

export function albumView(album: MemoryAlbum) {
  const works = Array.isArray(album.works) ? album.works.map(publicCard) : [];
  const ratingText =
    album.rating_avg !== null && Number.isFinite(album.rating_avg)
      ? `${album.rating_avg.toFixed(1)}分`
      : '暂无评分';
  return {
    ...album,
    cover: mediaUrl(album.cover_url),
    works,
    ratingText,
    countText: `${album.work_count} 份记录`
  };
}

function canRedirect(): boolean {
  return typeof getCurrentPages === 'function';
}

export async function fetchIntelligenceFeed(
  authenticated: boolean
): Promise<IntelligenceFeedResult> {
  const token = authenticated ? auth.token() : undefined;
  try {
    return await send<IntelligenceFeedResult>('/api/intelligence/feed', token ? { token } : {});
  } catch (error) {
    if (token && error instanceof ApiError && error.status === 401 && auth.ownsToken(token)) {
      auth.clear();
    }
    throw error;
  }
}

export function refreshProfile(
  options: ProtectedCallOptions = {}
): Promise<{ profile: UserProfileView }> {
  return api<{ profile: UserProfileView }>('/api/intelligence/profile/refresh', {
    method: 'POST',
    protected: true,
    timeout: AI_REQUEST_TIMEOUT,
    source: options.source,
    redirect: options.redirect ?? canRedirect(),
    isCurrent: options.isCurrent
  });
}

export async function searchByNaturalLanguage(query: string): Promise<AiSearchResult> {
  const normalized = normalizeSearchQuery(query);
  if (!normalized) {
    throw new ApiError(400, 1001, '请输入想搜索的校园画面或关键词');
  }
  return api<AiSearchResult>('/api/ai/search', {
    method: 'POST',
    data: { query: normalized },
    timeout: AI_REQUEST_TIMEOUT
  });
}

export function fetchMemoryAlbums(): Promise<MemoryAlbumsResult> {
  return api<MemoryAlbumsResult>('/api/ai/albums', { timeout: AI_REQUEST_TIMEOUT });
}

export function socialCard(work: SocialWorkCard) {
  const base = publicCard(work);
  const isFriend = work.author_relation === 'friend';
  return {
    ...base,
    author_relation: work.author_relation,
    relation_label: work.relation_label || (isFriend ? '互关好友' : '已关注'),
    pushBadge: isFriend ? '⇄ 互关好友' : '✓ 已关注',
    push_reason: isFriend
      ? '来自你的互关好友，第一时间同步 TA 的校园记录'
      : '来自你关注的校园创作者，互关即可成为好友'
  };
}

export async function fetchSocialFeed(
  authenticated: boolean,
  scope: 'all' | 'friends' = 'all'
): Promise<SocialFeedResult> {
  const token = authenticated ? auth.token() : undefined;
  try {
    return await send<SocialFeedResult>(
      `/api/social/feed?scope=${scope}&page=1&page_size=20`,
      token ? { token } : {}
    );
  } catch (error) {
    if (token && error instanceof ApiError && error.status === 401 && auth.ownsToken(token)) {
      auth.clear();
    }
    throw error;
  }
}

export function fetchSocialSummary(options: ProtectedCallOptions = {}): Promise<SocialSummary> {
  return api<SocialSummary>('/api/social/summary', {
    protected: true,
    source: options.source,
    redirect: options.redirect ?? false,
    isCurrent: options.isCurrent
  });
}

export async function fetchUserRelation(
  userId: number,
  authenticated: boolean
): Promise<UserRelation> {
  const token = authenticated ? auth.token() : undefined;
  try {
    return await send<UserRelation>(`/api/users/${userId}/relation`, token ? { token } : {});
  } catch (error) {
    if (token && error instanceof ApiError && error.status === 401 && auth.ownsToken(token)) {
      auth.clear();
    }
    throw error;
  }
}

export function followUser(
  userId: number,
  options: ProtectedCallOptions = {}
): Promise<UserRelation> {
  return api<UserRelation>(`/api/users/${userId}/follow`, {
    method: 'POST',
    protected: true,
    source: options.source,
    redirect: options.redirect ?? canRedirect(),
    isCurrent: options.isCurrent
  });
}

export function unfollowUser(
  userId: number,
  options: ProtectedCallOptions = {}
): Promise<UserRelation> {
  return api<UserRelation>(`/api/users/${userId}/follow`, {
    method: 'DELETE',
    protected: true,
    source: options.source,
    redirect: options.redirect ?? canRedirect(),
    isCurrent: options.isCurrent
  });
}

export function generateCaption(
  payload: CaptionPayload,
  options: ProtectedCallOptions = {}
): Promise<AiCaptionResult> {
  const data: Record<string, unknown> = {};
  if (Array.isArray(payload.media_keys) && payload.media_keys.length) {
    data.media_keys = payload.media_keys;
  }
  if (typeof payload.hint === 'string' && payload.hint.trim()) {
    data.hint = payload.hint.trim();
  }
  if (typeof payload.activity_date === 'string' && payload.activity_date.trim()) {
    data.activity_date = payload.activity_date.trim();
  }
  return api<AiCaptionResult>('/api/ai/caption', {
    method: 'POST',
    protected: true,
    data,
    timeout: AI_REQUEST_TIMEOUT,
    source: options.source,
    redirect: options.redirect ?? canRedirect(),
    isCurrent: options.isCurrent
  });
}
