/* Agent Hub v0.6 Worktree Diff Modal & Lifecycle Actions */
window.AgentHubWorktree = (function () {
  let currentWtId = null;

  function renderDiffHtml(diffText, esc) {
    if (!diffText || !diffText.trim()) {
      return '<div class="empty" style="padding:18px">当前 worktree 暂无代码差异</div>';
    }
    return diffText.split('\n').map(line => {
      let cls = '';
      if (line.startsWith('+++') || line.startsWith('---') || line.startsWith('@@') || line.startsWith('diff --git')) {
        cls = 'hunk';
      } else if (line.startsWith('+')) {
        cls = 'add';
      } else if (line.startsWith('-')) {
        cls = 'del';
      }
      return `<div class="diff-line ${cls}">${esc(line)}</div>`;
    }).join('');
  }

  async function openDiff(wtId, deps) {
    currentWtId = wtId;
    const modal = document.getElementById('wt-modal');
    const metaEl = document.getElementById('wt-diff-meta');
    const viewEl = document.getElementById('wt-diff-view');
    const titleEl = document.getElementById('wt-diff-title');
    if (!modal) return;
    titleEl.textContent = 'Worktree Diff 审查';
    metaEl.textContent = '正在加载差异...';
    viewEl.innerHTML = '<div class="skeleton" style="height:180px;margin:10px"></div>';
    modal.classList.add('open');
    try {
      const data = await window.AgentHubAPI.request(`/api/worktrees/${encodeURIComponent(wtId)}/diff`);
      titleEl.textContent = `${data.agent_id} · ${data.branch_name}`;
      metaEl.textContent = `状态: ${data.status} | 领先提交: ${data.ahead_commits} | 变更文件: ${(data.files || []).length} | ${data.worktree_path}`;
      viewEl.innerHTML = renderDiffHtml(data.diff || data.stat || '', deps.esc);
    } catch (err) {
      metaEl.textContent = '加载失败';
      viewEl.innerHTML = `<div class="lane-err" style="margin:10px">${deps.esc(err.message)}</div>`;
    }
  }

  function closeDiff() {
    const modal = document.getElementById('wt-modal');
    if (modal) modal.classList.remove('open');
    currentWtId = null;
  }

  async function merge(wtId, strategy, deps) {
    const id = wtId || currentWtId;
    if (!id) return;
    try {
      const res = await window.AgentHubAPI.request(`/api/worktrees/${encodeURIComponent(id)}/merge`, {
        method: 'POST',
        body: JSON.stringify({ strategy: strategy || 'merge', cleanup: true })
      });
      deps.toast(res.ok ? `已${strategy === 'squash' ? ' Squash ' : ' '}合并并清理` : (res.error || '合并失败'));
      closeDiff();
      await deps.refreshAll(false);
    } catch (err) {
      deps.toast(`合并失败：${err.message}`);
    }
  }

  async function discard(wtId, deps) {
    const id = wtId || currentWtId;
    if (!id) return;
    try {
      const res = await window.AgentHubAPI.request(`/api/worktrees/${encodeURIComponent(id)}/discard`, {
        method: 'POST',
        body: '{}'
      });
      deps.toast(res.ok ? '已丢弃并清理 Worktree' : (res.error || '丢弃失败'));
      closeDiff();
      await deps.refreshAll(false);
    } catch (err) {
      deps.toast(`丢弃失败：${err.message}`);
    }
  }

  return {
    openDiff,
    closeDiff,
    merge,
    discard,
    getCurrentId: () => currentWtId
  };
})();
