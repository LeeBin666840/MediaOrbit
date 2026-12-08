/* Isolated from collection controls. All content uses textContent, not HTML. */
(() => {
    const root = document.getElementById('twitterPublisher');
    if (!root) return;
    const el = id => document.getElementById(id);
    const endpoint = '/api/twitter/publish';
    let mode = 'thread', preview = null, revision = 0, busy = false, polling = false;
    let activeReceipt = null;
    const statusLabels = {queued:'排队中', running:'发布中', completed:'完成', partial:'部分已发布', failed:'失败', uncertain:'结果待人工核对'};
    function error(message = '') { el('publishError').hidden = !message; el('publishError').textContent = message; }
    function invalidate() {
        revision++;
        preview = null;
        el('publishPreview').hidden = true;
        el('publishConfirm').checked = false;
        el('publishStartBtn').disabled = true;
        const count = mode === 'thread' ? el('publishText').value.trim().split(/^\s*---[ \t]*$/m).length : 1;
        el('publishDraftHint').textContent = mode === 'thread'
            ? `当前约 ${count} 条；需要 2～25 条。不会自动切割正文或添加编号。`
            : '此模式只发送一条；正文里的 --- 不会分帖。';
    }
    function lock(value) {
        busy = value;
        root.querySelectorAll('input, textarea, button[data-publish-mode]').forEach(node => node.disabled = value);
        el('publishPreviewBtn').disabled = value;
        el('publishStartBtn').disabled = value || !preview || !el('publishConfirm').checked;
        if (!value) el('publishReplyTo').disabled = mode === 'post';
    }
    async function request(path, body) {
        const response = await fetch(endpoint + path, body === undefined ? {} : {
            method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body),
        });
        const data = await response.json();
        if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '请求参数不正确，请检查正文和选项');
        return data;
    }
    function renderReceipt(receipt) {
        const card = document.createElement('article'); card.className = 'publish-post-card';
        const title = document.createElement('strong');
        title.textContent = `@${receipt.account.handle} · ${statusLabels[receipt.status] || receipt.status} · ${receipt.published.length}/${receipt.total} 条`;
        const message = document.createElement('p'); message.textContent = receipt.message;
        card.append(title, message);
        receipt.published.forEach(post => {
            const link = document.createElement('a'); link.href = post.url;
            link.target = '_blank'; link.rel = 'noopener noreferrer';
            link.textContent = `第 ${post.index} 条 → ${post.id}`;
            card.append(link);
        });
        if (receipt.failed_index) {
            const hint = document.createElement('p');
            hint.textContent = `停止于第 ${receipt.failed_index} 条。${receipt.uncertain ? '这条可能已经发布，先检查 X 主页，不能直接重发。' : '已发布的帖子不会删除。要续发，请仅粘贴剩余正文，并把最后一条已发布链接填为回复目标，再重新预览确认。'}`;
            card.append(hint);
        }
        return card;
    }
    async function loadHistory() {
        try {
            const data = await request('/history');
            el('publishHistory').replaceChildren(...data.publications.map(renderReceipt));
            if (!data.publications.length) el('publishHistory').textContent = '暂无发布记录';
            const active = data.publications.find(item => ['queued','running'].includes(item.status));
            if (active && !polling) { activeReceipt = active.id; lock(true); poll(); }
        } catch (exc) { error(`发布记录读取失败：${exc.message}`); }
    }
    async function poll() {
        if (polling || !activeReceipt) return;
        polling = true;
        try {
            const receipt = await request(`/${activeReceipt}`);
            el('publishProgress').hidden = false;
            el('publishProgress').replaceChildren(renderReceipt(receipt));
            if (['queued','running'].includes(receipt.status)) {
                setTimeout(() => { polling = false; poll(); }, 1500);
                return;
            }
            activeReceipt = null; preview = null;
            el('publishPreview').hidden = true; el('publishConfirm').checked = false;
            lock(false); polling = false;
            await loadHistory();
        } catch (exc) {
            error(`暂时无法读取发布进度：${exc.message}。仍在核对，不会重新发帖；请勿重新提交。`);
            setTimeout(() => { polling = false; poll(); }, 3000);
            return;
        }
        polling = false;
    }
    root.querySelectorAll('[data-publish-mode]').forEach(button => button.addEventListener('click', () => {
        if (busy) return;
        mode = button.dataset.publishMode;
        root.querySelectorAll('[data-publish-mode]').forEach(node => node.classList.toggle('active', node === button));
        el('publishReplyLabel').textContent = mode === 'reply' ? '被回复推文链接或 ID（必填）' : '接到已有推文下（可选）';
        el('publishReplyTo').disabled = mode === 'post';
        el('publishInterval').parentElement.style.display = mode === 'thread' ? '' : 'none';
        invalidate(); error();
    }));
    ['publishText','publishReplyTo','publishInterval','publishAllowLong'].forEach(id => el(id).addEventListener('input', invalidate));
    el('publishFile').addEventListener('change', async () => {
        const file = el('publishFile').files[0];
        if (!file || busy) return;
        const selectedRevision = revision;
        if (file.size > 400000) { error('文件过大，请使用 400 KB 以内的 TXT/Markdown。'); return; }
        try {
            const text = await file.text();
            if (busy || selectedRevision !== revision) return;
            if (text.length > 100000) throw new Error('正文超过 100000 字符');
            el('publishText').value = text; invalidate(); error();
        } catch (exc) { error(`文件读取失败：${exc.message}；建议保存为 UTF-8。`); }
    });
    el('publishPreviewBtn').addEventListener('click', async () => {
        if (busy) return;
        invalidate(); error(); lock(true);
        try {
            preview = await request('/preview', {
                mode, text:el('publishText').value, reply_to:mode === 'post' ? '' : el('publishReplyTo').value,
                interval:Number(el('publishInterval').value), allow_long:el('publishAllowLong').checked,
            });
            el('publishAccount').textContent = `发布账号：@${preview.account.handle}（${preview.account.name}）`;
            el('publishConfirmText').textContent = `我已核对 @${preview.account.handle} 和全部 ${preview.posts.length} 条正文，确认真实发布。`;
            el('publishPreviewPosts').replaceChildren(...preview.posts.map((text, index) => {
                const card = document.createElement('article'); card.className = 'publish-post-card';
                const header = document.createElement('strong');
                header.textContent = `第 ${index + 1}/${preview.posts.length} 条 · 预计权重 ${preview.weights[index]}${preview.weights[index] > 280 ? ' · Premium 长推' : '/280'}`;
                const body = document.createElement('p'); body.className = 'publish-body'; body.textContent = text;
                card.append(header, body); return card;
            }));
            el('publishPreview').hidden = false;
        } catch (exc) { error(exc.message); }
        finally { lock(false); }
    });
    el('publishConfirm').addEventListener('change', () => el('publishStartBtn').disabled = busy || !preview || !el('publishConfirm').checked);
    el('publishStartBtn').addEventListener('click', async () => {
        if (busy || !preview || !el('publishConfirm').checked) return;
        const confirmedPreview = preview;
        activeReceipt = confirmedPreview.token;
        lock(true); error(); el('publishConfirm').checked = false;
        try {
            await request('/start', {token:confirmedPreview.token, expected_account:confirmedPreview.account.id, confirmed:true});
            poll();
        } catch (exc) {
            // Submission could have been accepted even if the response was lost.
            // Check the SAME token's receipt, never obtain a new token or resend.
            try {
                await request(`/${activeReceipt}`); poll();
            } catch (lookupError) {
                if (lookupError.message === '未找到发布记录') {
                    activeReceipt = null; preview = null; lock(false); el('publishPreview').hidden = true;
                    error(`提交未确认：${exc.message}。请核对发布记录后重新预览。`);
                } else {
                    error('提交响应丢失，正在核对同一发布记录，请勿重新提交。'); poll();
                }
            }
        }
    });
    el('publishHistoryBtn').addEventListener('click', loadHistory);
    invalidate(); loadHistory();
})();
