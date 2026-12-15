import { api, requireUser } from '../../core/api';
import { auth } from '../../core/auth';
import { fetchUserRelation, followUser, unfollowUser } from '../../core/intelligence';
import { cacheRemoteMedia } from '../../core/media';
import { Pager } from '../../core/paging';
import { detailView, displayTime, ratingText, unavailableState } from '../../core/presentation';
import { goLogin, workId } from '../../core/source';
import { errorMessage, unavailableCode } from '../../core/transport';
import {
  CommentPublic,
  InputEvent,
  PageResult,
  RatingStats,
  TapEvent,
  UserRelation,
  WorkDetail
} from '../../core/types';
import { codePoints, trimText, validateComment, validateScore } from '../../core/validation';
Page({
  data: {
    work: null as WorkDetail | null,
    loading: true,
    error: '',
    unavailable: '',
    comments: [] as (CommentPublic & { time: string })[],
    commentsLoading: false,
    commentsDone: false,
    commentsError: '',
    commentError: '',
    comment: '',
    commentCount: 0,
    commentBusy: false,
    ratingText: '',
    myScore: null as number | null,
    score: 0,
    stars: [1, 2, 3, 4, 5],
    ratingBusy: false,
    ratingError: '',
    loggedIn: false,
    own: false,
    mediaError: '',
    videoHeight: 220,
    relation: null as UserRelation | null,
    followBusy: false
  },
  id: 0,
  generation: 0,
  ratingGeneration: 0,
  commentWriteGeneration: 0,
  ratingWriteGeneration: 0,
  followWriteGeneration: 0,
  scoreEdited: false,
  pager: null as Pager<CommentPublic> | null,
  getPager(): Pager<CommentPublic> {
    if (!this.pager) this.pager = new Pager<CommentPublic>(20);
    return this.pager;
  },
  onLoad(options) {
    this.pager = new Pager<CommentPublic>(20);
    this.id = workId(options.id) || 0;
    try {
      const w = wx.getWindowInfo().windowWidth;
      if (w > 120) this.setData({ videoHeight: Math.round(((w - 48) * 2) / 3) });
    } catch {
      /* keep default height */
    }
  },
  onShow() {
    void this.load(!!this.data.work);
  },
  onUnload() {
    this.invalidatePage();
  },
  onPullDownRefresh() {
    void this.reload();
  },
  onReachBottom() {
    void this.loadComments();
  },
  stopUnavailable(code: number) {
    this.invalidatePage();
    this.setData({
      ...unavailableState(code),
      commentCount: 0,
      own: false,
      commentBusy: false,
      ratingBusy: false,
      error: ''
    });
  },
  reload() {
    return this.load(false);
  },
  // Reads (onShow and explicit reload) never cancel in-flight writes. Only unmounting the page or
  // making the work unavailable ends them; otherwise finally releases busy on the write's own token.
  invalidateReads() {
    this.generation++;
    this.ratingGeneration++;
    this.getPager().reset();
  },
  invalidatePage() {
    this.invalidateReads();
    this.commentWriteGeneration++;
    this.ratingWriteGeneration++;
    this.followWriteGeneration++;
  },
  isCurrentCommentWrite(generation: number) {
    return generation === this.commentWriteGeneration;
  },
  isCurrentRatingWrite(generation: number) {
    return generation === this.ratingWriteGeneration;
  },
  async load(quiet: boolean) {
    if (!this.id) {
      this.stopUnavailable(1004);
      wx.stopPullDownRefresh();
      return;
    }
    this.invalidateReads();
    const generation = this.generation;
    // Returning from login or an image preview re-checks the server without unmounting the
    // article, so the reader keeps their scroll position and unsubmitted comment draft.
    if (quiet) {
      this.setData({
        error: '',
        unavailable: '',
        commentsLoading: false,
        commentsDone: false,
        commentsError: '',
        commentError: '',
        ratingError: '',
        mediaError: ''
      });
    } else {
      this.scoreEdited = false;
      this.setData({
        work: null,
        loading: true,
        error: '',
        unavailable: '',
        comments: [],
        commentsLoading: false,
        commentsDone: false,
        commentsError: '',
        commentError: '',
        ratingError: '',
        ratingText: '',
        myScore: null,
        score: 0,
        mediaError: '',
        loggedIn: false,
        own: false,
        relation: null
      });
    }
    try {
      const work = await api<WorkDetail>(`/api/works/${this.id}`);
      if (generation !== this.generation) return;
      this.setData({
        work: detailView(work),
        loading: false,
        ratingText: ratingText(work.rating_avg, work.rating_count)
      });
      void this.loadComments();
      const user = await auth.confirm();
      if (generation !== this.generation) return;
      const own = user?.id === work.user.id;
      this.setData({ loggedIn: !!user, own });
      if (!own) void this.loadRelation(work.user.id, Boolean(user), generation);
      if (user) await this.loadRating(generation);
    } catch (error) {
      if (generation !== this.generation) return;
      const code = unavailableCode(error);
      if (code) this.stopUnavailable(code);
      else if (this.data.work)
        this.setData({
          loggedIn: false,
          own: false,
          ratingError: '登录状态暂时无法确认，可继续浏览；互动前请重试登录'
        });
      else this.setData({ error: errorMessage(error) });
    } finally {
      if (generation === this.generation) this.setData({ loading: false });
      wx.stopPullDownRefresh();
    }
  },
  async loadRelation(targetUserId: number, authenticated: boolean, generation: number) {
    try {
      const relation = await fetchUserRelation(targetUserId, authenticated);
      if (generation === this.generation) this.setData({ relation });
    } catch {
      /* non-blocking social badge */
    }
  },
  async toggleFollow() {
    if (!this.data.work || this.data.own || this.data.followBusy) return;
    const writeGeneration = ++this.followWriteGeneration;
    const isCurrent = () => writeGeneration === this.followWriteGeneration;
    const targetId = this.data.work.user.id;
    this.setData({ followBusy: true });
    try {
      if (!(await requireUser({ page: 'detail', id: this.id }, isCurrent))) return;
      if (!isCurrent() || !this.data.work) return;
      if (auth.user()?.id === targetId) {
        this.setData({ own: true, relation: null });
        return;
      }
      const wasFollowing = Boolean(this.data.relation?.following);
      const next = wasFollowing
        ? await unfollowUser(targetId, { source: { page: 'detail', id: this.id }, isCurrent })
        : await followUser(targetId, { source: { page: 'detail', id: this.id }, isCurrent });
      if (!isCurrent()) return;
      this.setData({ relation: next, loggedIn: true });
      wx.showToast({
        title: next.is_friend ? '已互关成为好友' : next.following ? '已关注作者' : '已取消关注',
        icon: 'none'
      });
    } catch (error) {
      if (!isCurrent()) return;
      wx.showToast({ title: errorMessage(error), icon: 'none' });
    } finally {
      if (isCurrent()) this.setData({ followBusy: false });
    }
  },
  isCurrentRating(generation: number, ratingGeneration: number) {
    return generation === this.generation && ratingGeneration === this.ratingGeneration;
  },
  async loadRating(generation: number) {
    if (generation !== this.generation || !this.data.work || this.data.ratingBusy) return;
    const ratingGeneration = ++this.ratingGeneration;
    try {
      const stats = await api<RatingStats>(`/api/works/${this.id}/rating`, {
        protected: true,
        source: { page: 'detail', id: this.id },
        isCurrent: () => this.isCurrentRating(generation, ratingGeneration)
      });
      if (this.isCurrentRating(generation, ratingGeneration))
        this.setData({
          myScore: stats.my_score,
          score: this.scoreEdited ? this.data.score : stats.my_score || 0,
          ratingText: ratingText(stats.rating_avg, stats.rating_count)
        });
    } catch (error) {
      if (!this.isCurrentRating(generation, ratingGeneration)) return;
      const code = unavailableCode(error);
      if (code) this.stopUnavailable(code);
      else this.setData({ ratingError: errorMessage(error), loggedIn: !!auth.user() });
    }
  },
  async loadComments() {
    if (!this.data.work || this.data.unavailable) return;
    const pager = this.getPager();
    const ticket = pager.begin();
    if (!ticket) return;
    const generation = this.generation;
    this.setData({ commentsLoading: true, commentsError: '' });
    try {
      const result = await api<PageResult<CommentPublic>>(
        `/api/works/${this.id}/comments?page=${ticket.page}&page_size=20`
      );
      if (generation === this.generation) pager.resolve(ticket, result);
    } catch (error) {
      if (generation !== this.generation) return;
      const code = unavailableCode(error);
      if (code) {
        this.stopUnavailable(code);
        return;
      }
      pager.reject(ticket, errorMessage(error));
    } finally {
      if (generation === this.generation) {
        this.setData({
          comments: pager.list.map(comment => ({
            ...comment,
            time: displayTime(comment.created_at)
          })),
          commentsLoading: pager.loading,
          commentsDone: pager.done,
          commentsError: pager.error
        });
      }
    }
  },
  inputComment(event: InputEvent) {
    this.setData({
      comment: event.detail.value,
      commentCount: codePoints(trimText(event.detail.value)),
      commentError: ''
    });
  },
  async sendComment() {
    if (!this.data.work || this.data.commentBusy) return;
    const writeGeneration = ++this.commentWriteGeneration;
    const isCurrent = () => this.isCurrentCommentWrite(writeGeneration);
    this.setData({ commentBusy: true, commentError: '' });
    try {
      if (!(await requireUser({ page: 'detail', id: this.id }, isCurrent))) return;
      const issue = validateComment(this.data.comment);
      if (issue) {
        this.setData({ commentError: issue.message });
        return;
      }
      await api<CommentPublic>(`/api/works/${this.id}/comments`, {
        method: 'POST',
        protected: true,
        source: { page: 'detail', id: this.id },
        isCurrent,
        data: { content: trimText(this.data.comment) }
      });
      if (!isCurrent()) return;
      this.setData({ comment: '', commentCount: 0, loggedIn: true });
      this.getPager().reset();
      await this.loadComments();
    } catch (error) {
      if (!isCurrent()) return;
      const code = unavailableCode(error);
      if (code) this.stopUnavailable(code);
      else this.setData({ commentError: errorMessage(error), loggedIn: !!auth.user() });
    } finally {
      if (isCurrent()) this.setData({ commentBusy: false });
    }
  },
  selectScore(event: TapEvent) {
    if (!this.data.own && !this.data.ratingBusy) {
      this.scoreEdited = true;
      this.setData({ score: Number(event.currentTarget.dataset.score), ratingError: '' });
    }
  },
  async sendRating() {
    if (!this.data.work || this.data.ratingBusy) return;
    // Invalidate earlier rating reads, but keep the write on its own lifecycle so onShow cannot strand busy.
    this.ratingGeneration++;
    const writeGeneration = ++this.ratingWriteGeneration;
    const isCurrent = () => this.isCurrentRatingWrite(writeGeneration);
    this.setData({ ratingBusy: true, ratingError: '' });
    try {
      if (!(await requireUser({ page: 'detail', id: this.id }, isCurrent))) return;
      if (!isCurrent() || !this.data.work) return;
      const own = auth.user()?.id === this.data.work.user.id;
      this.setData({ own });
      const issue = validateScore(this.data.score, own);
      if (issue) {
        this.setData({ ratingError: issue.message });
        return;
      }
      const stats = await api<RatingStats>(`/api/works/${this.id}/rating`, {
        method: 'PUT',
        protected: true,
        source: { page: 'detail', id: this.id },
        isCurrent,
        data: { score: this.data.score }
      });
      if (isCurrent()) {
        this.scoreEdited = false;
        this.setData({
          loggedIn: true,
          myScore: stats.my_score,
          score: stats.my_score || 0,
          ratingText: ratingText(stats.rating_avg, stats.rating_count)
        });
      }
    } catch (error) {
      if (!isCurrent()) return;
      const code = unavailableCode(error);
      if (code) this.stopUnavailable(code);
      else this.setData({ ratingError: errorMessage(error), loggedIn: !!auth.user() });
    } finally {
      if (isCurrent()) this.setData({ ratingBusy: false });
    }
  },
  preview(event: TapEvent) {
    const urls =
      this.data.work?.media.filter(media => media.kind === 'image').map(media => media.url) || [];
    if (urls.length)
      wx.previewImage({ current: event.currentTarget.dataset.value || urls[0], urls });
  },
  async mediaFailed(event?: TapEvent) {
    const generation = this.generation;
    const index = event ? Number(event.currentTarget.dataset.index) : -1;
    const item = Number.isInteger(index) ? this.data.work?.media[index] : undefined;
    if (item?.kind === 'image' && /^https?:\/\//i.test(item.url)) {
      this.setData({ mediaError: '媒体加载失败，正在尝试本地缓存…' });
      try {
        const local = await cacheRemoteMedia(item.url, item.mime);
        if (generation !== this.generation || !this.data.work) return;
        const media = this.data.work.media.map((entry, current) =>
          current === index ? { ...entry, url: local } : entry
        );
        this.setData({ work: { ...this.data.work, media }, mediaError: '' });
        return;
      } catch {
        /* fall through to the availability check */
      }
    }
    if (generation !== this.generation) return;
    this.setData({ mediaError: '媒体加载失败，可重试；请检查网络及媒体是否仍可用' });
    try {
      await api<WorkDetail>(`/api/works/${this.id}`);
    } catch (error) {
      if (generation === this.generation && unavailableCode(error))
        this.stopUnavailable(unavailableCode(error));
    }
  },
  videoMetadata(event: WechatMiniprogram.CustomEvent<{ width: number; height: number }>) {
    const { width, height } = event.detail;
    if (width > 0 && height > 0)
      this.setData({ videoHeight: ((wx.getWindowInfo().windowWidth - 64) * height) / width });
  },
  login() {
    goLogin({ page: 'detail', id: this.id });
  },
  home() {
    wx.switchTab({ url: '/pages/home/index' });
  }
});
