(() => {
    'use strict';
    const el = id => document.getElementById(id);
    let snapshot = null;
    let cacheVersion = 0;
    const regionLabels = new Map();
    const regionLabel = code => {
        if (!code) return '账号当前榜（地区未核实）';
        if (regionLabels.has(code)) return regionLabels.get(code);
        if (code === 'WORLD') return '全球 · WORLD';
        try { return `${new Intl.DisplayNames(['zh-CN'], {type:'region'}).of(code)} · ${code}`; }
        catch { return code; }
    };
    const make = (tag, text, className = '') => {
        const node = document.createElement(tag);
        if (text !== undefined) node.textContent = text;
        if (className) node.className = className;
        return node;
    };
    // Upstream strings are always text, never executable markup.
    const searchLink = (row, label, className = '') => {
        const link = make('a', label, className);
        const url = new URL('https://x.com/search');
        try { url.searchParams.set('q', new URL(row.search_url).searchParams.get('q') || row.name); }
        catch { url.searchParams.set('q', row.name); }
        url.searchParams.set('src', 'trend_click');
        link.href = url.href; link.target = '_blank'; link.rel = 'noopener noreferrer';
        return link;
    };
    const showError = message => { el('trendsError').textContent = message; el('trendsError').hidden = !message; };
    const captureTime = value => {
        const date = new Date(value);
        return Number.isNaN(date.getTime()) ? '时间未返回' : date.toLocaleString('zh-CN', {timeZone:'Asia/Shanghai', hour12:false});
    };
    function renderRows() {
        if (!snapshot) return;
        const needle = el('trendsSearch').value.trim().toLocaleLowerCase();
        const category = el('trendsCategory').value;
        const rows = snapshot.trends.filter(row => (!category || (row.category || '未分类') === category) &&
            [row.name, ...(row.related || [])].join(' ').toLocaleLowerCase().includes(needle));
        const fragment = document.createDocumentFragment();
        for (const row of rows) {
            const tr = make('tr');
            const rankCell = make('td');
            rankCell.append(make('span', row.rank ?? '—', `trends-rank${row.rank && row.rank <= 3 ? ' top' : ''}`));
            const nameCell = make('td');
            nameCell.append(searchLink(row, row.name, 'trends-name'));
            if (row.related?.length) nameCell.append(make('div', `关联：${row.related.join(' / ')}`, 'trends-related'));
            const count = row.post_count != null ? Number(row.post_count).toLocaleString('en-US') : (row.post_count_display || '未返回');
            const linkCell = make('td'); linkCell.append(searchLink(row, '搜索 ↗'));
            tr.append(rankCell, nameCell, make('td', row.category || '未分类'), make('td', count), linkCell);
            fragment.append(tr);
        }
        el('trendsRows').replaceChildren(fragment);
        el('trendsVisible').textContent = `显示 ${rows.length} / ${snapshot.trends.length} 条`;
        el('trendsNoMatch').hidden = rows.length !== 0;
    }
    function render(data, fresh) {
        if (data && (data.country_code || '') !== el('trendsRegion').value) data = null;
        snapshot = data;
        el('trendsEmpty').hidden = !!data;
        el('trendsSnapshot').hidden = !data;
        if (!data) { el('trendsStatus').textContent = `${regionLabel(el('trendsRegion').value)}：尚无该地区快照，请点击刷新。`; return; }
        el('trendsCount').textContent = data.trends.length;
        el('trendsPromotedCount').textContent = data.promoted.length;
        el('trendsTime').textContent = captureTime(data.captured_at);
        el('trendsComplete').textContent = data.complete ? `已读取结束 · ${data.page_count} 页` : '部分结果';
        el('trendsRegionDisplay').textContent = data.region_verified ? `${regionLabel(data.country_code)} · ${data.region_name} · WOEID ${data.region_woeid} · 响应位置已核对` :
            `账号当前榜 · 地区未独立核实${data.region_note ? ' · 旧备注：' + data.region_note : ''}`;
        el('trendsSourceNote').textContent = data.country_code ?
            `来源：trends/place 地区榜，按接口返回顺序编号，不保证与网页版 Trending 的条数及顺序完全一致。${data.upstream_as_of ? '上游榜单时间：' + captureTime(data.upstream_as_of) + '。' : ''}缺失数量不估算。` :
            '来源：GenericTimelineById 账号网页 Trending，保留接口排名；地区未独立核实。';
        el('trendsWarning').hidden = !data.warning; el('trendsWarning').textContent = data.warning || '';
        const options = [make('option', '全部分类')]; options[0].value = '';
        for (const value of [...new Set(data.trends.map(row => row.category || '未分类'))]) {
            const option = make('option', value); option.value = value; options.push(option);
        }
        el('trendsCategory').replaceChildren(...options);
        for (const format of ['csv', 'json']) {
            el(format === 'csv' ? 'trendsCsv' : 'trendsJson').href = `/api/twitter/trends/${encodeURIComponent(data.id)}/export?format=${format}`;
        }
        const ads = data.promoted.map(row => {
            const article = make('article', undefined, 'trends-promoted');
            article.append(searchLink(row, row.name));
            if (row.description) article.append(make('p', row.description));
            return article;
        });
        el('trendsPromotedRows').replaceChildren(...ads);
        el('trendsPromotedPanel').hidden = !ads.length;
        el('trendsStatus').textContent = `${fresh ? '刷新成功' : '上次快照（非实时）'} · ${regionLabel(data.country_code || '')} · ${captureTime(data.captured_at)} · ${data.trends.length} 条自然话题 / ${data.promoted.length} 条推广`;
        renderRows();
    }
    async function request(url, options) {
        const response = await fetch(url, {cache:'no-store', ...options});
        let data;
        try { data = await response.json(); } catch { throw new Error('服务响应异常，请检查控制台服务是否正常。'); }
        if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求失败，请检查参数或登录配置。');
        return data;
    }
    el('trendsSearch').addEventListener('input', renderRows);
    el('trendsCategory').addEventListener('change', renderRows);
    async function loadCache() {
        const version = ++cacheVersion;
        const code = el('trendsRegion').value;
        el('trendsRefresh').disabled = true;
        showError(''); render(null, false);
        try {
            const result = await request('/api/twitter/trends/latest?country_code=' + encodeURIComponent(code));
            if (version === cacheVersion) render(result.snapshot, false);
        } catch (error) { if (version === cacheVersion) showError(error.message); }
        finally { if (version === cacheVersion) el('trendsRefresh').disabled = false; }
    }
    el('trendsRegion').addEventListener('change', () => {
        try { localStorage.setItem('xTrendsCountry', el('trendsRegion').value); } catch { /* Selection persistence is optional. */ }
        el('trendsSearch').value = '';
        loadCache();
    });
    el('trendsRefresh').addEventListener('click', async () => {
        const button = el('trendsRefresh'); button.disabled = true; button.textContent = '正在获取…';
        el('trendsRegion').disabled = true;
        const code = el('trendsRegion').value;
        showError(''); el('trendsStatus').textContent = `正在请求 ${regionLabel(code)}，请稍候…`;
        try {
            const result = await request('/api/twitter/trends/refresh', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({country_code:code})});
            render(result.snapshot, true);
        } catch (error) {
            showError(error.message);
            el('trendsStatus').textContent = snapshot ? `刷新失败，保留上次快照 · ${captureTime(snapshot.captured_at)}` : '未获取到榜单，可检查登录 Cookie 与代理后重试。';
        } finally { button.disabled = false; button.textContent = '刷新 X 热榜 ↗'; el('trendsRegion').disabled = false; }
    });
    // Prevent a slow initial cache response from overwriting a user refresh.
    el('trendsRefresh').disabled = true;
    (async () => {
        let regionError = '';
        try {
            const result = await request('/api/twitter/trends/regions');
            const priorityGroup = make('optgroup'); priorityGroup.label = '业务地区 · 按截图优先级';
            const otherGroup = make('optgroup'); otherGroup.label = '其他 X 地区';
            const otherOption = make('option', '账号当前榜（地区未核实）'); otherOption.value = '';
            otherGroup.append(otherOption);
            const options = [otherOption];
            for (const region of result.regions) {
                if (region.label) regionLabels.set(region.code, region.label);
                const option = make('option', regionLabel(region.code) + (region.supported === false ? ' · 暂不支持' : ''));
                option.value = region.code; option.disabled = region.supported === false;
                if (option.disabled) option.title = region.unavailable_reason || 'X 当前未提供';
                (region.priority ? priorityGroup : otherGroup).append(option);
                options.push(option);
            }
            el('trendsRegion').replaceChildren(priorityGroup, otherGroup);
            const priorityRegions = result.regions.filter(region => region.priority);
            const unavailable = priorityRegions.filter(region => region.supported === false);
            el('trendsRegionAvailability').textContent = `截图中的 ${priorityRegions.length} 个业务地区已配置，X 当前提供 ${priorityRegions.length - unavailable.length} 个。` +
                (unavailable.length ? `暂不可用：${unavailable.map(region => `${region.code} ${region.display_name}`).join('、')}（不会用其他地区替代）。` : '') + '优先级不是热点排名。';
            let saved = null;
            try { saved = new URL(location.href).searchParams.get('country') ?? localStorage.getItem('xTrendsCountry'); } catch { /* Optional. */ }
            const validSaved = options.find(option => option.value === saved && !option.disabled);
            const firstPriority = options.find(option => option.parentElement === priorityGroup && !option.disabled);
            el('trendsRegion').value = (validSaved || firstPriority || otherOption).value;
            if (saved && options.some(option => option.value === saved && option.disabled)) {
                regionError = `${regionLabel(saved)} 当前不受 X 地区接口支持，未读取该地区榜单；已选择首个可用地区，请核对下拉选项。`;
            }
        } catch (error) { regionError = error.message + '；暂时只提供账号当前榜。'; }
        el('trendsRegion').disabled = false;
        await loadCache();
        if (regionError) showError(regionError);
    })();
})();
