# 校园影集 · 智能推荐、AI 助手与管理洞察技术指南

本文档总结「校园影集」在基础作品发布、互动与后台管理之上扩展的智能模块架构、接口契约、大模型配置、演示初始化命令与实测验证结果。所有新增后端逻辑仅依赖 Python 标准库及项目原有 Flask / SQLAlchemy / Werkzeug 依赖，未引入任何第三方 pip 包，且在无外部密钥时可 100% 离线降级运行。

---

## 1. 模块总览

| 能力域 | 核心代码位置 | 主要功能 |
| --- | --- | --- |
| **OpenAI 兼容大模型客户端** | `backend/album/llm.py` | 封装 `chat_text` / `chat_json`（支持文本与多模态 `image_url`、```json 代码块解析、超时/网络/格式异常静默降级、绝不记录 API Key） |
| **模式挖掘 + 智能体语义聚类与推荐** | `backend/album/intelligence.py` | 加权用户-作品-标签二部图特征提取、频繁项集与关联规则（Support/Confidence/Lift）挖掘、4 步可观测 Agent 语义标签分组、用户画像合成与跨标签语义智能推送 |
| **AI 创作与检索助手** | `backend/album/ai_assistant.py` | AI 看图/情景配文（`POST /api/ai/caption`）、中文自然语言搜图（`POST /api/ai/search`）、自动聚类的校园活动回忆册（`GET /api/ai/albums`）、实时敏感词检测（`POST /api/ai/check-text`） |
| **O(n) DFA 敏感词风控** | `backend/album/sensitive.py`、`work.py`、`interaction.py` | 纯 Python Trie-DFA 确定有穷自动机，支持跳过空格/标点/零宽字符混淆绕过（如 `赌 博`、`违.禁.品`）；在作品发布/编辑与发表评论写事务中强制拦截（`400 / 1001`） |
| **管理后台数据大屏与智能体看板** | `backend/album/analytics.py`、`admin_insights.py`、`templates/{analytics,intelligence}.html`、`static/admin_insights.{css,js}` | KPI 指标条、AI 校园周报小结、4 张纯矢量 DOM SVG 图表、活跃创作者榜、DFA 实时检测与自定义词库 CRUD、语义标签分组/模式挖掘/用户画像/4 步推理轨迹可视化；100% 遵守严格 CSP（零外链、零内联脚本与样式） |
| **微信小程序智能前端** | `miniprogram/core/{types,intelligence,editor-page}.ts`、`miniprogram/pages/home/index.{ts,wxml,wxss}` | 首页「最新 / 为你推荐」切换与智能体画像卡片、「AI 搜图」自然语言搜索条、「回忆册」活动相册面板、编辑页「✦ AI 看图配文与推荐标签」一键生成 |

---

## 2. 新增持久化模型（增量零破坏）

`backend/album/models.py` 在保持原有 7 张核心表结构完全不变的前提下，新增 5 张 SQLAlchemy 2 实体表：

- `tag_groups` (`TagGroup`)：语义标签组名称、说明、来源引擎（`llm` / `fallback`）与更新时间。
- `tag_group_members` (`TagGroupMember`)：标签组与 `tags` 表的加权归属关系。
- `user_profiles` (`UserProfile`)：每位活跃普通用户的画像标签（`persona_label`）、自然语言摘要、原始高频标签向量、投影后的语义标签组与行为模式。
- `agent_runs` (`AgentRun`)：智能体语义聚类（`pattern_and_tag_agent`）与 AI 周报（`weekly_summary`）的运行审计记录及 4 步结构化轨迹（`trace_json`）。
- `sensitive_words` (`SensitiveWord`)：管理员可维护的自定义敏感词词库，与内置 7 个校园安全基础词合并构建 DFA。

---

## 3. 核心算法与推理流水线

### 3.1 基于模式挖掘的用户特征选择（Pattern Mining）

`intelligence.mine_tag_patterns()` 扫描全部活跃用户与可见作品（自动排除已下架作品与禁用账号），构建加权 **Users ↔ Works ↔ Tags** 兴趣矩阵：

- 发布可见作品标签：权重 `+3.0`
- 对可见作品高分评价（`score >= 4`）：权重 `+(2.0 + 0.5 * (score - 4))`
- 对可见作品发表评论：权重 `+1.5`

基于作品标签篮子与用户交互篮子，算法提取 1–3 阶频繁标签项集及关联规则（计算 `support`、`confidence`、`lift`），并为每位用户输出归一化特征向量 `user_vectors`。

### 3.2 四步可观测智能体语义标签聚类与跨标签推送

`intelligence.run_tag_semantic_agent()` 按固定 4 步执行并将轨迹写入 `agent_runs.trace_json`：

1. `pattern_mining`：执行模式挖掘与用户兴趣特征选择。
2. `semantic_tag_grouping`：结合标签语料、共现关系与作品示例标题调用大模型（未配置或异常时自动启用内置校园语义簇 + 字符重叠 + 共现聚类混合算法），将语义相近标签（如 `校运会`、`运动会`、`校园跑`、`田径`、`接力`）归并为「校园体育」等命名标签组并原子落库。
3. `profile_synthesis`：为每位活跃普通用户合成 `UserProfile`，将原始高频标签投影到语义标签组，实现跨标签兴趣扩展。
4. `audit_trace`：落库本次运行引擎、摘要与完整 4 步指标轨迹。

在 `GET /api/intelligence/feed` 推送排序中，除直接标签匹配（`+3.0 * weight`）与评分新鲜度加权外，当候选作品标签落入用户兴趣所在的同一语义标签组时，触发**跨标签语义召回**（`+2.4 * group_weight`，`semantic_expanded = true`），并生成可解释中文推送理由（如：`智能体将「校运会」与「校园跑」归入「校园体育」标签组，为你推送`）。已移除作品及用户本人作品绝不会进入个性化推荐列表。

### 3.3 O(n) DFA 敏感词过滤

`sensitive.DFAMatcher` 基于前缀树状态机在线性时间扫描文本，匹配字符间自动跳过空白、常见中英文标点与零宽不可见字符（如 `\u200b`），因此可稳定拦截 `赌 博`、`违.禁.品`、`刷\u200b单\u200b诈\u200b骗` 等混淆绕过写法。

---

## 4. API 与后台路由契约

### 4.1 智能推荐与 AI 助手 JSON API（统一 `{code, message, data}` 响应壳）

| 方法与路径 | 鉴权要求 | 说明 |
| --- | --- | --- |
| `GET /api/intelligence/tag-groups` | 公开 | 返回最新语义标签组、频繁模式、关联规则与最近一次 Agent 运行摘要（冷启动自动懒运行） |
| `GET /api/intelligence/profile` | 普通用户 Bearer | 获取当前用户的智能体画像（`persona_label`、高频标签、扩展标签组与摘要） |
| `POST /api/intelligence/profile/refresh` | 普通用户 Bearer | 触发一次完整的模式挖掘与语义标签聚类并刷新用户画像 |
| `GET /api/intelligence/feed` | 可选 Bearer | 携带有效令牌返回个性化推荐（`mode="personalized"`）；未携带令牌返回游客精选（`mode="guest"`）；携带无效令牌返回 `401 / 1002` |
| `POST /api/ai/caption` | 普通用户 Bearer | 接收 `{media_keys?, hint?, activity_date?}`，校验暂存媒体路径防穿越，优先视觉大模型（纯文本模型返回 4xx 时自动降级纯文本 LLM，无密钥时降级本地校园文案生成器），返回合规 `{title, content, tags, engine}` |
| `POST /api/ai/search` | 公开 | 接收 `{query}`，解析相对日期（如 `今天`/`昨天`/`最近N天`/`本周`/`上周`）、媒体类型（照片/视频）并经由语义标签组扩展召回可见作品 |
| `GET /api/ai/albums` | 公开 | 按语义标签组自动聚类可见作品，生成带封面、作品数、时间跨度、均分与摘要的「校园活动回忆册」 |
| `POST /api/ai/check-text` | 公开 | 接收 `{text}`，返回 `{clean, hits, masked}` 供前台与管理后台实时敏感词检测 |

### 4.2 管理员 Web 路由（Session + CSRF + 严格 CSP）

| 方法与路径 | 保护机制 | 说明 |
| --- | --- | --- |
| `GET /admin/analytics` | 管理员 Session（未登录 302 跳转 `/admin/login`） | 「校园活跃度与内容洞察大屏」（5 项 KPI、AI 周报、4 张纯 SVG 图表、创作者榜、DFA 实时演练与词库管理） |
| `POST /admin/analytics/summary` | 管理员 Session + CSRF | 触发生成近 14 天校园活动周报小结并落库 `AgentRun(kind="weekly_summary")`，303 重定向回大屏 |
| `POST /admin/sensitive/add` | 管理员 Session + CSRF | 新增自定义敏感词并立即对 DFA 过滤生效 |
| `POST /admin/sensitive/<id>/delete` | 管理员 Session + CSRF | 删除指定自定义敏感词 |
| `GET /admin/intelligence` | 管理员 Session | 「智能体用户画像与语义标签聚类看板」（TagGroup 卡片、模式挖掘与关联规则表、用户画像与 Top 3 推送预览、4 步执行轨迹） |
| `POST /admin/intelligence/run` | 管理员 Session + CSRF | 一键重新运行 4 步模式挖掘与语义标签聚类智能体 |

---

## 5. 环境变量与大模型配置（`LLM_API_KEY`）

后端支持任意 **OpenAI Chat Completions 兼容接口**，在 `backend/album/__init__.py` 中自动读取环境变量：

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LLM_API_KEY` | `""`（空） | 大模型 API 密钥。为空时自动进入零外网离线降级模式；**严禁提交到代码仓库或日志** |
| `LLM_BASE_URL` | `https://open.bigmodel.cn/api/paas/v4` | 兼容 OpenAI `/chat/completions` 的接口基址 |
| `LLM_MODEL` | `glm-4-flash` | 文本推理模型（语义聚类、自然语言搜图解析、周报小结、文本配文） |
| `LLM_VISION_MODEL` | `glm-4v-flash` | 多模态看图配文模型；若配置为纯文本模型（如 `deepseek-chat`），接口在视觉请求返回 4xx 后会自动降级至纯文本大模型调用 |
| `LLM_TIMEOUT` | `12.0` | 单次 HTTP 请求超时秒数，超时或响应异常自动静默回退本地规则引擎 |

### 本地启用大模型示例（以 DeepSeek 或智谱 GLM 为例）

```bash
# 示例 A：DeepSeek（纯文本模型，含图片配文自动回退纯文本 LLM）
export LLM_API_KEY="your-deepseek-api-key"
export LLM_BASE_URL="https://api.deepseek.com/v1"
export LLM_MODEL="deepseek-chat"
export LLM_VISION_MODEL="deepseek-chat"

# 示例 B：智谱 GLM（默认基址支持多模态视觉配文）
export LLM_API_KEY="your-zhipu-api-key"
export LLM_BASE_URL="https://open.bigmodel.cn/api/paas/v4"
export LLM_MODEL="glm-4-flash"
export LLM_VISION_MODEL="glm-4v-flash"
```

---

## 6. 视频流分片传输（HTTP 206）、校园好友圈与实景演示素材

为覆盖课程全部 5 项加分点（大模型处理、敏感词过滤、活跃度统计图、视频流处理、好友），本分支同步补齐以下三项能力：

1. **HTTP `Range` / `206 Partial Content` 视频分片流式传输**（`backend/album/media.py`）：
   - `/media/<id>` 原生解析 RFC 9110 `Range: bytes=...` 请求头，采用 64 KiB 分块生成器流式输出，避免整段视频载入内存；对视频开放式 Range（如 `bytes=0-`）按 1 MiB 滑动窗口返回 `206 Partial Content`、`Content-Range`、`Accept-Ranges: bytes` 与 `X-Stream-Mode: chunked-206`，非法/越界 Range 规范返回 `416 Range Not Satisfiable`。
2. **轻量校园好友圈与关注/互关关系**（`backend/album/social.py`、`UserFollow` 表）：
   - 提供 `GET /api/users/<id>/relation`、`POST/DELETE /api/users/<id>/follow`、`GET /api/social/summary`、`GET /api/social/feed?scope=all|friends`；单向关注显示「已关注」，双方互关自动升级为「互关好友」。
   - 小程序首页新增 **「好友圈」** 频道（支持切换「全部关注 / 仅互关好友」）、详情页作者旁新增实时 **「+ 关注 / ✓ 已关注 / ⇄ 互关好友」** 按钮、「我的」页头展示好友/关注/粉丝统计。
3. **校园实景示范配图与短视频**（`backend/album/demo_assets/`、`backend/album/seed.py`）：
   - 内置 7 张统一 35mm 胶片质感的校园主题 JPEG（960×640，全部通过 `valid_jpeg` 校验）与 1 段 4 秒快启 H.264 MP4（`valid_mp4` 校验）；执行 `init-intelligence-demo` 时幂等挂载到演示作品并初始化互关好友关系。

---

## 7. 演示数据初始化与本地运行

使用新增的幂等 CLI 命令 `init-intelligence-demo` 可一键准备包含 `admin`、`student_a`–`student_e`、跨天多语义簇作品（含 11 张实景配图 + 1 段快启演示视频）、互关好友关系、评论、高分评分以及初始智能体画像的完整演示环境（重复执行不会产生重复行）：

```bash
SEED_ADMIN_PASSWORD="Admin1234" SEED_USER_PASSWORD="Student1234" \
  PYTHONPATH=backend .venv/bin/python -m flask --app album:create_app init-intelligence-demo

PYTHONPATH=backend .venv/bin/python -m flask --app album:create_app run --host 127.0.0.1 --port 5000
```

启动后访问 `http://127.0.0.1:5000/admin/login`（使用配置的管理员账号登录），即可通过顶部导航栏切换 **「数据大屏」**（`/admin/analytics`）与 **「智能体画像」**（`/admin/intelligence`）。

---

## 8. 实测验证结果

所有测试均在独立临时 `INSTANCE_PATH` 中执行，未污染仓库内 `instance/`：

| 验证项 | 执行命令 | 实测结果 |
| --- | --- | --- |
| **Python 自动化测试（认证 + 智能/AI/DFA/后台/流式/社交）** | `.venv/bin/python -m pytest tests/auth tests/intelligence -v` | **94 passed, 0 failed**（`tests/auth` 79 项 + `tests/intelligence` 15 项全链路用例） |
| **Python 严格静态类型检查** | `.venv/bin/python -m mypy backend` | **0 issues**（16 个后端源码文件全部通过 `--disallow-untyped-defs`） |
| **Python 代码规范检查** | `.venv/bin/python -m ruff check --ignore EXE002 backend tests/intelligence` | **All checks passed (0 errors)** |
| **小程序 TypeScript 类型检查与编译** | `npm run typecheck && npm run build:mini` | **0 errors** |
| **前端与后台静态脚本 ESLint** | `npm run lint` | **0 errors**（覆盖 `miniprogram`、`backend/album/static`、`tests-node`） |
| **小程序核心逻辑 Node 单测** | `npm test` | **32 passed, 0 failed**（`auth.test.cjs` 18 项 + `intelligence.test.cjs` 14 项） |
| **真实微信开发者工具模拟器 E2E 验收** | `miniprogram-automator` 连接微信开发者工具 + 实机截屏审图 | 19 项真机模拟器场景全部通过（首页实景相纸流、回忆册封面、AI 搜图、为你推荐与画像、好友圈与互关筛选、详情页实时取关/回关、视频播放与 `HTTP 206` 分片流、AI 看图配文、DFA 敏感词拦截、我的页社交统计），**0 Console 报错、0 异常** |
| **真实 Flask + Headless Chrome 可视化与 CSP 验收** | 临时进程启动 `init-intelligence-demo` + Playwright Chromium 1440×900 实测 | `/admin/analytics` 4 张纯 SVG 图表渲染完整、实时 DFA 绕过检测命中 3 词并正确掩码；`/admin/intelligence` 语义标签组、模式挖掘关联规则、4 位用户画像与 4 步 Agent 轨迹完整呈现；**0 CSP 违规、0 页面报错、0 HTTP 报错、0 水平溢出** |
| **真实在线大模型端到端冒烟（DeepSeek `deepseek-chat`）** | 临时进程环境变量注入（未落盘任何密钥）实测 4 条 LLM 链路 | `run_tag_semantic_agent`、`POST /api/ai/search`、`POST /api/ai/caption`（纯文本及暂存 PNG 视觉→纯文本自动降级）、`generate_weekly_summary` 全部返回 `engine == "llm"` 与高质量中文结果 |
