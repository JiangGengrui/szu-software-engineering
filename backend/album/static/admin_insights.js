'use strict';

(function initAdminInsights() {
  const SVG_NS = 'http://www.w3.org/2000/svg';

  function svgEl(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach((key) => {
        if (attrs[key] !== null && attrs[key] !== undefined) {
          node.setAttribute(key, String(attrs[key]));
        }
      });
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function clearNode(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function createSvg(width, height) {
    return svgEl('svg', {
      viewBox: `0 0 ${width} ${height}`,
      class: 'svg-chart',
      role: 'presentation',
    });
  }

  function renderEmptySvg(container, message) {
    clearNode(container);
    const svg = createSvg(560, 220);
    svg.appendChild(
      svgEl('rect', {
        x: 20,
        y: 20,
        width: 520,
        height: 180,
        rx: 8,
        fill: '#f8fafd',
        stroke: '#e4e9f1',
      }),
    );
    svg.appendChild(
      svgEl(
        'text',
        {
          x: 280,
          y: 115,
          'text-anchor': 'middle',
          class: 'svg-label',
        },
        message,
      ),
    );
    container.appendChild(svg);
  }

  function renderDailyTrendChart(container, data) {
    if (!Array.isArray(data) || data.length === 0) {
      renderEmptySvg(container, '近 14 天暂无校园活跃趋势数据');
      return;
    }

    const width = 560;
    const height = 248;
    const padLeft = 42;
    const padRight = 18;
    const padTop = 20;
    const padBottom = 38;
    const plotW = width - padLeft - padRight;
    const plotH = height - padTop - padBottom;

    let maxVal = 0;
    data.forEach((item) => {
      maxVal = Math.max(maxVal, Number(item.works) || 0, Number(item.comments) || 0, Number(item.ratings) || 0);
    });
    const yMax = Math.max(4, Math.ceil(maxVal / 4) * 4);
    const ticks = 4;

    clearNode(container);
    const svg = createSvg(width, height);

    for (let i = 0; i <= ticks; i += 1) {
      const value = Math.round((yMax / ticks) * i);
      const y = padTop + plotH - (plotH * i) / ticks;
      svg.appendChild(
        svgEl('line', {
          x1: padLeft,
          y1: y.toFixed(1),
          x2: width - padRight,
          y2: y.toFixed(1),
          class: i === 0 ? 'svg-axis' : 'svg-grid',
        }),
      );
      svg.appendChild(
        svgEl(
          'text',
          {
            x: padLeft - 8,
            y: (y + 4).toFixed(1),
            'text-anchor': 'end',
            class: 'svg-label',
          },
          value,
        ),
      );
    }

    const step = plotW / data.length;
    const barW = Math.max(8, Math.min(20, step * 0.44));
    const commentPoints = [];
    const ratingPoints = [];

    data.forEach((item, index) => {
      const cx = padLeft + step * index + step / 2;
      const works = Number(item.works) || 0;
      const comments = Number(item.comments) || 0;
      const ratings = Number(item.ratings) || 0;

      const barH = (works / yMax) * plotH;
      const barY = padTop + plotH - barH;
      const rect = svgEl('rect', {
        x: (cx - barW / 2).toFixed(1),
        y: barY.toFixed(1),
        width: barW.toFixed(1),
        height: Math.max(barH, works > 0 ? 2 : 0).toFixed(1),
        rx: 3,
        fill: '#2F5597',
        opacity: '0.78',
      });
      rect.appendChild(
        svgEl('title', null, `${item.iso_date || item.date}：作品 ${works} · 评论 ${comments} · 评分 ${ratings}`),
      );
      svg.appendChild(rect);

      const cyComment = padTop + plotH - (comments / yMax) * plotH;
      const cyRating = padTop + plotH - (ratings / yMax) * plotH;
      commentPoints.push(`${cx.toFixed(1)},${cyComment.toFixed(1)}`);
      ratingPoints.push(`${cx.toFixed(1)},${cyRating.toFixed(1)}`);

      const showLabel = data.length <= 8 || index % 2 === 0 || index === data.length - 1;
      if (showLabel) {
        svg.appendChild(
          svgEl(
            'text',
            {
              x: cx.toFixed(1),
              y: height - 14,
              'text-anchor': 'middle',
              class: 'svg-label',
            },
            item.date || '',
          ),
        );
      }
    });

    svg.appendChild(
      svgEl('polyline', {
        points: commentPoints.join(' '),
        fill: 'none',
        stroke: '#287257',
        'stroke-width': 2.2,
        'stroke-linecap': 'round',
        'stroke-linejoin': 'round',
      }),
    );
    svg.appendChild(
      svgEl('polyline', {
        points: ratingPoints.join(' '),
        fill: 'none',
        stroke: '#c2703a',
        'stroke-width': 2.2,
        'stroke-linecap': 'round',
        'stroke-linejoin': 'round',
      }),
    );

    data.forEach((item, index) => {
      const cx = padLeft + step * index + step / 2;
      const comments = Number(item.comments) || 0;
      const ratings = Number(item.ratings) || 0;
      const cyComment = padTop + plotH - (comments / yMax) * plotH;
      const cyRating = padTop + plotH - (ratings / yMax) * plotH;

      const cDot = svgEl('circle', {
        cx: cx.toFixed(1),
        cy: cyComment.toFixed(1),
        r: 3.4,
        fill: '#ffffff',
        stroke: '#287257',
        'stroke-width': 2,
      });
      cDot.appendChild(svgEl('title', null, `${item.date} 评论：${comments}`));
      svg.appendChild(cDot);

      const rDot = svgEl('circle', {
        cx: cx.toFixed(1),
        cy: cyRating.toFixed(1),
        r: 3.4,
        fill: '#ffffff',
        stroke: '#c2703a',
        'stroke-width': 2,
      });
      rDot.appendChild(svgEl('title', null, `${item.date} 评分：${ratings}`));
      svg.appendChild(rDot);
    });

    container.appendChild(svg);
  }

  function renderTopTagsChart(container, data) {
    if (!Array.isArray(data) || data.length === 0) {
      renderEmptySvg(container, '暂无可见作品活动标签数据');
      return;
    }

    const items = data.slice(0, 10);
    const width = 560;
    const rowH = 24;
    const padTop = 10;
    const padBottom = 10;
    const height = Math.max(220, padTop + padBottom + items.length * rowH);
    const labelW = 108;
    const rightPad = 48;
    const trackW = width - labelW - rightPad;
    const maxCount = Math.max(1, ...items.map((item) => Number(item.count) || 0));
    const palette = ['#2F5597', '#3b64ad', '#4874bf', '#287257', '#358568', '#4658a8', '#5c6db8', '#1f7a7a', '#c2703a', '#6d7f99'];

    clearNode(container);
    const svg = createSvg(width, height);

    items.forEach((item, index) => {
      const y = padTop + index * rowH;
      const count = Number(item.count) || 0;
      const barW = Math.max(6, (count / maxCount) * trackW);
      const rawName = String(item.name || '');
      const displayName = rawName.length > 8 ? `${rawName.slice(0, 8)}…` : rawName;

      svg.appendChild(
        svgEl(
          'text',
          {
            x: labelW - 10,
            y: y + 15,
            'text-anchor': 'end',
            class: 'svg-label-strong',
          },
          displayName,
        ),
      );

      svg.appendChild(
        svgEl('rect', {
          x: labelW,
          y: y + 4,
          width: trackW,
          height: 14,
          rx: 7,
          fill: '#eef2f9',
        }),
      );

      const bar = svgEl('rect', {
        x: labelW,
        y: y + 4,
        width: barW.toFixed(1),
        height: 14,
        rx: 7,
        fill: palette[index % palette.length],
      });
      bar.appendChild(svgEl('title', null, `${rawName}：${count} 篇可见作品`));
      svg.appendChild(bar);

      svg.appendChild(
        svgEl(
          'text',
          {
            x: (labelW + trackW + 8).toFixed(1),
            y: y + 15,
            'text-anchor': 'start',
            class: 'svg-value',
          },
          count,
        ),
      );
    });

    container.appendChild(svg);
  }

  function renderRatingDistChart(container, data) {
    const normalized = [1, 2, 3, 4, 5].map((score) => {
      const found = Array.isArray(data)
        ? data.find((item) => Number(item.score) === score)
        : null;
      return { score, count: found ? Number(found.count) || 0 : 0 };
    });
    const total = normalized.reduce((acc, item) => acc + item.count, 0);
    if (total === 0) {
      renderEmptySvg(container, '暂无作品评分记录');
      return;
    }

    const width = 560;
    const height = 248;
    const padLeft = 42;
    const padRight = 24;
    const padTop = 26;
    const padBottom = 38;
    const plotW = width - padLeft - padRight;
    const plotH = height - padTop - padBottom;
    const maxCount = Math.max(1, ...normalized.map((item) => item.count));
    const yMax = Math.max(4, Math.ceil(maxCount / 4) * 4);
    const barColors = ['#b95c63', '#d08452', '#d7a13b', '#3f76b5', '#287257'];

    clearNode(container);
    const svg = createSvg(width, height);

    for (let i = 0; i <= 4; i += 1) {
      const value = Math.round((yMax / 4) * i);
      const y = padTop + plotH - (plotH * i) / 4;
      svg.appendChild(
        svgEl('line', {
          x1: padLeft,
          y1: y.toFixed(1),
          x2: width - padRight,
          y2: y.toFixed(1),
          class: i === 0 ? 'svg-axis' : 'svg-grid',
        }),
      );
      svg.appendChild(
        svgEl(
          'text',
          {
            x: padLeft - 8,
            y: (y + 4).toFixed(1),
            'text-anchor': 'end',
            class: 'svg-label',
          },
          value,
        ),
      );
    }

    const slot = plotW / normalized.length;
    const barW = Math.min(54, slot * 0.52);

    normalized.forEach((item, index) => {
      const cx = padLeft + slot * index + slot / 2;
      const barH = (item.count / yMax) * plotH;
      const barY = padTop + plotH - barH;
      const pct = Math.round((item.count / total) * 100);

      const rect = svgEl('rect', {
        x: (cx - barW / 2).toFixed(1),
        y: barY.toFixed(1),
        width: barW.toFixed(1),
        height: Math.max(barH, item.count > 0 ? 3 : 0).toFixed(1),
        rx: 5,
        fill: barColors[index],
      });
      rect.appendChild(svgEl('title', null, `${item.score} 星：${item.count} 条（${pct}%）`));
      svg.appendChild(rect);

      svg.appendChild(
        svgEl(
          'text',
          {
            x: cx.toFixed(1),
            y: (barY - 6).toFixed(1),
            'text-anchor': 'middle',
            class: 'svg-value',
          },
          `${item.count} (${pct}%)`,
        ),
      );

      svg.appendChild(
        svgEl(
          'text',
          {
            x: cx.toFixed(1),
            y: height - 14,
            'text-anchor': 'middle',
            class: 'svg-label-strong',
          },
          `${item.score} ★`,
        ),
      );
    });

    container.appendChild(svg);
  }

  function renderMediaBreakdownChart(container, media) {
    const counts = {
      image: Number(media && media.image) || 0,
      video: Number(media && media.video) || 0,
      text: Number(media && media.text) || 0,
    };
    const total = counts.image + counts.video + counts.text;
    if (total === 0) {
      renderEmptySvg(container, '暂无可见作品媒体结构数据');
      return;
    }

    const segments = [
      { key: 'image', label: '图片作品', count: counts.image, color: '#2F5597' },
      { key: 'video', label: '视频作品', count: counts.video, color: '#c2703a' },
      { key: 'text', label: '纯文字记录', count: counts.text, color: '#287257' },
    ];

    const width = 560;
    const height = 248;
    const cx = 148;
    const cy = 124;
    const radius = 76;
    const strokeW = 28;
    const circumference = 2 * Math.PI * radius;

    clearNode(container);
    const svg = createSvg(width, height);

    svg.appendChild(
      svgEl('circle', {
        cx,
        cy,
        r: radius,
        fill: 'none',
        stroke: '#eef2f9',
        'stroke-width': strokeW,
      }),
    );

    let offset = 0;
    segments.forEach((seg) => {
      if (seg.count <= 0) return;
      const segLen = (seg.count / total) * circumference;
      const arc = svgEl('circle', {
        cx,
        cy,
        r: radius,
        fill: 'none',
        stroke: seg.color,
        'stroke-width': strokeW,
        'stroke-dasharray': `${segLen.toFixed(2)} ${(circumference - segLen).toFixed(2)}`,
        'stroke-dashoffset': (-offset).toFixed(2),
        transform: `rotate(-90 ${cx} ${cy})`,
      });
      const pct = Math.round((seg.count / total) * 100);
      arc.appendChild(svgEl('title', null, `${seg.label}：${seg.count} 篇（${pct}%）`));
      svg.appendChild(arc);
      offset += segLen;
    });

    svg.appendChild(
      svgEl(
        'text',
        {
          x: cx,
          y: cy - 2,
          'text-anchor': 'middle',
          class: 'svg-donut-total',
        },
        total,
      ),
    );
    svg.appendChild(
      svgEl(
        'text',
        {
          x: cx,
          y: cy + 18,
          'text-anchor': 'middle',
          class: 'svg-donut-sub',
        },
        '可见作品总数',
      ),
    );

    const legendX = 284;
    let legendY = 66;
    segments.forEach((seg) => {
      const pct = total > 0 ? Math.round((seg.count / total) * 100) : 0;
      svg.appendChild(
        svgEl('rect', {
          x: legendX,
          y: legendY - 11,
          width: 12,
          height: 12,
          rx: 3,
          fill: seg.color,
        }),
      );
      svg.appendChild(
        svgEl(
          'text',
          {
            x: legendX + 20,
            y: legendY,
            class: 'svg-label-strong',
          },
          seg.label,
        ),
      );
      svg.appendChild(
        svgEl(
          'text',
          {
            x: legendX + 20,
            y: legendY + 18,
            class: 'svg-label',
          },
          `${seg.count} 篇 · 占比 ${pct}%`,
        ),
      );
      legendY += 52;
    });

    container.appendChild(svg);
  }

  function initCharts() {
    const dataNode = document.getElementById('analytics-data');
    if (!dataNode) return;
    let payload = null;
    try {
      payload = JSON.parse(dataNode.textContent || '{}');
    } catch (error) {
      console.error('Failed to parse analytics JSON payload', error);
      return;
    }

    const trendEl = document.getElementById('chart-daily-trend');
    const tagsEl = document.getElementById('chart-top-tags');
    const ratingEl = document.getElementById('chart-rating-dist');
    const mediaEl = document.getElementById('chart-media-breakdown');

    if (trendEl) renderDailyTrendChart(trendEl, payload.daily_trend);
    if (tagsEl) renderTopTagsChart(tagsEl, payload.top_tags);
    if (ratingEl) renderRatingDistChart(ratingEl, payload.rating_distribution);
    if (mediaEl) renderMediaBreakdownChart(mediaEl, payload.media_breakdown);
  }

  function renderMaskedText(paragraph, maskedText) {
    clearNode(paragraph);
    const parts = String(maskedText || '').split(/(\*+)/g);
    parts.forEach((part) => {
      if (!part) return;
      if (/^\*+$/.test(part)) {
        const mark = document.createElement('mark');
        mark.className = 'dfa-mask';
        mark.textContent = part;
        paragraph.appendChild(mark);
      } else {
        paragraph.appendChild(document.createTextNode(part));
      }
    });
  }

  function renderDfaResult(resultBox, payload) {
    clearNode(resultBox);
    resultBox.classList.remove('is-hidden');

    const head = document.createElement('div');
    head.className = 'dfa-result-head';

    const statusBadge = document.createElement('span');
    const hits = Array.isArray(payload.hits) ? payload.hits : [];
    const clean = Boolean(payload.clean) && hits.length === 0;
    statusBadge.className = clean ? 'badge active' : 'badge alert-badge';
    statusBadge.textContent = clean
      ? '检测通过 · 未命中敏感词'
      : `拦截命中 · 共 ${hits.length} 个敏感词`;
    head.appendChild(statusBadge);

    if (hits.length > 0) {
      const chips = document.createElement('div');
      chips.className = 'chips';
      hits.forEach((word) => {
        const chip = document.createElement('span');
        chip.className = 'chip chip-danger';
        chip.textContent = String(word);
        chips.appendChild(chip);
      });
      head.appendChild(chips);
    }

    resultBox.appendChild(head);

    const maskedP = document.createElement('p');
    maskedP.className = 'dfa-masked-text';
    renderMaskedText(maskedP, payload.masked || '');
    resultBox.appendChild(maskedP);
  }

  function renderDfaError(resultBox, message) {
    clearNode(resultBox);
    resultBox.classList.remove('is-hidden');
    const badge = document.createElement('span');
    badge.className = 'badge alert-badge';
    badge.textContent = message;
    resultBox.appendChild(badge);
  }

  function initDfaTester() {
    const input = document.getElementById('dfa-input');
    const checkBtn = document.getElementById('dfa-check-btn');
    const sampleBtn = document.getElementById('dfa-sample-btn');
    const resultBox = document.getElementById('dfa-result');
    if (!input || !checkBtn || !resultBox) return;

    async function runCheck() {
      const content = String(input.value || '');
      if (!content.trim()) {
        renderDfaError(resultBox, '请先输入需要检测的文本内容');
        return;
      }
      checkBtn.disabled = true;
      const originalLabel = checkBtn.textContent;
      checkBtn.textContent = '检测中…';
      try {
        const response = await window.fetch('/api/ai/check-text', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ text: content }),
        });
        const body = await response.json();
        if (!response.ok || body.code !== 0 || !body.data) {
          renderDfaError(resultBox, body.message || '敏感词检测接口返回异常');
          return;
        }
        renderDfaResult(resultBox, body.data);
      } catch (error) {
        console.error('DFA check request failed', error);
        renderDfaError(resultBox, '网络异常，无法连接敏感词检测服务');
      } finally {
        checkBtn.disabled = false;
        checkBtn.textContent = originalLabel;
      }
    }

    checkBtn.addEventListener('click', () => {
      runCheck();
    });

    if (sampleBtn) {
      sampleBtn.addEventListener('click', () => {
        input.value = '周末操场校园跑活动非常精彩！提醒大家远离赌 博、刷单诈骗与违.禁.品，共建健康校园社区。';
        runCheck();
      });
    }

    input.addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        runCheck();
      }
    });
  }

  initCharts();
  initDfaTester();
})();
