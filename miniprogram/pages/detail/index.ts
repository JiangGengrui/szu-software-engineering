import { api, requireUser } from '../../core/api';
import { auth } from '../../core/auth';
import { cacheRemoteMedia } from '../../core/media';
import { Pager } from '../../core/paging';
import { detailView, displayTime, ratingText, unavailableState } from '../../core/presentation';
import { goLogin, workId } from '../../core/source';
import { errorMessage, unavailableCode } from '../../core/transport';
import { CommentPublic, InputEvent, PageResult, RatingStats, TapEvent, WorkDetail } from '../../core/types';
import { codePoints, trimText, validateComment, validateScore } from '../../core/validation';
Page({
  data: { work: null as WorkDetail | null, loading: true, error: '', unavailable: '', comments: [] as (CommentPublic & { time: string })[], commentsLoading: false, commentsDone: false, commentsError: '', commentError: '', comment: '', commentCount: 0, commentBusy: false, ratingText: '', myScore: null as number | null, score: 0, stars: [1, 2, 3, 4, 5], ratingBusy: false, ratingError: '', loggedIn: false, own: false, mediaError: '', videoHeight: 220 },
  id: 0, generation: 0, ratingGeneration: 0, writeGeneration: 0, scoreEdited: false, pager: new Pager<CommentPublic>(20),
  onLoad(options) { this.id = workId(options.id) || 0; },
  onShow() { void this.load(!!this.data.work); },
  onUnload() { this.generation++; this.ratingGeneration++; this.writeGeneration++; this.pager.reset(); },
  onPullDownRefresh() { void this.reload(); },
  onReachBottom() { void this.loadComments(); },
  stopUnavailable(code: number) { this.generation++; this.ratingGeneration++; this.writeGeneration++; this.pager.reset(); this.setData({ ...unavailableState(code), commentCount: 0, own: false, commentBusy: false, ratingBusy: false, error: '' }); },
  // Pull-down and retry re-check a visible article in place. A full reset is only for
  // the initial load or when no article is on screen, so busy flags owned by writes survive.
  reload() { return this.load(!!this.data.work); },
  async load(quiet: boolean) {
    if (!this.id) { this.stopUnavailable(1004); wx.stopPullDownRefresh(); return; }
    const generation = ++this.generation; this.ratingGeneration++; this.pager.reset();
    // Returning from login or an image preview re-checks the server without unmounting the
    // article, so the reader keeps their scroll position and unsubmitted comment draft.
    if (quiet) {
      this.setData({ error: '', unavailable: '', commentsLoading: false, commentsDone: false, commentsError: '', commentError: '', ratingError: '', mediaError: '' });
    } else {
      this.scoreEdited = false;
      // commentBusy/ratingBusy are owned by the write generation, never reset by reads.
      this.setData({ work: null, loading: true, error: '', unavailable: '', comments: [], commentsLoading: false, commentsDone: false, commentsError: '', commentError: '', ratingError: '', ratingText: '', myScore: null, score: 0, mediaError: '', loggedIn: false, own: false });
    }
    try {
      const work = await api<WorkDetail>(`/api/works/${this.id}`);
      if (generation !== this.generation) return;
      this.setData({ work: detailView(work), loading: false, ratingText: ratingText(work.rating_avg, work.rating_count) });
      void this.loadComments();
      const user = await auth.confirm();
      if (generation !== this.generation) return;
      this.setData({ loggedIn: !!user, own: user?.id === work.user.id });
      if (user) await this.loadRating(generation);
    } catch (error) {
      if (generation !== this.generation) return;
      const code = unavailableCode(error);
      if (code) this.stopUnavailable(code);
      else if (this.data.work) this.setData({ loggedIn: false, own: false, ratingError: '登录状态暂时无法确认，可继续浏览；互动前请重试登录' });
      else this.setData({ error: errorMessage(error) });
    } finally { if (generation === this.generation) this.setData({ loading: false }); wx.stopPullDownRefresh(); }
  },
  isCurrentRating(generation: number, ratingGeneration: number) { return generation === this.generation && ratingGeneration === this.ratingGeneration; },
  isCurrentWrite(writeGeneration: number) { return writeGeneration === this.writeGeneration; },
  async loadRating(generation: number) {
    if (generation !== this.generation || !this.data.work || this.data.ratingBusy) return;
    const ratingGeneration = ++this.ratingGeneration;
    try { const stats = await api<RatingStats>(`/api/works/${this.id}/rating`, { protected: true, source: { page: 'detail', id: this.id }, isCurrent: () => this.isCurrentRating(generation, ratingGeneration) }); if (this.isCurrentRating(generation, ratingGeneration)) this.setData({ myScore: stats.my_score, score: this.scoreEdited ? this.data.score : stats.my_score || 0, ratingText: ratingText(stats.rating_avg, stats.rating_count) }); }
    catch (error) { if (!this.isCurrentRating(generation, ratingGeneration)) return; const code = unavailableCode(error); if (code) this.stopUnavailable(code); else this.setData({ ratingError: errorMessage(error), loggedIn: !!auth.user() }); }
  },
  async loadComments() {
    if (!this.data.work || this.data.unavailable) return;
    const ticket = this.pager.begin(); if (!ticket) return;
    const generation = this.generation; this.setData({ commentsLoading: true, commentsError: '' });
    try { const result = await api<PageResult<CommentPublic>>(`/api/works/${this.id}/comments?page=${ticket.page}&page_size=20`); if (generation === this.generation) this.pager.resolve(ticket, result); }
    catch (error) { if (generation !== this.generation) return; const code = unavailableCode(error); if (code) { this.stopUnavailable(code); return; } this.pager.reject(ticket, errorMessage(error)); }
    finally { if (generation === this.generation) this.setData({ comments: this.pager.list.map(comment => ({ ...comment, time: displayTime(comment.created_at) })), commentsLoading: this.pager.loading, commentsDone: this.pager.done, commentsError: this.pager.error }); }
  },
  inputComment(event: InputEvent) { this.setData({ comment: event.detail.value, commentCount: codePoints(trimText(event.detail.value)), commentError: '' }); },
  async sendComment() {
    if (!this.data.work || this.data.commentBusy) return;
    // Writes use their own generation: a page re-show may restart reads, but must not
    // make an in-flight comment unobservable (which used to leave commentBusy stuck).
    const writeGeneration = this.writeGeneration;
    this.setData({ commentBusy: true, commentError: '' });
    try {
      if (!await requireUser({ page: 'detail', id: this.id }, () => this.isCurrentWrite(writeGeneration))) return;
      if (!this.isCurrentWrite(writeGeneration)) return;
      const issue = validateComment(this.data.comment); if (issue) { this.setData({ commentError: issue.message }); return; }
      await api<CommentPublic>(`/api/works/${this.id}/comments`, { method: 'POST', protected: true, source: { page: 'detail', id: this.id }, isCurrent: () => this.isCurrentWrite(writeGeneration), data: { content: trimText(this.data.comment) } });
      if (!this.isCurrentWrite(writeGeneration)) return;
      this.setData({ comment: '', commentCount: 0, loggedIn: true }); this.pager.reset(); await this.loadComments();
    } catch (error) { if (!this.isCurrentWrite(writeGeneration)) return; const code = unavailableCode(error); if (code) this.stopUnavailable(code); else this.setData({ commentError: errorMessage(error), loggedIn: !!auth.user() }); }
    finally { if (this.isCurrentWrite(writeGeneration)) this.setData({ commentBusy: false }); }
  },
  selectScore(event: TapEvent) { if (!this.data.own && !this.data.ratingBusy) { this.scoreEdited = true; this.setData({ score: Number(event.currentTarget.dataset.score), ratingError: '' }); } },
  async sendRating() {
    if (!this.data.work || this.data.ratingBusy) return;
    const writeGeneration = this.writeGeneration;
    // Invalidate earlier reads before awaiting identity; they must not reset the selected score.
    this.ratingGeneration++;
    this.setData({ ratingBusy: true, ratingError: '' });
    try {
      if (!await requireUser({ page: 'detail', id: this.id }, () => this.isCurrentWrite(writeGeneration))) return;
      if (!this.isCurrentWrite(writeGeneration) || !this.data.work) return;
      const own = auth.user()?.id === this.data.work.user.id; this.setData({ own });
      const issue = validateScore(this.data.score, own); if (issue) { this.setData({ ratingError: issue.message }); return; }
      const stats = await api<RatingStats>(`/api/works/${this.id}/rating`, { method: 'PUT', protected: true, source: { page: 'detail', id: this.id }, isCurrent: () => this.isCurrentWrite(writeGeneration), data: { score: this.data.score } });
      if (this.isCurrentWrite(writeGeneration)) { this.scoreEdited = false; this.setData({ loggedIn: true, myScore: stats.my_score, score: stats.my_score || 0, ratingText: ratingText(stats.rating_avg, stats.rating_count) }); }
    } catch (error) { if (!this.isCurrentWrite(writeGeneration)) return; const code = unavailableCode(error); if (code) this.stopUnavailable(code); else this.setData({ ratingError: errorMessage(error), loggedIn: !!auth.user() }); }
    finally { if (this.isCurrentWrite(writeGeneration)) this.setData({ ratingBusy: false }); }
  },
  preview(event: TapEvent) { const urls = this.data.work?.media.filter(media => media.kind === 'image').map(media => media.url) || []; if (urls.length) wx.previewImage({ current: event.currentTarget.dataset.value || urls[0], urls }); },
  async mediaFailed(event?: TapEvent) {
    const generation = this.generation;
    const index = event ? Number(event.currentTarget.dataset.index) : -1;
    const item = Number.isInteger(index) ? this.data.work?.media[index] : undefined;
    if (item?.kind === 'image' && /^https?:\/\//i.test(item.url)) {
      this.setData({ mediaError: '媒体加载失败，正在尝试本地缓存…' });
      try {
        const local = await cacheRemoteMedia(item.url, item.mime);
        if (generation !== this.generation || !this.data.work) return;
        const media = this.data.work.media.map((entry, current) => current === index ? { ...entry, url: local } : entry);
        this.setData({ work: { ...this.data.work, media }, mediaError: '' });
        return;
      } catch { /* fall through to the availability check */ }
    }
    if (generation !== this.generation) return;
    this.setData({ mediaError: '媒体加载失败，可重试；请检查网络及媒体是否仍可用' });
    try { await api<WorkDetail>(`/api/works/${this.id}`); }
    catch (error) { if (generation === this.generation && unavailableCode(error)) this.stopUnavailable(unavailableCode(error)); }
  },
  videoMetadata(event: WechatMiniprogram.CustomEvent<{ width: number; height: number }>) { const { width, height } = event.detail; if (width > 0 && height > 0) this.setData({ videoHeight: (wx.getWindowInfo().windowWidth - 64) * height / width }); },
  login() { goLogin({ page: 'detail', id: this.id }); },
  home() { wx.switchTab({ url: '/pages/home/index' }); }
});
