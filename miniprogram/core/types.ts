export interface UserPublic {
  id: number;
  username: string;
  role: 'user' | 'admin';
}
export interface AuthResult {
  user: UserPublic;
  token: string;
  expires_at: string;
}
export interface MediaPublic {
  id: number;
  kind: 'image' | 'video';
  url: string;
  mime: string;
  size_bytes: number;
  position: number;
}
export interface MyWorkCard {
  id: number;
  title: string;
  summary: string;
  activity_date: string;
  created_at: string;
  status: 'visible' | 'removed';
  media_kind: 'image' | 'video' | 'text' | null;
  cover_url: string | null;
}
export interface WorkCard extends MyWorkCard {
  user: Pick<UserPublic, 'id' | 'username'>;
  rating_avg: number | null;
  rating_count: number;
}
export interface WorkDetail extends WorkCard {
  content: string;
  tags: string[];
  media: MediaPublic[];
}
export interface CommentPublic {
  id: number;
  content: string;
  display_name: string;
  created_at: string;
}
export interface RatingStats {
  rating_avg: number | null;
  rating_count: number;
  my_score: number | null;
}
export interface PageResult<T> {
  list: T[];
  total: number;
  page: number;
  page_size: number;
}
export interface Tag {
  id: number;
  name: string;
}
export interface LocalMedia {
  path: string;
  name: string;
  kind: 'image' | 'video';
  mime: string;
  size: number;
}
export interface ValidationError {
  code: number;
  field: string;
  message: string;
}
export interface WorkForm {
  title: string;
  content: string;
  tags: string[];
  activity_date: string;
  files: LocalMedia[];
  existingMedia: MediaPublic[];
}
export interface Envelope<T> {
  code: number;
  message: string;
  data: T;
}
export type InputEvent = WechatMiniprogram.CustomEvent<{ value: string }>;
export type TapEvent = WechatMiniprogram.CustomEvent<
  Record<string, never>,
  Record<string, never>,
  { id?: number; value?: string; index?: number; score?: number; field?: string }
>;

export interface TagGroupSummary {
  id: number;
  name: string;
  tags: string[];
  description: string;
  source: string;
}
export interface WeightedTag {
  tag: string;
  weight: number;
}
export interface WeightedGroup {
  group: string;
  tags: string[];
  weight: number;
}
export interface UserProfileView {
  user_id?: number;
  persona_label: string;
  summary: string;
  top_tags: WeightedTag[];
  tag_groups: WeightedGroup[];
  patterns: string[];
  source: string;
  updated_at: string;
}
export interface RecommendedWorkCard extends WorkCard {
  push_reason: string;
  match_score: number;
  matched_group: string | null;
  matched_tags: string[];
  semantic_expanded: boolean;
}
export interface IntelligenceFeedResult {
  mode: 'personalized' | 'guest';
  profile: UserProfileView | null;
  tag_groups: TagGroupSummary[];
  list: RecommendedWorkCard[];
  total: number;
}
export interface AiCaptionResult {
  title: string;
  content: string;
  tags: string[];
  engine: 'llm' | 'fallback';
}
export interface AiSearchParsed {
  date_from: string | null;
  date_to: string | null;
  tags: string[];
  expanded_tags: string[];
  tag_groups: string[];
  media_kind: string | null;
  keywords: string[];
  explanation: string;
}
export interface AiSearchResult {
  query: string;
  engine: 'llm' | 'fallback';
  parsed: AiSearchParsed;
  list: WorkCard[];
  total: number;
}
export interface MemoryAlbum {
  slug: string;
  name: string;
  tags: string[];
  work_count: number;
  date_range: string;
  rating_avg: number | null;
  cover_url: string | null;
  summary: string;
  works: WorkCard[];
}
export interface MemoryAlbumsResult {
  albums: MemoryAlbum[];
}
export interface UserRelation {
  target_user_id: number;
  target_username: string;
  following: boolean;
  followed_by: boolean;
  is_friend: boolean;
  relation_label: string;
  follower_count: number;
  following_count: number;
}
export interface SocialPeer {
  id: number;
  username: string;
  is_friend: boolean;
  relation_label: string;
  work_count: number;
}
export interface SocialSummary {
  user_id: number;
  username: string;
  following_count: number;
  follower_count: number;
  friend_count: number;
  friends: SocialPeer[];
  following: SocialPeer[];
}
export interface SocialWorkCard extends WorkCard {
  author_relation: 'friend' | 'following';
  relation_label: string;
}
export interface SocialFeedResult {
  mode: 'following' | 'guest';
  scope: 'all' | 'friends';
  summary: SocialSummary | null;
  list: SocialWorkCard[];
  total: number;
  page: number;
  page_size: number;
}
