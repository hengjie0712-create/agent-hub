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
      const vStatus = data.verification_status ? ` | 验收: ${data.verification_status}` : '';
      metaEl.textContent = `状态: ${data.status}${vStatus} | 领先提交: ${data.ahead_commits} | 变更文件: ${(data.files || []).length} | ${data.worktree_path}`;
      const vsEl = document.getElementById('wt-verify-status');
      if (vsEl) {
        if (data.verification && data.verification.status) {
          renderVerifyStatus(vsEl, data.verification, deps.esc);
        } else {
          vsEl.style.display = 'none';
        }
      }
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

  function renderVerifyStatus(el, ver, esc) {
    if (!el || !ver) return;
    const passed = ver.status === 'passed';
    el.style.display = 'block';
    el.style.borderColor = passed ? 'var(--ok, #16a34a)' : 'var(--danger, #dc2626)';
    const parts = [`<strong>${passed ? '✓ 验收通过' : '✗ 验收未通过'}</strong> (${esc(ver.status || '')})`];
    if (ver.command) {
      parts.push(`cmd rc=${esc(String(ver.command.exit_code))}: ${esc((ver.command.output || '').slice(0, 260))}`);
    }
    if (ver.review) {
      parts.push(`review [${esc(ver.review.reviewer_agent || '')}] ${esc(ver.review.verdict || '')}`);
    }
    el.innerHTML = parts.join(' · ');
  }

  async function verify(wtId, deps) {
    const id = wtId || currentWtId;
    if (!id) return;
    const cmdInput = document.getElementById('wt-verify-cmd');
    const vsEl = document.getElementById('wt-verify-status');
    const vcmd = (cmdInput?.value || '').trim();
    if (vsEl) {
      vsEl.style.display = 'block';
      vsEl.textContent = '正在执行独立验收…';
    }
    try {
      const payload = vcmd ? { verify_cmd: vcmd } : {};
      const res = await window.AgentHubAPI.request(`/api/worktrees/${encodeURIComponent(id)}/verify`, {
        method: 'POST',
        body: JSON.stringify(payload)
      });
      if (vsEl && res.verification) renderVerifyStatus(vsEl, res.verification, deps.esc);
      deps.toast(res.ok ? '独立验收通过' : (res.error || '独立验收未通过'));
      await deps.refreshAll(false);
    } catch (err) {
      if (vsEl) {
        vsEl.style.display = 'block';
        vsEl.textContent = `验收失败：${err.message}`;
      }
      deps.toast(`验收失败：${err.message}`);
    }
  }

  return {
    openDiff,
    closeDiff,
    verify,
    merge,
    discard,
    getCurrentId: () => currentWtId
  };
})();
