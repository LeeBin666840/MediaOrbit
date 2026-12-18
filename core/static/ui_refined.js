/**
 * 解决问题：统一封装 MediaOrbit 数据资产画廊卡片的无封面平台极光占位、中文格式化互动数据条与线性 SVG 图标，
 * 消除无封面视频纯黑塌陷与原始英文字段（如 like_count: 1258132）直出的观感短板。
 * 整体位置：core/static/ui_refined.js，由 core/templates/index.html 与 core/templates/index_data.html 共同加载，
 * 通过 window.OrbitUI 暴露给两处 renderGallery 复用。
 * 设计取舍：纯原生零依赖 IIFE 实现，与现版无构建工具的 Jinja2 + 原生 JS 栈完全一致；图片加载失败时原地切换至精致占位而非隐藏整块封面。
 */
(function (global) {
    'use strict';

    const PLATFORM_ACCENTS = {
        xhs:       { color: '#ff3655', soft: 'rgba(255, 54, 85, 0.22)',  border: 'rgba(255, 54, 85, 0.44)',  short: '小' },
        douyin:    { color: '#25f4ee', soft: 'rgba(37, 244, 238, 0.20)', border: 'rgba(37, 244, 238, 0.44)', short: '抖' },
        channels:  { color: '#fa9d3b', soft: 'rgba(250, 157, 59, 0.22)', border: 'rgba(250, 157, 59, 0.44)', short: '视' },
        bilibili:  { color: '#22b9f1', soft: 'rgba(34, 185, 241, 0.22)', border: 'rgba(34, 185, 241, 0.44)', short: '哔' },
        kuaishou:  { color: '#ff5b22', soft: 'rgba(255, 91, 34, 0.22)',  border: 'rgba(255, 91, 34, 0.44)',  short: '快' },
        weibo:     { color: '#ff6a2a', soft: 'rgba(255, 106, 42, 0.22)', border: 'rgba(255, 106, 42, 0.44)', short: '微' },
        tieba:     { color: '#4e7dff', soft: 'rgba(78, 125, 255, 0.22)', border: 'rgba(78, 125, 255, 0.44)', short: '吧' },
        zhihu:     { color: '#2f7cf6', soft: 'rgba(47, 124, 246, 0.22)', border: 'rgba(47, 124, 246, 0.44)', short: '知' },
        tiktok:    { color: '#fe2c55', soft: 'rgba(254, 44, 85, 0.22)',  border: 'rgba(254, 44, 85, 0.44)',  short: 'Tk' },
        ins:       { color: '#e1306c', soft: 'rgba(225, 48, 108, 0.22)', border: 'rgba(225, 48, 108, 0.44)', short: 'In' },
        instagram: { color: '#e1306c', soft: 'rgba(225, 48, 108, 0.22)', border: 'rgba(225, 48, 108, 0.44)', short: 'In' },
        youtube:   { color: '#ff3b30', soft: 'rgba(255, 59, 48, 0.22)',  border: 'rgba(255, 59, 48, 0.44)',  short: 'Yt' },
        facebook:  { color: '#3b82f6', soft: 'rgba(59, 130, 246, 0.22)', border: 'rgba(59, 130, 246, 0.44)', short: 'Fb' },
        twitter:   { color: '#38bdf8', soft: 'rgba(56, 189, 248, 0.22)', border: 'rgba(56, 189, 248, 0.44)', short: 'X'  },
    };

    const SVG_ICONS = {
        heart: '<svg class="mo-svg-ico metric-ico-like" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/></svg>',
        comment: '<svg class="mo-svg-ico metric-ico-comment" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/></svg>',
        share: '<svg class="mo-svg-ico metric-ico-share" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" y1="13.51" x2="15.42" y2="17.49"/><line x1="15.41" y1="6.51" x2="8.59" y2="10.49"/></svg>',
        bookmark: '<svg class="mo-svg-ico metric-ico-collect" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z"/></svg>',
        eye: '<svg class="mo-svg-ico metric-ico-view" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>',
        play: '<svg class="mo-svg-ico" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="6 4 20 12 6 20 6 4"/></svg>',
        image: '<svg class="mo-svg-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2" ry="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.086-3.086a2 2 0 0 0-2.828 0L6 21"/></svg>',
        file: '<svg class="mo-svg-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 13H8"/><path d="M16 17H8"/><path d="M16 13h-2"/></svg>',
        ext: '<svg class="mo-svg-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/></svg>',
    };

    const METRIC_SPEC = [
        { keys: ['likes', 'like_count', 'digg_count', 'liked_count', 'attitudes_count', 'favorite_count', 'upvotes'], icon: 'heart', label: '赞' },
        { keys: ['comments', 'comment_count', 'comments_count', 'reply_count', 'replies'], icon: 'comment', label: '评' },
        { keys: ['shares', 'share_count', 'reposts_count', 'retweet_count', 'forwards'], icon: 'share', label: '转' },
        { keys: ['collects', 'collect_count', 'collected_count', 'bookmark_count', 'favorites'], icon: 'bookmark', label: '藏' },
        { keys: ['views', 'view_count', 'play_count', 'read_count', 'impressions'], icon: 'eye', label: '看' },
    ];

    function esc(s) {
        return String(s ?? '').replace(/[&<>"]/g, function (c) {
            return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c];
        });
    }

    function publicMediaUrl(value) {
        const url = String(value || '').trim();
        if (url.startsWith('//')) return 'https:' + url;
        if (url.startsWith('http://')) return 'https://' + url.slice(7);
        return url;
    }

    function formatCompactNum(val) {
        if (val === null || val === undefined || val === '') return '';
        const raw = String(val).trim();
        const num = Number(raw.replace(/,/g, ''));
        if (!Number.isFinite(num)) return raw;
        if (num >= 1e8) return (num / 1e8).toFixed(1).replace(/\.0$/, '') + '亿';
        if (num >= 1e4) return (num / 1e4).toFixed(1).replace(/\.0$/, '') + '万';
        return num.toLocaleString('zh-CN');
    }

    function extractStructuredMetrics(row) {
        const bag = Object.assign({}, row && typeof row.metrics === 'object' ? row.metrics : {});
        if (row && row.like_count != null && bag.likes == null && bag.like_count == null) {
            bag.like_count = row.like_count;
        }
        const items = [];
        METRIC_SPEC.forEach(function (spec) {
            for (let i = 0; i < spec.keys.length; i++) {
                const k = spec.keys[i];
                const v = bag[k];
                if (v !== '' && v !== null && v !== undefined) {
                    items.push({
                        icon: SVG_ICONS[spec.icon],
                        value: formatCompactNum(v),
                        label: spec.label,
                    });
                    break;
                }
            }
        });
        return items.slice(0, 4);
    }

    function buildPlaceholderHtml(platStyle, mediaKind, hintText) {
        const icon = mediaKind === 'video' ? SVG_ICONS.play : (mediaKind === 'image' ? SVG_ICONS.image : SVG_ICONS.file);
        return (
            '<div class="asset-card-placeholder" style="--card-accent:' + platStyle.color + ';--card-accent-soft:' + platStyle.soft + ';">' +
                '<div class="asset-placeholder-grid" aria-hidden="true"></div>' +
                '<div class="asset-play-badge">' + icon + '</div>' +
                '<span class="asset-placeholder-hint">' + esc(hintText) + '</span>' +
            '</div>'
        );
    }

    function fallbackThumb(imgEl) {
        const wrap = imgEl && imgEl.parentElement;
        if (!wrap) return;
        const kind = wrap.dataset.mediaKind || 'post';
        const plat = wrap.dataset.plat || '';
        const platStyle = PLATFORM_ACCENTS[plat] || { color: '#38bdf8', soft: 'rgba(56, 189, 248, 0.20)', border: 'rgba(56, 189, 248, 0.42)', short: 'M' };
        const hint = kind === 'video' ? '本地已落盘 · 待抽帧预览' : '图文记录 · 源封面暂不可达';
        wrap.classList.add('is-placeholder');
        imgEl.insertAdjacentHTML('afterend', buildPlaceholderHtml(platStyle, kind, hint));
        imgEl.remove();
    }

    function renderAssetCard(r, dataset, platformLabels) {
        const plat = String(r.platform || r.source || '').toLowerCase();
        const platName = (platformLabels && platformLabels[plat]) || plat || '未知来源';
        const platStyle = PLATFORM_ACCENTS[plat] || { color: '#38bdf8', soft: 'rgba(56, 189, 248, 0.20)', border: 'rgba(56, 189, 248, 0.42)', short: 'M' };
        const cover = publicMediaUrl(r.cover_url || r.avatar_url || r.previewUrl || r.remote_url || '');
        const isVideoUrl = /\.(mp4|mov|m3u8|webm)(\?|$)/i.test(cover);
        const typeStr = String(r.content_type || r.media_type || dataset || '').toLowerCase();
        const mediaKind = (isVideoUrl || /video|live|reel|aweme/.test(typeStr)) ? 'video' : (/image|photo|gallery|note/.test(typeStr) ? 'image' : 'post');
        const hasImgCover = Boolean(cover && !isVideoUrl);

        const title = r.title || r.name || r.text || r.remote_id || r.sourceId || '未命名记录';
        const desc = r.description || r.bio || (dataset === 'comment' ? '' : (r.text || '')) || '';
        const author = r.creator_name || r.name || (r.keyword ? ('关键词 · ' + r.keyword) : '');
        const tsVal = r.published_ts || r.updated_ts || r.ts;
        const timeStr = tsVal ? new Date(tsVal > 1e11 ? tsVal : tsVal * 1000).toLocaleDateString('zh-CN') : '';
        const linkUrl = r.source_url || r.profile_url || r.remote_url || r.previewUrl || r.sourceUrl || '';
        const metrics = extractStructuredMetrics(r);

        const typeBadge = typeStr ? typeStr.toUpperCase() : 'ITEM';
        const hintText = mediaKind === 'video' ? '本地已落盘 · 待抽帧预览' : (dataset === 'comment' ? '评论 / 互动记录' : '结构化文本资产');

        const thumbHtml = hasImgCover
            ? '<div class="asset-card-thumb" data-plat="' + esc(plat) + '" data-media-kind="' + mediaKind + '">' +
                '<img src="' + esc(cover) + '" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="window.OrbitUI && window.OrbitUI.fallbackThumb(this)">' +
                '<span class="asset-thumb-plat-badge" style="--card-accent:' + platStyle.color + ';--card-accent-border:' + platStyle.border + ';">' + esc(platName) + '</span>' +
                '<span class="asset-thumb-type-badge">' + esc(typeBadge) + '</span>' +
              '</div>'
            : '<div class="asset-card-thumb is-placeholder" data-plat="' + esc(plat) + '" data-media-kind="' + mediaKind + '">' +
                buildPlaceholderHtml(platStyle, mediaKind, hintText) +
                '<span class="asset-thumb-plat-badge" style="--card-accent:' + platStyle.color + ';--card-accent-border:' + platStyle.border + ';">' + esc(platName) + '</span>' +
                '<span class="asset-thumb-type-badge">' + esc(typeBadge) + '</span>' +
              '</div>';

        const metricsHtml = metrics.length
            ? '<div class="asset-metric-bar">' + metrics.map(function (m) {
                return '<span class="asset-metric-item" title="' + esc(m.label) + '">' + m.icon + '<span>' + esc(m.value) + '</span></span>';
            }).join('') + '</div>'
            : '<div class="asset-metric-bar is-empty"><span>暂无互动计数</span></div>';

        return (
            '<article class="asset-gallery-card">' +
                thumbHtml +
                '<div class="asset-card-body">' +
                    '<h4 class="asset-card-title">' + esc(title) + '</h4>' +
                    (desc ? '<p class="asset-card-desc">' + esc(desc) + '</p>' : '') +
                    '<div class="asset-card-author-row">' +
                        '<span class="asset-author-name">' + esc(author || '本地归档') + '</span>' +
                        (timeStr ? '<time class="asset-card-time">' + esc(timeStr) + '</time>' : '') +
                    '</div>' +
                '</div>' +
                '<footer class="asset-card-foot">' +
                    metricsHtml +
                    (linkUrl
                        ? '<a class="asset-source-link" href="' + esc(linkUrl) + '" target="_blank" rel="noopener noreferrer" title="打开源链接"><span>源链</span>' + SVG_ICONS.ext + '</a>'
                        : '') +
                '</footer>' +
            '</article>'
        );
    }

    global.OrbitUI = {
        renderAssetCard: renderAssetCard,
        fallbackThumb: fallbackThumb,
        formatCompactNum: formatCompactNum,
    };
})(window);
