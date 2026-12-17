import { api } from '../../core/api';
import { auth } from '../../core/auth';
import {
  albumView,
  fetchIntelligenceFeed,
  fetchMemoryAlbums,
  fetchSocialFeed,
  normalizeSearchQuery,
  recommendedCard,
  refreshProfile,
  searchByNaturalLanguage,
  socialCard
} from '../../core/intelligence';
import { selectTab } from '../../core/leave';
import { cacheRemoteMedia } from '../../core/media';
import { Pager, listQuery } from '../../core/paging';
import { publicCard } from '../../core/presentation';
import { goLogin } from '../../core/source';
import { ApiError, errorMessage } from '../../core/transport';
import {
  AiSearchParsed,
  InputEvent,
  PageResult,
  RecommendedWorkCard,
  SocialSummary,
  SocialWorkCard,
  Tag,
  TapEvent,
  UserProfileView,
  WorkCard
} from '../../core/types';

type PublicCard = ReturnType<typeof publicCard>;
type RecommendedCard = ReturnType<typeof recommendedCard>;
type HomeCard = PublicCard &
  Partial<
    Pick<
      RecommendedCard,
      'push_reason' | 'matched_group' | 'matched_tags' | 'semantic_expanded' | 'pushBadge'
    >
  >;
type AlbumCard = ReturnType<typeof albumView>;
interface TagGroupDisplay {
  name: string;
  tagsText: string;
  description: string;
}

Page({
  data: {
    view: 'reel' as 'reel' | 'list',
    current: 0,
    date: '',
    selectedTags: [] as string[],
    tags: [] as (Tag & { checked: boolean })[],
    showTags: false,
    tagLoading: false,
    tagError: '',
    list: [] as HomeCard[],
    loading: false,
    error: '',
    total: 0,
    done: false,
    username: '',
    skeletons: [1, 2, 3],
    mediaFailures: {} as Record<string, boolean>,
    resolvedCovers: {} as Record<number, string>,
    feedMode: 'latest' as 'latest' | 'recommended' | 'friends',
    feedAuthMode: 'guest' as 'personalized' | 'guest',
    socialScope: 'all' as 'all' | 'friends',
    socialSummary: null as SocialSummary | null,
    socialOpen: false,
    profile: null as UserProfileView | null,
    profileOpen: true,
    profileRefreshing: false,
    profileError: '',
    displayGroups: [] as TagGroupDisplay[],
    showSearch: false,
    searchQuery: '',
    searchLoading: false,
    searchError: '',
    searchActive: false,
    searchEngine: 'fallback' as 'llm' | 'fallback',
    searchParsed: null as AiSearchParsed | null,
    searchExpandedTags: [] as string[],
    searchDateLabel: '',
    searchHints: ['上周校运会和校园跑的照片', '最近的校园晚霞风景', '图书馆与社团活动'],
    showAlbums: false,
    albums: [] as AlbumCard[],
    albumsLoading: false,
    albumsError: ''
  },
  pager: null as Pager<WorkCard> | null,
  recommendedWorks: [] as RecommendedWorkCard[],
  socialWorks: [] as SocialWorkCard[],
  searchWorks: [] as WorkCard[],
  feedSeq: 0,
  searchSeq: 0,
  getPager(): Pager<WorkCard> {
    if (!this.pager) this.pager = new Pager<WorkCard>(10);
    return this.pager;
  },
  onLoad() {
    this.pager = new Pager<WorkCard>(10);
  },
  onShow() {
    selectTab(this, 'home');
    if (!this.data.searchActive) {
      if (this.data.feedMode === 'recommended') void this.loadRecommended();
      else if (this.data.feedMode === 'friends') void this.loadFriends();
      else if (this.getPager().list.length) void this.softRefresh();
      else this.refresh();
    }
    void this.loadTags();
    void auth
      .confirm()
      .then(user => this.setData({ username: user?.username || '' }))
      .catch(() => this.setData({ username: '' }));
  },
  onUnload() {
    this.feedSeq++;
    this.searchSeq++;
    this.getPager().reset();
  },
  onPullDownRefresh() {
    if (this.data.searchActive) {
      void this.runAiSearch().finally(() => wx.stopPullDownRefresh());
      return;
    }
    if (this.data.feedMode === 'recommended') {
      void this.loadRecommended().finally(() => wx.stopPullDownRefresh());
      return;
    }
    if (this.data.feedMode === 'friends') {
      void this.loadFriends().finally(() => wx.stopPullDownRefresh());
      return;
    }
    if (this.getPager().list.length) void this.softRefresh();
    else this.refresh();
  },
  onReachBottom() {
    if (this.data.feedMode === 'latest' && !this.data.searchActive) void this.loadMore();
  },
  sync() {
    if (this.data.searchActive || this.data.feedMode !== 'latest') return;
    const pager = this.getPager();
    const resolved = this.data.resolvedCovers;
    const list: HomeCard[] = pager.list.map(work => {
      const card = publicCard(work);
      return resolved[work.id] ? { ...card, cover: resolved[work.id] } : card;
    });
    this.setData({
      list,
      current: Math.min(this.data.current, Math.max(list.length - 1, 0)),
      total: pager.total,
      loading: pager.loading,
      error: pager.error,
      done: pager.done
    });
  },
  syncRecommended() {
    if (this.data.searchActive || this.data.feedMode !== 'recommended') return;
    const resolved = this.data.resolvedCovers;
    const list: HomeCard[] = this.recommendedWorks.map(work => {
      const card = recommendedCard(work);
      return resolved[work.id] ? { ...card, cover: resolved[work.id] } : card;
    });
    this.setData({
      list,
      current: Math.min(this.data.current, Math.max(list.length - 1, 0)),
      total: list.length,
      loading: false,
      done: true
    });
  },
  syncSearch() {
    if (!this.data.searchActive) return;
    const resolved = this.data.resolvedCovers;
    const list: HomeCard[] = this.searchWorks.map(work => {
      const card = publicCard(work);
      return resolved[work.id] ? { ...card, cover: resolved[work.id] } : card;
    });
    this.setData({
      list,
      current: Math.min(this.data.current, Math.max(list.length - 1, 0)),
      total: list.length,
      loading: false,
      done: true
    });
  },
  syncFriends() {
    if (this.data.searchActive || this.data.feedMode !== 'friends') return;
    const resolved = this.data.resolvedCovers;
    const list: HomeCard[] = this.socialWorks.map(work => {
      const card = socialCard(work);
      return resolved[work.id] ? { ...card, cover: resolved[work.id] } : card;
    });
    this.setData({
      list,
      current: Math.min(this.data.current, Math.max(list.length - 1, 0)),
      total: list.length,
      loading: false,
      done: true
    });
  },
  syncActiveView() {
    if (this.data.searchActive) this.syncSearch();
    else if (this.data.feedMode === 'recommended') this.syncRecommended();
    else if (this.data.feedMode === 'friends') this.syncFriends();
    else this.sync();
  },
  refresh() {
    this.getPager().reset();
    this.setData({ mediaFailures: {}, resolvedCovers: {} });
    this.sync();
    void this.loadMore();
  },
  async softRefresh() {
    const pager = this.getPager();
    const ticket = pager.reload();
    if (!ticket) {
      wx.stopPullDownRefresh();
      return;
    }
    this.sync();
    try {
      pager.resolve(
        ticket,
        await api<PageResult<WorkCard>>(
          '/api/works?' + listQuery(this.data.date, this.data.selectedTags, 1)
        )
      );
    } catch (error) {
      pager.reject(ticket, errorMessage(error));
    } finally {
      this.sync();
      wx.stopPullDownRefresh();
    }
  },
  retry() {
    if (this.data.searchActive) {
      void this.runAiSearch();
      return;
    }
    if (this.data.feedMode === 'recommended') {
      void this.loadRecommended();
      return;
    }
    if (this.data.feedMode === 'friends') {
      void this.loadFriends();
      return;
    }
    if (this.getPager().list.length) void this.softRefresh();
    else this.refresh();
  },
  async loadMore() {
    if (this.data.feedMode !== 'latest' || this.data.searchActive) return;
    const pager = this.getPager();
    const ticket = pager.begin();
    if (!ticket) return;
    this.sync();
    try {
      pager.resolve(
        ticket,
        await api<PageResult<WorkCard>>(
          '/api/works?' + listQuery(this.data.date, this.data.selectedTags, ticket.page)
        )
      );
    } catch (error) {
      pager.reject(ticket, errorMessage(error));
    } finally {
      this.sync();
      wx.stopPullDownRefresh();
    }
  },
  async loadTags() {
    this.setData({ tagLoading: true, tagError: '' });
    try {
      const tags = await api<Tag[]>('/api/tags');
      this.setData({
        tags: tags.map(tag => ({ ...tag, checked: this.data.selectedTags.includes(tag.name) }))
      });
    } catch (error) {
      this.setData({ tagError: errorMessage(error) });
    } finally {
      this.setData({ tagLoading: false });
    }
  },
  switchFeedMode(event: TapEvent) {
    const raw = event.currentTarget.dataset.value;
    const mode = raw === 'recommended' ? 'recommended' : raw === 'friends' ? 'friends' : 'latest';
    if (mode === this.data.feedMode && !this.data.searchActive) return;
    this.searchSeq++;
    this.setData({
      feedMode: mode,
      showSearch: false,
      searchActive: false,
      searchParsed: null,
      searchExpandedTags: [],
      searchDateLabel: '',
      searchError: '',
      showTags: false,
      showAlbums: false,
      error: ''
    });
    if (mode === 'recommended') {
      void this.loadRecommended();
    } else if (mode === 'friends') {
      void this.loadFriends();
    } else if (this.getPager().list.length) {
      this.sync();
    } else {
      this.refresh();
    }
  },
  toggleSocial() {
    this.setData({ socialOpen: !this.data.socialOpen });
  },
  switchSocialScope(event: TapEvent) {
    const scope = event.currentTarget.dataset.value === 'friends' ? 'friends' : 'all';
    if (scope === this.data.socialScope && !this.data.loading) return;
    this.setData({ socialScope: scope });
    if (this.data.feedMode === 'friends' && !this.data.searchActive) {
      void this.loadFriends();
    }
  },
  async loadFriends() {
    const seq = ++this.feedSeq;
    this.setData({ loading: true, error: '' });
    try {
      const user = await auth.confirm().catch(() => null);
      if (seq !== this.feedSeq || this.data.feedMode !== 'friends' || this.data.searchActive)
        return;
      this.setData({ username: user?.username || '' });
      const result = await fetchSocialFeed(Boolean(user), this.data.socialScope);
      if (seq !== this.feedSeq || this.data.feedMode !== 'friends' || this.data.searchActive)
        return;
      this.socialWorks = result.list || [];
      const resolved = this.data.resolvedCovers;
      const list: HomeCard[] = this.socialWorks.map(work => {
        const card = socialCard(work);
        return resolved[work.id] ? { ...card, cover: resolved[work.id] } : card;
      });
      this.setData({
        socialSummary: result.summary,
        list,
        total: result.total,
        current: 0,
        loading: false,
        error: '',
        done: true
      });
    } catch (error) {
      if (seq !== this.feedSeq || this.data.feedMode !== 'friends' || this.data.searchActive)
        return;
      if (error instanceof ApiError && error.status === 401) {
        this.setData({ username: '', socialSummary: null });
      }
      this.setData({ loading: false, error: errorMessage(error) });
    }
  },
  async loadRecommended() {
    const seq = ++this.feedSeq;
    this.setData({ loading: true, error: '', profileError: '' });
    try {
      const user = await auth.confirm().catch(() => null);
      if (seq !== this.feedSeq || this.data.feedMode !== 'recommended' || this.data.searchActive)
        return;
      this.setData({ username: user?.username || '' });
      const result = await fetchIntelligenceFeed(Boolean(user));
      if (seq !== this.feedSeq || this.data.feedMode !== 'recommended' || this.data.searchActive)
        return;
      const descByName: Record<string, string> = {};
      for (const group of result.tag_groups || []) {
        descByName[group.name] = group.description || '';
      }
      const profileGroups = result.profile?.tag_groups || [];
      const displayGroups: TagGroupDisplay[] = profileGroups.length
        ? profileGroups.map(group => ({
            name: group.group,
            tagsText: group.tags.join(' · '),
            description: descByName[group.group] || ''
          }))
        : (result.tag_groups || []).map(group => ({
            name: group.name,
            tagsText: group.tags.join(' · '),
            description: group.description || ''
          }));
      this.recommendedWorks = result.list || [];
      const resolved = this.data.resolvedCovers;
      const list: HomeCard[] = this.recommendedWorks.map(work => {
        const card = recommendedCard(work);
        return resolved[work.id] ? { ...card, cover: resolved[work.id] } : card;
      });
      this.setData({
        feedAuthMode: result.mode,
        profile: result.profile,
        displayGroups,
        list,
        total: result.total,
        current: 0,
        loading: false,
        error: '',
        done: true
      });
    } catch (error) {
      if (seq !== this.feedSeq || this.data.feedMode !== 'recommended' || this.data.searchActive)
        return;
      if (error instanceof ApiError && error.status === 401) {
        this.setData({ username: '' });
      }
      this.setData({ loading: false, error: errorMessage(error) });
    }
  },
  toggleProfile() {
    this.setData({ profileOpen: !this.data.profileOpen });
  },
  async onRefreshProfile() {
    if (this.data.profileRefreshing) return;
    this.setData({ profileRefreshing: true, profileError: '' });
    try {
      const user = await auth.confirm();
      if (!user) {
        this.setData({ username: '', profileRefreshing: false });
        goLogin({ page: 'home' });
        return;
      }
      await refreshProfile({ source: { page: 'home' } });
      wx.showToast({ title: '画像已刷新', icon: 'none' });
      await this.loadRecommended();
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) this.setData({ username: '' });
      this.setData({ profileError: errorMessage(error) });
    } finally {
      this.setData({ profileRefreshing: false });
    }
  },
  toggleSearch() {
    if (this.data.showSearch) {
      if (this.data.searchActive) this.exitAiSearch();
      this.setData({ showSearch: false, searchError: '' });
    } else {
      this.setData({ showSearch: true, showTags: false, showAlbums: false, searchError: '' });
    }
  },
  searchInput(event: InputEvent) {
    this.setData({ searchQuery: event.detail.value, searchError: '' });
  },
  useSearchHint(event: TapEvent) {
    const query = event.currentTarget.dataset.value || '';
    if (!query || this.data.searchLoading) return;
    this.setData({ searchQuery: query, searchError: '' });
    void this.runAiSearch();
  },
  async runAiSearch() {
    const normalized = normalizeSearchQuery(this.data.searchQuery);
    if (!normalized) {
      this.setData({ searchError: '请输入想搜索的校园画面或关键词' });
      return;
    }
    const seq = ++this.searchSeq;
    this.setData({
      searchQuery: normalized,
      searchLoading: true,
      searchError: '',
      loading: true,
      error: ''
    });
    try {
      const result = await searchByNaturalLanguage(normalized);
      if (seq !== this.searchSeq) return;
      const parsed = result.parsed;
      const expanded = Array.from(
        new Set([...(parsed.expanded_tags || []), ...(parsed.tags || [])])
      );
      const searchDateLabel =
        parsed.date_from && parsed.date_to
          ? parsed.date_from === parsed.date_to
            ? parsed.date_from
            : `${parsed.date_from} ~ ${parsed.date_to}`
          : parsed.date_from
            ? `${parsed.date_from} 起`
            : parsed.date_to
              ? `截至 ${parsed.date_to}`
              : '';
      this.searchWorks = result.list || [];
      const resolved = this.data.resolvedCovers;
      const list: HomeCard[] = this.searchWorks.map(work => {
        const card = publicCard(work);
        return resolved[work.id] ? { ...card, cover: resolved[work.id] } : card;
      });
      this.setData({
        searchActive: true,
        showSearch: true,
        searchEngine: result.engine,
        searchParsed: parsed,
        searchExpandedTags: expanded,
        searchDateLabel,
        list,
        total: result.total,
        current: 0,
        loading: false,
        error: '',
        done: true
      });
    } catch (error) {
      if (seq !== this.searchSeq) return;
      this.setData({ loading: false, searchError: errorMessage(error) });
    } finally {
      if (seq === this.searchSeq) this.setData({ searchLoading: false });
    }
  },
  exitAiSearch() {
    this.searchSeq++;
    this.searchWorks = [];
    this.setData({
      showSearch: false,
      searchActive: false,
      searchParsed: null,
      searchExpandedTags: [],
      searchDateLabel: '',
      searchError: '',
      error: ''
    });
    if (this.data.feedMode === 'recommended') {
      if (this.recommendedWorks.length) this.syncRecommended();
      else void this.loadRecommended();
    } else if (this.data.feedMode === 'friends') {
      if (this.socialWorks.length) this.syncFriends();
      else void this.loadFriends();
    } else if (this.getPager().list.length) {
      this.sync();
    } else {
      this.refresh();
    }
  },
  toggleAlbums() {
    const next = !this.data.showAlbums;
    this.setData({
      showAlbums: next,
      showTags: next ? false : this.data.showTags,
      showSearch: next ? false : this.data.showSearch
    });
    if (next && !this.data.albums.length && !this.data.albumsLoading) {
      void this.loadAlbums();
    }
  },
  async loadAlbums() {
    if (this.data.albumsLoading) return;
    this.setData({ albumsLoading: true, albumsError: '' });
    try {
      const result = await fetchMemoryAlbums();
      this.setData({ albums: (result.albums || []).map(albumView) });
    } catch (error) {
      this.setData({ albumsError: errorMessage(error) });
    } finally {
      this.setData({ albumsLoading: false });
    }
  },
  chooseDate(event: InputEvent) {
    this.searchSeq++;
    this.setData({
      date: event.detail.value,
      feedMode: 'latest',
      searchActive: false,
      showAlbums: false
    });
    this.refresh();
  },
  clearDate() {
    this.setData({ date: '' });
    this.refresh();
  },
  clearFilters() {
    this.searchSeq++;
    this.setData({
      date: '',
      selectedTags: [],
      tags: this.data.tags.map(tag => ({ ...tag, checked: false })),
      feedMode: 'latest',
      searchActive: false,
      searchParsed: null,
      searchExpandedTags: [],
      searchDateLabel: ''
    });
    this.refresh();
  },
  toggleTags() {
    const next = !this.data.showTags;
    this.setData({ showTags: next, showAlbums: next ? false : this.data.showAlbums });
  },
  changeTags(event: WechatMiniprogram.CustomEvent<{ value: string[] }>) {
    const names = event.detail.value;
    this.searchSeq++;
    this.setData({
      selectedTags: names,
      tags: this.data.tags.map(tag => ({ ...tag, checked: names.includes(tag.name) })),
      feedMode: 'latest',
      searchActive: false,
      showAlbums: false
    });
    this.refresh();
  },
  removeTag(event: TapEvent) {
    const names = this.data.selectedTags.filter(tag => tag !== event.currentTarget.dataset.value);
    this.setData({
      selectedTags: names,
      tags: this.data.tags.map(tag => ({ ...tag, checked: names.includes(tag.name) }))
    });
    this.refresh();
  },
  toggleView() {
    this.setData({ view: this.data.view === 'reel' ? 'list' : 'reel' });
  },
  swipe(event: WechatMiniprogram.CustomEvent<{ current: number }>) {
    const current = event.detail.current;
    const pager = this.getPager();
    this.setData({ current });
    if (
      this.data.feedMode === 'latest' &&
      !this.data.searchActive &&
      current >= pager.list.length - 2 &&
      !pager.done &&
      !pager.loading
    ) {
      void this.loadMore();
    }
  },
  open(event: TapEvent) {
    wx.navigateTo({ url: `/pages/detail/index?id=${event.currentTarget.dataset.id}` });
  },
  login() {
    goLogin({ page: 'home' });
  },
  imageError(event: TapEvent) {
    const id = Number(event.currentTarget.dataset.id);
    const card = this.data.list.find(item => item.id === id);
    if (!card?.cover || this.data.resolvedCovers[id]) {
      this.setData({ [`mediaFailures.${id}`]: true });
      return;
    }
    void cacheRemoteMedia(card.cover)
      .then(path => {
        this.setData({ [`resolvedCovers.${id}`]: path, [`mediaFailures.${id}`]: false }, () =>
          this.syncActiveView()
        );
      })
      .catch(() => this.setData({ [`mediaFailures.${id}`]: true }));
  },
  retryImage(event: TapEvent) {
    const id = Number(event.currentTarget.dataset.id);
    this.setData({ [`mediaFailures.${id}`]: false, [`resolvedCovers.${id}`]: '' }, () =>
      this.syncActiveView()
    );
  }
});
