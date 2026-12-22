'use strict';
// 智能推荐、自然语言搜图、活动回忆册与 AI 配文：小程序核心模块用例
// 运行：npm test（会先执行 npm run build:mini，本文件读取编译后的 miniprogram/core/intelligence.js）

const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');

const { auth } = require('../miniprogram/core/auth.js');
const { myCard } = require('../miniprogram/core/presentation.js');
const { ApiError } = require('../miniprogram/core/transport.js');
const {
  normalizeSearchQuery,
  recommendedCard,
  albumView,
  fetchIntelligenceFeed,
  searchByNaturalLanguage,
  generateCaption,
  fetchMemoryAlbums,
  refreshProfile,
  socialCard,
  fetchSocialFeed,
  fetchSocialSummary,
  fetchUserRelation,
  followUser,
  unfollowUser
} = require('../miniprogram/core/intelligence.js');

const AUTH_RECORD = {
  user: { id: 7, username: 'student_ai', role: 'user' },
  token: 'mini-ai-token',
  expires_at: '2099-12-31T23:59:59Z'
};

function sampleWork(overrides = {}) {
  return {
    id: 12,
    title: '清晨校园跑',
    summary: '操场五公里打卡',
    activity_date: '2026-12-10',
    status: 'visible',
    created_at: '2026-12-10T08:00:00Z',
    media_kind: 'image',
    cover_url: '/media/12',
    user: { id: 2, username: 'student_b' },
    rating_avg: 4.8,
    rating_count: 5,
    ...overrides
  };
}

function sampleRecommended(overrides = {}) {
  return {
    ...sampleWork(),
    push_reason: '智能体将「校运会」与「校园跑」归入「校园体育」标签组，为你推送',
    match_score: 5.2,
    matched_group: '校园体育',
    matched_tags: ['校园跑'],
    semantic_expanded: true,
    ...overrides
  };
}

function withMockWx(requestHandler, fn) {
  const previousWx = globalThis.wx;
  const previousPages = globalThis.getCurrentPages;
  const store = new Map();
  const requests = [];

  globalThis.getCurrentPages = () => [];
  globalThis.wx = {
    getStorageSync: key => store.get(key),
    setStorageSync: (key, value) => { store.set(key, value); },
    removeStorageSync: key => { store.delete(key); },
    navigateTo: () => {},
    redirectTo: () => {},
    request: opts => {
      requests.push({
        url: opts.url,
        method: opts.method,
        data: opts.data,
        header: { ...(opts.header || {}) }
      });
      const reply = requestHandler(opts);
      if (reply && reply.networkFail) {
        opts.fail({ errMsg: 'request:fail timeout' });
        return;
      }
      opts.success({
        statusCode: (reply && reply.statusCode) || 200,
        data: (reply && reply.body) || { code: 0, message: 'ok', data: {} }
      });
    }
  };

  return Promise.resolve()
    .then(() => fn({ requests, store }))
    .finally(() => {
      auth.clear();
      if (previousWx === undefined) delete globalThis.wx;
      else globalThis.wx = previousWx;
      if (previousPages === undefined) delete globalThis.getCurrentPages;
      else globalThis.getCurrentPages = previousPages;
    });
}

// --- normalizeSearchQuery --------------------------------------------------

test('normalizeSearchQuery 清理首尾空白并折叠连续空格与换行', () => {
  assert.equal(normalizeSearchQuery('  最近   校运会\n\t校园跑  照片  '), '最近 校运会 校园跑 照片');
  assert.equal(normalizeSearchQuery('   '), '');
});

test('normalizeSearchQuery 截断超过 100 字的输入', () => {
  const longQuery = '校'.repeat(130);
  assert.equal(normalizeSearchQuery(longQuery).length, 100);
});

// --- recommendedCard -------------------------------------------------------

test('recommendedCard 继承 publicCard 并补充推送徽章与语义扩展字段', () => {
  const card = recommendedCard(sampleRecommended());

  assert.equal(card.cover, 'http://127.0.0.1:5000/media/12');
  assert.equal(card.ratingText, '4.8分 · 5人');
  assert.equal(card.matched_group, '校园体育');
  assert.equal(card.semantic_expanded, true);
  assert.ok(typeof card.push_reason === 'string' && card.push_reason.includes('校园体育'));
  assert.ok(typeof card.pushBadge === 'string' && card.pushBadge.length > 0);
});

test('recommendedCard 对非语义扩展与已移除封面保持安全呈现', () => {
  const card = recommendedCard(sampleRecommended({
    status: 'removed',
    matched_group: null,
    semantic_expanded: false,
    push_reason: '热门校园精选'
  }));

  assert.equal(card.cover, '');
  assert.equal(card.semantic_expanded, false);
  assert.equal(card.matched_group, null);
  assert.ok(typeof card.pushBadge === 'string' && card.pushBadge.length > 0);
});

// --- albumView -------------------------------------------------------------

test('albumView 规范化回忆册封面、作品列表与评分文案', () => {
  const view = albumView({
    slug: 'campus-sports',
    name: '校园体育回忆册',
    tags: ['校运会', '校园跑'],
    work_count: 2,
    date_range: '2026-12-08 ~ 2026-12-12',
    rating_avg: 4.6,
    cover_url: '/media/cover/12',
    summary: '记录田径场与环校跑道的高光时刻。',
    works: [sampleWork({ id: 12 }), sampleWork({ id: 13, cover_url: null, rating_avg: null, rating_count: 0 })]
  });

  assert.equal(view.cover, 'http://127.0.0.1:5000/media/cover/12');
  assert.equal(view.works.length, 2);
  assert.equal(view.works[0].cover, 'http://127.0.0.1:5000/media/12');
  assert.equal(view.works[1].ratingText, '暂无评分');
  assert.ok(typeof view.ratingText === 'string' && view.ratingText.includes('4.6'));
});

// --- API wrappers: feed / search / caption / albums / refresh --------------

test('fetchIntelligenceFeed 游客模式不携带 Bearer，登录模式携带 Bearer', async () => {
  await withMockWx(
    () => ({
      body: {
        code: 0,
        message: 'ok',
        data: { mode: 'guest', profile: null, tag_groups: [], list: [], total: 0 }
      }
    }),
    async ({ requests }) => {
      const guest = await fetchIntelligenceFeed(false);
      assert.equal(guest.mode, 'guest');
      assert.equal(requests.length, 1);
      assert.ok(requests[0].url.endsWith('/api/intelligence/feed'));
      assert.equal(requests[0].method, 'GET');
      assert.equal(requests[0].header.Authorization, undefined);

      auth.accept(AUTH_RECORD);
      await fetchIntelligenceFeed(true);
      assert.equal(requests.length, 2);
      assert.equal(requests[1].header.Authorization, 'Bearer mini-ai-token');
    }
  );
});

test('searchByNaturalLanguage 发送清洗后的查询并返回解析结果', async () => {
  await withMockWx(
    opts => ({
      body: {
        code: 0,
        message: 'ok',
        data: {
          query: opts.data.query,
          engine: 'fallback',
          parsed: {
            date_from: '2026-12-05',
            date_to: '2026-12-12',
            tags: ['校运会'],
            expanded_tags: ['校运会', '运动会', '校园跑'],
            tag_groups: ['校园体育'],
            media_kind: 'image',
            keywords: [],
            explanation: '已按近7天图片及校园体育语义组检索'
          },
          list: [sampleWork()],
          total: 1
        }
      }
    }),
    async ({ requests }) => {
      const result = await searchByNaturalLanguage('  最近   校运会的照片 ');
      assert.equal(requests.length, 1);
      assert.equal(requests[0].method, 'POST');
      assert.ok(requests[0].url.endsWith('/api/ai/search'));
      assert.equal(requests[0].data.query, '最近 校运会的照片');
      assert.equal(result.total, 1);
      assert.deepEqual(result.parsed.tag_groups, ['校园体育']);
    }
  );
});

test('fetchMemoryAlbums 调用 GET /api/ai/albums', async () => {
  await withMockWx(
    () => ({
      body: {
        code: 0,
        message: 'ok',
        data: { albums: [{ slug: 'sports', name: '校园体育', tags: ['校运会'], work_count: 1, date_range: '2026-12-10', rating_avg: 5.0, cover_url: '/media/12', summary: '精彩回顾', works: [sampleWork()] }] }
      }
    }),
    async ({ requests }) => {
      const result = await fetchMemoryAlbums();
      assert.equal(requests[0].method, 'GET');
      assert.ok(requests[0].url.endsWith('/api/ai/albums'));
      assert.equal(result.albums.length, 1);
    }
  );
});

test('generateCaption 与 refreshProfile 需要登录态并正确携带 Bearer Token', async () => {
  await withMockWx(
    opts => {
      if (opts.url.endsWith('/api/ai/caption')) {
        return {
          body: {
            code: 0,
            message: 'ok',
            data: { title: '操场夕阳', content: '记录跑道与晚霞', tags: ['晚霞', '校园跑'], engine: 'fallback' }
          }
        };
      }
      return {
        body: {
          code: 0,
          message: 'ok',
          data: {
            profile: {
              persona_label: '校园体育记录者',
              summary: '热爱田径与跑步记录',
              top_tags: [{ tag: '校运会', weight: 1 }],
              tag_groups: [{ group: '校园体育', tags: ['校运会', '校园跑'], weight: 1 }],
              patterns: ['校运会 + 校园跑'],
              source: 'fallback',
              updated_at: '2026-12-12T08:00:00Z'
            }
          }
        }
      };
    },
    async ({ requests }) => {
      // 未登录时受保护接口直接拒绝并抛出 401 ApiError
      await assert.rejects(() => generateCaption({ hint: '晚霞' }), error => {
        assert.ok(error instanceof ApiError);
        assert.equal(error.status, 401);
        return true;
      });
      await assert.rejects(() => refreshProfile(), error => {
        assert.ok(error instanceof ApiError);
        assert.equal(error.status, 401);
        return true;
      });
      assert.equal(requests.length, 0);

      // 登录后正常携带 Bearer Token
      auth.accept(AUTH_RECORD);
      const caption = await generateCaption({ media_keys: ['u7-abc.png'], hint: '操场晚霞', activity_date: '2026-12-12' });
      assert.equal(caption.title, '操场夕阳');
      assert.equal(requests[0].method, 'POST');
      assert.ok(requests[0].url.endsWith('/api/ai/caption'));
      assert.equal(requests[0].header.Authorization, 'Bearer mini-ai-token');

      const refreshed = await refreshProfile();
      assert.equal(refreshed.profile.persona_label, '校园体育记录者');
      assert.equal(requests[1].method, 'POST');
      assert.ok(requests[1].url.endsWith('/api/intelligence/profile/refresh'));
      assert.equal(requests[1].header.Authorization, 'Bearer mini-ai-token');
    }
  );
});

test('searchByNaturalLanguage 空白查询直接抛出 400 ApiError 且不发请求', async () => {
  await withMockWx(
    () => ({ body: { code: 0, message: 'ok', data: {} } }),
    async ({ requests }) => {
      await assert.rejects(() => searchByNaturalLanguage('   \u3000  '), error => {
        assert.ok(error instanceof ApiError);
        assert.equal(error.status, 400);
        assert.equal(error.code, 1001);
        return true;
      });
      assert.equal(requests.length, 0);
    }
  );
});

test('fetchIntelligenceFeed 携带失效 Token 收到 401 时自动清理本地登录态', async () => {
  await withMockWx(
    () => ({ statusCode: 401, body: { code: 1002, message: '请重新登录', data: null } }),
    async () => {
      auth.accept(AUTH_RECORD);
      await assert.rejects(() => fetchIntelligenceFeed(true), error => {
        assert.ok(error instanceof ApiError);
        assert.equal(error.status, 401);
        return true;
      });
      assert.equal(auth.user(), null);
      assert.equal(auth.token(), undefined);
    }
  );
});

test('socialCard 为互关好友与单向关注生成对应徽章文案', () => {
  const friendCard = socialCard({
    ...sampleWork({ id: 21 }),
    author_relation: 'friend',
    relation_label: '互关好友'
  });
  assert.equal(friendCard.pushBadge, '⇄ 互关好友');
  assert.ok(friendCard.push_reason.includes('互关好友'));

  const followingCard = socialCard({
    ...sampleWork({ id: 22 }),
    author_relation: 'following',
    relation_label: '已关注'
  });
  assert.equal(followingCard.pushBadge, '✓ 已关注');
});

test('好友圈、关注、取消关注与社交统计接口正确传递认证头与方法', async () => {
  await withMockWx(
    req => {
      if (req.url.includes('/api/social/feed')) {
        return {
          body: {
            code: 0,
            message: 'ok',
            data: {
              mode: req.header.Authorization ? 'following' : 'guest',
              scope: req.url.includes('scope=friends') ? 'friends' : 'all',
              summary: req.header.Authorization
                ? { user_id: 7, username: 'student_ai', following_count: 2, follower_count: 1, friend_count: 1, friends: [], following: [] }
                : null,
              list: [],
              total: 0,
              page: 1,
              page_size: 20
            }
          }
        };
      }
      if (req.url.endsWith('/api/social/summary')) {
        return {
          body: {
            code: 0,
            message: 'ok',
            data: { user_id: 7, username: 'student_ai', following_count: 2, follower_count: 1, friend_count: 1, friends: [], following: [] }
          }
        };
      }
      if (req.url.includes('/relation') || req.url.includes('/follow')) {
        const following = req.method !== 'DELETE';
        return {
          body: {
            code: 0,
            message: 'ok',
            data: {
              target_user_id: 3,
              target_username: 'student_b',
              following,
              followed_by: true,
              is_friend: following,
              relation_label: following ? '互关好友' : '回关成为好友',
              follower_count: following ? 2 : 1,
              following_count: 1
            }
          }
        };
      }
      return { body: { code: 0, message: 'ok', data: {} } };
    },
    async ({ requests }) => {
      const guestFeed = await fetchSocialFeed(false, 'all');
      assert.equal(guestFeed.mode, 'guest');
      assert.equal(requests[0].header.Authorization, undefined);

      auth.accept(AUTH_RECORD);
      const friendsFeed = await fetchSocialFeed(true, 'friends');
      assert.equal(friendsFeed.mode, 'following');
      assert.equal(friendsFeed.scope, 'friends');
      assert.equal(requests[1].header.Authorization, 'Bearer mini-ai-token');

      const rel = await fetchUserRelation(3, true);
      assert.equal(rel.is_friend, true);

      const followed = await followUser(3);
      assert.equal(followed.following, true);
      assert.equal(requests[3].method, 'POST');

      const unfollowed = await unfollowUser(3);
      assert.equal(unfollowed.following, false);
      assert.equal(requests[4].method, 'DELETE');

      const summary = await fetchSocialSummary();
      assert.equal(summary.friend_count, 1);
    }
  );
});

// --- “我的作品”封面格子 ----------------------------------------------------

/** 按 wx:if / wx:elif / wx:else 求值，返回实际会显示的节点；只支持本页用到的语法。 */
function renderWxml(source, scope) {
  const evaluate = code => new Function(...Object.keys(scope), `return (${code});`)(...Object.values(scope));
  const fill = value => value.replace(/\{\{([\s\S]*?)\}\}/g, (_, code) => String(evaluate(code) ?? ''));
  const shown = [];
  const open = [{ visible: true, matched: false }];
  for (const [, closing, name, attrs, selfClosing, text] of source.matchAll(
    /<(\/?)([\w-]+)((?:\s+[\w:-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g
  )) {
    const parent = open[open.length - 1];
    if (text !== undefined) {
      if (parent.visible) open.forEach(node => { if (node.shown) node.shown.text += fill(text).trim(); });
    } else if (closing) {
      open.pop();
    } else {
      const attr = key => (attrs.match(new RegExp(`\\s${key}="([^"]*)"`)) || [])[1];
      const test = attr('wx:if') ?? attr('wx:elif');
      const chained = /\swx:(elif|else)/.test(attrs);
      const pass = (!chained || !parent.matched) && (test === undefined || Boolean(evaluate(test.slice(2, -2))));
      parent.matched = chained ? parent.matched || pass : pass;
      const node = { visible: parent.visible && pass, matched: false };
      if (node.visible) shown.push((node.shown = { name, className: fill(attr('class') || ''), text: '' }));
      if (!selfClosing) open.push(node);
    }
  }
  return shown;
}

test('“我的作品”封面中央每次只显示一条提示，已移除印章不与其他文字重叠', () => {
  const page = readFileSync(join(__dirname, '../miniprogram/pages/mine/index.wxml'), 'utf8');
  const cover = page.slice(page.indexOf('<view class="tile-cover"'), page.indexOf('<view class="tile-title'));
  const centred = (overrides, mediaFailures = {}) =>
    renderWxml(cover, { item: myCard(sampleWork(overrides)), mediaFailures })
      .filter(node => /cover-placeholder|tile-stamp/.test(node.className) && node.text)
      .map(node => node.text);

  assert.deepEqual(centred({ status: 'removed' }), ['已移除']);
  assert.deepEqual(centred({ cover_url: null, media_kind: null }), ['文字作品']);
  assert.deepEqual(centred({ cover_url: null, media_kind: 'video' }), ['▷ 视频']);
  assert.deepEqual(centred({}, { 12: true }), ['封面加载失败']);
  assert.deepEqual(centred({}), []);
});
