/* Agent Hub v0.7 Swarm-Style Cockpit Main Controller */
window.AgentHubApp = (function () {
  const UI = window.AgentHubUI;
  const API = window.AgentHubAPI;
  const WT = window.AgentHubWorktree;
  const TOPO = window.AgentHubTopology;

  const STATE = {
    overview: null,
    watchdog: null,
    watchdogProjectFilter: 'all',
    watchdogShowIdle: false,
    projects: [],
    activeAntigravityProject: '',
    cwdMenuOpen: false,
    stepPhaseMeta: {},
    handoffView: null,
    handoffShowPrev: false,
    runs: [],
    selectedAgentId: null,
    selectedRunId: null,
    currentRun: null,
    activeTab: 'overview',
    launcherProfile: 'standard',
    coreOpen: true,
    ecoOpen: false,
    overviewShowAllRuns: false,
    boardPromptOpen: false,
    memberPersonaDirty: false,
    memberPersonaPreview: false,
    memberPersonaDraft: { role: '', prompt: '' },
    editAgentId: null,
    expandedSteps: new Set(),
    rawSteps: new Set(),
    lastLaneSig: '',
    sse: null,
    sseConnected: false,
    refreshTimer: null,
    fallbackTimer: null,
    tickTimer: null,
    stepStartedAt: {},
    hitlPending: null,
    hitlTimer: null,
    hitlLeft: 0
  };

  let poller = null;

  function toast(msg) {
    const el = document.getElementById('toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.remove('show'), 2500);
  }

  function copyText(txt, label) {
    const lbl = label || '内容';
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(() => toast(`已复制${lbl}`)).catch(() => fallbackCopy(txt, lbl));
    } else {
      fallbackCopy(txt, lbl);
    }
  }
  function fallbackCopy(txt, label) {
    const ta = document.createElement('textarea');
    ta.value = txt; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); toast(`已复制${label}`); } catch (_) { toast('复制失败，请手动选取'); }
    document.body.removeChild(ta);
  }
  function copyCodeBlock(btn) {
    const code = btn?.closest('.md-pre-wrap')?.querySelector('pre code')?.textContent || '';
    if (code) copyText(code, '代码');
  }

  function applyLang(lang) {
    if (!window.AgentHubI18n) return;
    window.AgentHubI18n.setLang(lang);
    updateTabIndicator();
    renderActiveTab();
  }

  function applyTheme(mode) {
    const next = (mode === 'dark' || mode === 'light' || mode === 'system') ? mode : 'system';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('agenthub_theme', next); } catch (_) {}
    document.querySelectorAll('.theme-btn').forEach(btn => {
      btn.classList.toggle('active', btn.getAttribute('data-theme-opt') === next);
    });
    try { window.webkit?.messageHandlers?.agentHub?.postMessage({ action: 'theme', value: next }); } catch (_) {}
  }

  function updateTabIndicator() {
    const activeBtn = document.querySelector(`.swarm-tab[data-tab="${STATE.activeTab}"]`);
    const ind = document.getElementById('tab-indicator');
    if (!activeBtn || !ind) return;
    ind.style.width = `${activeBtn.offsetWidth}px`;
    ind.style.transform = `translateX(${activeBtn.offsetLeft}px)`;
  }

  function switchTab(tab) {
    if (!['overview', 'board', 'members', 'topology'].includes(tab)) return;
    STATE.activeTab = tab;
    document.querySelectorAll('.swarm-tab').forEach(btn => btn.classList.toggle('active', btn.getAttribute('data-tab') === tab));
    ['overview', 'board', 'members', 'topology'].forEach(t => {
      const el = document.getElementById(`view-${t}`);
      if (el) el.style.display = (t === tab) ? (t === 'board' ? 'flex' : 'block') : 'none';
    });
    updateTabIndicator();
    renderActiveTab();
  }

  function renderActiveTab() {
    UI.renderHeaderMeta(STATE);
    if (STATE.activeTab === 'overview') UI.renderOverviewTab(STATE);
    else if (STATE.activeTab === 'board') UI.renderBoardTab(STATE);
    else if (STATE.activeTab === 'members') UI.renderMembersTab(STATE);
    else if (STATE.activeTab === 'topology') {
      TOPO.render(document.getElementById('tab-topology'), STATE);
    }
  }

  function applyCoreState() {
    const body = document.getElementById('sidebar-core');
    const arrow = document.getElementById('core-arrow');
    if (body) body.classList.toggle('collapsed', !STATE.coreOpen);
    if (arrow) arrow.textContent = STATE.coreOpen ? '▴' : '▾';
  }

  function toggleCore() {
    STATE.coreOpen = !STATE.coreOpen;
    try { localStorage.setItem('agenthub_core_open', STATE.coreOpen ? '1' : '0'); } catch (_) {}
    applyCoreState();
  }

  function toggleEcosystem() {
    STATE.ecoOpen = !STATE.ecoOpen;
    document.getElementById('sidebar-eco').classList.toggle('collapsed', !STATE.ecoOpen);
    document.getElementById('eco-arrow').textContent = STATE.ecoOpen ? '▴' : '▾';
  }

  function toggleOverviewAllRuns() {
    STATE.overviewShowAllRuns = !STATE.overviewShowAllRuns;
    UI.renderOverviewTab(STATE);
  }

  function toggleBoardPrompt() {
    STATE.boardPromptOpen = !STATE.boardPromptOpen;
    UI.renderBoardTab(STATE);
  }

  function openRunInBoard(runId) {
    if (!runId) return;
    STATE.selectedRunId = runId;
    STATE.lastLaneSig = '';
    STATE.boardPromptOpen = false;
    UI.renderRunSwitcher(STATE);
    switchTab('board');
    loadRunDetail(runId);
  }

  function selectAgent(id) {
    if (STATE.selectedAgentId !== id) {
      STATE.memberPersonaDirty = false;
      STATE.memberPersonaPreview = false;
    }
    STATE.selectedAgentId = id;
    UI.renderSidebar(STATE);
    if (STATE.activeTab !== 'members' && STATE.activeTab !== 'topology') {
      switchTab('members');
    } else {
      renderActiveTab();
    }
  }

  function inspectFromTopology(id) {
    if (STATE.selectedAgentId !== id) {
      STATE.memberPersonaDirty = false;
      STATE.memberPersonaPreview = false;
    }
    STATE.selectedAgentId = id;
    UI.renderSidebar(STATE);
    if (STATE.activeTab === 'topology') {
      TOPO.render(document.getElementById('tab-topology'), STATE);
    } else {
      switchTab('members');
    }
  }

  function _syncDraftFromInputs() {
    const rEl = document.getElementById('member-role-input');
    const pEl = document.getElementById('member-sysprompt-input');
    const a = UI.getAgent(STATE, STATE.selectedAgentId);
    const b = a?.budget || {};
    STATE.memberPersonaDraft = {
      role: rEl ? rEl.value : (STATE.memberPersonaDirty ? STATE.memberPersonaDraft.role : (b.role_hint || '')),
      prompt: pEl ? pEl.value : (STATE.memberPersonaDirty ? STATE.memberPersonaDraft.prompt : (b.system_prompt || ''))
    };
  }

  function markMemberPersonaDirty() {
    STATE.memberPersonaDirty = true;
    _syncDraftFromInputs();
    const curRole = (document.getElementById('member-role-input')?.value || '').trim();
    document.querySelectorAll('.role-chip').forEach(btn => {
      btn.classList.toggle('active', btn.getAttribute('data-role-label') === curRole);
    });
  }

  function onMemberPersonaInput() {
    markMemberPersonaDirty();
    const pEl = document.getElementById('member-sysprompt-input');
    const cEl = document.getElementById('persona-char-count');
    if (pEl && cEl) cEl.textContent = String(pEl.value.length);
  }

  function pickRolePreset(label) {
    const rEl = document.getElementById('member-role-input');
    const pEl = document.getElementById('member-sysprompt-input');
    if (rEl) rEl.value = label;
    STATE.memberPersonaDirty = true;
    document.querySelectorAll('.role-chip').forEach(btn => {
      btn.classList.toggle('active', btn.getAttribute('data-role-label') === label);
    });
    const preset = (UI.ROLE_PRESETS || []).find(p => p.label === label);
    if (preset && pEl && !pEl.value.trim()) {
      pEl.value = preset.template;
      const cEl = document.getElementById('persona-char-count');
      if (cEl) cEl.textContent = String(pEl.value.length);
    }
    _syncDraftFromInputs();
  }

  function applySelectedRoleTemplate() {
    const roleVal = (document.getElementById('member-role-input')?.value || STATE.memberPersonaDraft.role || '').trim();
    const preset = (UI.ROLE_PRESETS || []).find(p => p.label === roleVal);
    if (!preset) {
      toast('请先点击上方一个预设角色标签');
      return;
    }
    STATE.memberPersonaPreview = false;
    STATE.memberPersonaDirty = true;
    STATE.memberPersonaDraft = { role: preset.label, prompt: preset.template };
    const prevDirty = STATE.memberPersonaDirty;
    STATE.memberPersonaDirty = false;
    UI.renderMembersTab(STATE);
    const rEl = document.getElementById('member-role-input');
    const pEl = document.getElementById('member-sysprompt-input');
    if (rEl) rEl.value = preset.label;
    if (pEl) pEl.value = preset.template;
    const cEl = document.getElementById('persona-char-count');
    if (cEl) cEl.textContent = String(preset.template.length);
    STATE.memberPersonaDirty = prevDirty;
    toast(`已套用「${preset.label}」模板（记得点保存）`);
  }

  function toggleMemberPersonaPreview() {
    _syncDraftFromInputs();
    const draft = { ...STATE.memberPersonaDraft };
    const wasDirty = STATE.memberPersonaDirty;
    STATE.memberPersonaPreview = !STATE.memberPersonaPreview;
    const a = UI.getAgent(STATE, STATE.selectedAgentId);
    const origBudget = a ? { ...(a.budget || {}) } : null;
    if (a && wasDirty) {
      a.budget = { ...(a.budget || {}), role_hint: draft.role, system_prompt: draft.prompt };
    }
    STATE.memberPersonaDirty = false;
    UI.renderMembersTab(STATE);
    if (a && origBudget && wasDirty) {
      a.budget = origBudget;
      STATE.memberPersonaDirty = true;
      STATE.memberPersonaDraft = draft;
    }
  }

  function clearMemberPersona() {
    STATE.memberPersonaPreview = false;
    STATE.memberPersonaDirty = true;
    const rEl = document.getElementById('member-role-input');
    const pEl = document.getElementById('member-sysprompt-input');
    if (pEl) {
      pEl.value = '';
      const cEl = document.getElementById('persona-char-count');
      if (cEl) cEl.textContent = '0';
    } else {
      STATE.memberPersonaDraft = { role: rEl ? rEl.value : STATE.memberPersonaDraft.role, prompt: '' };
      toggleMemberPersonaPreview();
      return;
    }
    _syncDraftFromInputs();
    toast('已清空草稿（点击「保存角色与指导」生效）');
  }

  async function saveMemberPersona(agentId) {
    _syncDraftFromInputs();
    const roleVal = (document.getElementById('member-role-input')?.value ?? STATE.memberPersonaDraft.role ?? '').trim();
    const promptVal = (document.getElementById('member-sysprompt-input')?.value ?? STATE.memberPersonaDraft.prompt ?? '').trim();
    try {
      const res = await API.request(`/api/budgets/${encodeURIComponent(agentId)}`, {
        method: 'POST',
        body: JSON.stringify({ role_hint: roleVal, system_prompt: promptVal })
      });
      const a = UI.getAgent(STATE, agentId);
      if (a && res.budget) a.budget = res.budget;
      STATE.memberPersonaDirty = false;
      STATE.memberPersonaPreview = false;
      STATE.memberPersonaDraft = { role: roleVal, prompt: promptVal };
      UI.renderSidebar(STATE);
      renderActiveTab();
      toast(promptVal ? `已保存 ${a?.name || agentId} 的角色与专属 Markdown 指导` : `已保存 ${a?.name || agentId} 的角色定位`);
    } catch (err) {
      toast(`保存失败：${err.message}`);
    }
  }

  function jumpToStep(stepId) {
    STATE.expandedSteps.add(String(stepId));
    STATE.lastLaneSig = '';
    switchTab('board');
    setTimeout(() => {
      const el = document.getElementById(`board-step-${stepId}`);
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }, 60);
  }

  function onSelectRunChange(id) {
    if (!id) return;
    STATE.selectedRunId = id;
    STATE.lastLaneSig = '';
    loadRunDetail(id);
  }

  function toggleStepExpand(stepId) {
    if (STATE.expandedSteps.has(stepId)) STATE.expandedSteps.delete(stepId);
    else STATE.expandedSteps.add(stepId);
    STATE.lastLaneSig = '';
    UI.renderBoardTab(STATE);
  }

  function toggleStepRaw(stepId) {
    if (STATE.rawSteps.has(stepId)) STATE.rawSteps.delete(stepId);
    else STATE.rawSteps.add(stepId);
    STATE.lastLaneSig = '';
    UI.renderBoardTab(STATE);
  }

  // Launcher Modal (+ 新建任务 / ⌘K)
  function setLauncherProfile(prof) {
    STATE.launcherProfile = (prof === 'long' || prof === 'loop') ? prof : 'standard';
    document.querySelectorAll('#lc-profile-group .seg-btn').forEach(b => {
      b.classList.toggle('active', b.getAttribute('data-prof') === STATE.launcherProfile);
    });
    const stdEl = document.getElementById('lc-std-opts');
    if (stdEl) stdEl.classList.toggle('open', STATE.launcherProfile === 'standard');
    document.getElementById('lc-long-opts').classList.toggle('open', STATE.launcherProfile === 'long');
    document.getElementById('lc-loop-opts').classList.toggle('open', STATE.launcherProfile === 'loop');
    updateDirMetaUI();
  }

  function updateDirMetaUI() {
    const cwdEl = document.getElementById('lc-cwd');
    const clearBtn = document.getElementById('lc-cwd-clear');
    const agyBtn = document.getElementById('lc-use-agy-proj');
    const warnEl = document.getElementById('lc-cwd-warn');
    const val = (cwdEl?.value || '').trim();
    if (clearBtn) clearBtn.classList.toggle('show', Boolean(val));
    if (agyBtn) {
      const agy = STATE.activeAntigravityProject || '';
      const showAgy = Boolean(agy && agy.replace(/\/+$/, '') !== val.replace(/\/+$/, ''));
      agyBtn.style.display = showAgy ? 'inline-flex' : 'none';
      if (showAgy) {
        const base = agy.split('/').filter(Boolean).pop() || agy;
        agyBtn.textContent = `使用当前活跃项目 (${base})`;
        agyBtn.title = agy;
      }
    }
    if (warnEl) {
      const kind = document.getElementById('lc-kind')?.value || 'delegate';
      const norm = val.replace(/\/+$/, '');
      const matched = (STATE.projects || []).find(p => String(p.path || '').replace(/\/+$/, '') === norm);
      if (kind === 'worktree' && norm && matched && matched.isGit === false) {
        warnEl.style.display = 'block';
        warnEl.textContent = '⚠ 当前所选目录未检测到 .git 仓库，worktree 隔离模式可能无法启动。';
      } else {
        warnEl.style.display = 'none';
      }
    }
  }

  async function loadProjects() {
    try {
      const data = await API.request('/api/projects');
      STATE.projects = Array.isArray(data.projects) ? data.projects : [];
      STATE.activeAntigravityProject = String(data.activeAntigravityProject || '');
      const dl = document.getElementById('hitl-projects-list');
      if (dl) {
        dl.innerHTML = STATE.projects.map(p => `<option value="${UI.esc(p.path)}">${UI.esc(p.name)}${p.isGit ? ' [Git]' : ''}</option>`).join('');
      }
      if (STATE.cwdMenuOpen) UI.renderProjectDropdown(STATE, document.getElementById('lc-cwd')?.value || '');
      updateDirMetaUI();
      return data;
    } catch (_) {
      return null;
    }
  }

  function openCwdMenu() {
    STATE.cwdMenuOpen = true;
    const menu = document.getElementById('lc-cwd-menu');
    if (menu) {
      UI.renderProjectDropdown(STATE, document.getElementById('lc-cwd')?.value || '');
      menu.classList.add('open');
    }
  }

  function closeCwdMenu() {
    STATE.cwdMenuOpen = false;
    document.getElementById('lc-cwd-menu')?.classList.remove('open');
  }

  function toggleCwdMenu() {
    if (STATE.cwdMenuOpen) closeCwdMenu();
    else {
      loadProjects();
      openCwdMenu();
      document.getElementById('lc-cwd')?.focus();
    }
  }

  function onCwdInput() {
    const val = (document.getElementById('lc-cwd')?.value || '').trim();
    try { localStorage.setItem('agenthub_last_cwd', val); } catch (_) {}
    updateDirMetaUI();
    if (!STATE.cwdMenuOpen) openCwdMenu();
    else UI.renderProjectDropdown(STATE, val);
  }

  function pickProjectDir(path) {
    const clean = String(path || '').trim();
    const el = document.getElementById('lc-cwd');
    if (el) el.value = clean;
    try { localStorage.setItem('agenthub_last_cwd', clean); } catch (_) {}
    closeCwdMenu();
    updateDirMetaUI();
  }

  function clearProjectDir() {
    const el = document.getElementById('lc-cwd');
    if (el) { el.value = ''; el.focus(); }
    try { localStorage.setItem('agenthub_last_cwd', ''); } catch (_) {}
    updateDirMetaUI();
    if (STATE.cwdMenuOpen) UI.renderProjectDropdown(STATE, '');
  }

  function useActiveAntigravityProject() {
    if (!STATE.activeAntigravityProject) return;
    pickProjectDir(STATE.activeAntigravityProject);
    toast('已填入当前活跃 Antigravity 项目');
  }

  async function toggleProjectPin(path, nextPinned) {
    if (!path) return;
    try {
      const data = await API.request('/api/projects/pin', {
        method: 'POST',
        body: JSON.stringify({ path, pinned: Boolean(nextPinned) })
      });
      STATE.projects = Array.isArray(data.projects) ? data.projects : STATE.projects;
      STATE.activeAntigravityProject = String(data.activeAntigravityProject || STATE.activeAntigravityProject || '');
      UI.renderProjectDropdown(STATE, document.getElementById('lc-cwd')?.value || '');
      toast(nextPinned ? '已收藏到项目列表顶部' : '已取消收藏');
    } catch (err) {
      toast(`操作失败：${err.message}`);
    }
  }

  function onNativeDirectoryPicked(path, targetId) {
    const tid = targetId || 'lc-cwd';
    const el = document.getElementById(tid);
    const clean = String(path || '').trim();
    if (!clean) return;
    if (el) el.value = clean;
    if (tid === 'lc-cwd') {
      try { localStorage.setItem('agenthub_last_cwd', clean); } catch (_) {}
      closeCwdMenu();
      updateDirMetaUI();
    }
    toast(`已选择目录：${clean.split('/').filter(Boolean).pop() || clean}`);
  }

  async function browseProjectDirectory(targetId) {
    const tid = targetId || 'lc-cwd';
    const curVal = (document.getElementById(tid)?.value || '').trim();
    const wk = window.webkit?.messageHandlers?.agentHub;
    if (wk && typeof wk.postMessage === 'function') {
      try {
        wk.postMessage({ action: 'pickDirectory', target: tid, initialPath: curVal });
        return;
      } catch (_) {}
    }
    try {
      const res = await API.request('/api/projects/browse', {
        method: 'POST',
        body: JSON.stringify({ initial_path: curVal || undefined })
      });
      if (res.ok && res.path) {
        onNativeDirectoryPicked(res.path, tid);
      } else if (!res.cancelled && res.error) {
        toast(res.error);
      }
    } catch (err) {
      toast(`唤起目录选择失败：${err.message}`);
    }
  }

  function openLauncher(agentId, profile) {
    UI.populateLauncherAgents(STATE, agentId || '');
    setLauncherProfile(profile || 'standard');
    const cwdEl = document.getElementById('lc-cwd');
    if (cwdEl) {
      let lastCwd = null;
      try { lastCwd = localStorage.getItem('agenthub_last_cwd'); } catch (_) {}
      if (lastCwd !== null) cwdEl.value = lastCwd;
    }
    closeCwdMenu();
    loadProjects();
    updateDirMetaUI();
    document.getElementById('launcher-modal').classList.add('open');
    setTimeout(() => document.getElementById('lc-prompt')?.focus(), 50);
  }

  function closeLauncher() {
    closeCwdMenu();
    document.getElementById('launcher-modal').classList.remove('open');
  }

  function collectLauncherPayload() {
    const prompt = (document.getElementById('lc-prompt')?.value || '').trim();
    const agent = (document.getElementById('lc-agent')?.value || '').trim();
    const kind = document.getElementById('lc-kind')?.value || 'delegate';
    const cwd = (document.getElementById('lc-cwd')?.value || '').trim() || undefined;
    try { localStorage.setItem('agenthub_last_cwd', cwd || ''); } catch (_) {}
    const prof = STATE.launcherProfile;
    const body = {
      kind,
      prompt,
      title: prompt.slice(0, 42),
      execution_profile: prof,
      enforce_priority: !agent,
      background: true,
      detach: prof !== 'standard'
    };
    if (agent) {
      body.agents = [agent];
      body.auto_fallback = false;
    }
    if (cwd) body.project_path = cwd;
    if (prof === 'standard') {
      body.timeout_preset = document.getElementById('lc-timeout-preset')?.value || 'auto';
    } else if (prof === 'long') {
      body.max_timeout_sec = Number(document.getElementById('lc-max-sec')?.value || 7200);
      body.idle_timeout_sec = Number(document.getElementById('lc-idle-sec')?.value || 600);
    } else if (prof === 'loop') {
      body.max_rounds = Number(document.getElementById('lc-rounds')?.value || 10);
      body.loop_interval_sec = Number(document.getElementById('lc-interval')?.value || 15);
      body.stop_marker = (document.getElementById('lc-marker')?.value || '').trim();
      body.min_quota_pct = Number(document.getElementById('lc-min-quota')?.value || 10);
      body.idle_timeout_sec = 600;
      body.max_timeout_sec = 7200;
    }
    const vcmd = (document.getElementById('lc-verify-cmd')?.value || '').trim();
    if (vcmd) body.verify_cmd = vcmd;
    return body;
  }

  function submitLauncher() {
    const payload = collectLauncherPayload();
    if (!payload.prompt) { toast('请先输入任务指令'); return; }
    closeLauncher();
    if (payload.kind === 'worktree' || payload.kind === 'write') {
      openHitlBar(payload);
      return;
    }
    executeDispatch(payload);
  }

  // HITL Confirmation Bar
  function openHitlBar(payload) {
    STATE.hitlPending = payload;
    STATE.hitlLeft = 30;
    document.getElementById('hitl-desc').textContent = `即将以 ${payload.kind} (${payload.execution_profile}) 模式执行：「${payload.prompt.slice(0, 34)}」`;
    document.getElementById('hitl-cwd').value = payload.project_path || '';
    document.getElementById('hitl-countdown').textContent = `HITL 确认 (${STATE.hitlLeft}s)`;
    document.getElementById('hitl-bar').classList.add('open');
    clearInterval(STATE.hitlTimer);
    STATE.hitlTimer = setInterval(() => {
      STATE.hitlLeft -= 1;
      if (STATE.hitlLeft <= 0) { closeHitlBar('确认超时，已默认取消'); return; }
      document.getElementById('hitl-countdown').textContent = `HITL 确认 (${STATE.hitlLeft}s)`;
    }, 1000);
  }
  function closeHitlBar(msg) {
    clearInterval(STATE.hitlTimer);
    STATE.hitlTimer = null;
    STATE.hitlPending = null;
    document.getElementById('hitl-bar')?.classList.remove('open');
    if (msg) toast(msg);
  }
  function confirmHitl(kindOverride) {
    if (!STATE.hitlPending) return;
    const payload = { ...STATE.hitlPending };
    const cwd = (document.getElementById('hitl-cwd')?.value || '').trim();
    if (cwd) payload.project_path = cwd;
    if (kindOverride) payload.kind = kindOverride;
    closeHitlBar('');
    executeDispatch(payload);
  }

  async function executeDispatch(payload) {
    try {
      const res = await API.request('/api/runs/start', { method: 'POST', body: JSON.stringify(payload) });
      document.getElementById('lc-prompt').value = '';
      toast(`已启动任务 ${res.run?.id || ''}${payload.execution_profile !== 'standard' ? ` (${payload.execution_profile})` : ''}`);
      await loadRuns();
      if (res.run?.id) {
        STATE.selectedRunId = res.run.id;
        STATE.lastLaneSig = '';
        UI.renderRunSwitcher(STATE);
        await loadRunDetail(res.run.id);
        switchTab('overview');
      }
      if (poller) poller.nudge();
    } catch (err) { toast(`派发失败：${err.message}`); }
  }

  async function pauseRun(runId) {
    try {
      await API.request(`/api/runs/${encodeURIComponent(runId)}/pause`, { method: 'POST', body: JSON.stringify({ reason: '用户在 Cockpit 手动暂停' }) });
      toast('已暂停任务');
      await refreshAll(false);
    } catch (err) { toast(`暂停失败：${err.message}`); }
  }
  async function resumeRun(runId) {
    try {
      await API.request(`/api/runs/${encodeURIComponent(runId)}/resume`, { method: 'POST', body: '{}' });
      toast('已恢复后台执行');
      await refreshAll(false);
      if (poller) poller.nudge();
    } catch (err) { toast(`恢复失败：${err.message}`); }
  }

  async function submitFollowup() {
    if (!STATE.selectedRunId || !STATE.currentRun) return;
    const input = document.getElementById('followup-input');
    const feedback = input.value.trim();
    if (!feedback) return;
    const btn = document.getElementById('btn-followup');
    btn.disabled = true;
    const isLoopLive = STATE.currentRun.execution_profile === 'loop'
      && ['running', 'queued', 'paused'].includes(STATE.currentRun.status);
    try {
      if (isLoopLive) {
        await API.request(`/api/runs/${encodeURIComponent(STATE.selectedRunId)}/steer`, {
          method: 'POST', body: JSON.stringify({ instruction: feedback })
        });
        toast('已注入中途纠偏指令（下一轮自动生效）');
      } else {
        await API.request(`/api/runs/${encodeURIComponent(STATE.selectedRunId)}/followup`, {
          method: 'POST', body: JSON.stringify({ feedback, background: true })
        });
        toast('已发起续轮追问');
      }
      input.value = '';
      STATE.lastLaneSig = '';
      await loadRunDetail(STATE.selectedRunId);
      if (poller) poller.nudge();
    } catch (err) { toast(`操作失败：${err.message}`); }
    finally { btn.disabled = false; }
  }

  async function cancelActiveRun() {
    if (!STATE.selectedRunId) return;
    try {
      await API.request(`/api/runs/${encodeURIComponent(STATE.selectedRunId)}/cancel`, { method: 'POST', body: '{}' });
      toast(`已终止任务 ${STATE.selectedRunId}`);
      await refreshAll(false);
    } catch (err) { toast(`终止失败：${err.message}`); }
  }

  function onModelChange(agentId) {
    const a = UI.getAgent(STATE, agentId);
    const mSel = document.getElementById('insp-model'), eSel = document.getElementById('insp-effort');
    if (!a || !mSel || !eSel) return;
    const efforts = (a.models?.options || []).find(o => o.id === mSel.value)?.efforts || [];
    const nextEffort = efforts.includes(eSel.value) ? eSel.value : (efforts.includes('medium') ? 'medium' : (efforts[0] || ''));
    eSel.innerHTML = UI.buildEffortOptions(a, mSel.value, nextEffort);
    saveModel(agentId);
  }
  async function saveModel(agentId) {
    const model = document.getElementById('insp-model')?.value || '';
    const effort = document.getElementById('insp-effort')?.value || '';
    const advEl = document.getElementById('insp-advisor');
    const body = { model, effort };
    if (advEl) body.advisor = advEl.value;
    try {
      const res = await API.request(`/api/budgets/${encodeURIComponent(agentId)}`, { method: 'POST', body: JSON.stringify(body) });
      const a = UI.getAgent(STATE, agentId);
      if (a) { a.budget = res.budget; a.models = res.models; if (res.quota) a.quota = res.quota; }
      UI.renderSidebar(STATE);
      renderActiveTab();
      toast(`${agentId} 模型已切换：${UI.formatModelDisplay(res.models) || res.models?.currentSpec || '默认'}`);
    } catch (err) { toast(`保存失败：${err.message}`); }
  }
  async function applyAdvisorPreset(agentId, model, effort, advisor) {
    try {
      const body = { model: model || '', effort: effort || '', advisor: advisor != null ? advisor : '' };
      const res = await API.request(`/api/budgets/${encodeURIComponent(agentId)}`, { method: 'POST', body: JSON.stringify(body) });
      const a = UI.getAgent(STATE, agentId);
      if (a) { a.budget = res.budget; a.models = res.models; if (res.quota) a.quota = res.quota; }
      UI.renderSidebar(STATE);
      renderActiveTab();
      toast(`${agentId} 已应用：${UI.formatModelDisplay(res.models) || res.models?.currentSpec || '默认'}`);
    } catch (err) { toast(`应用顾问模式失败：${err.message}`); }
  }
  async function saveQuotaPreset(agentId, presetId) {
    try {
      const res = await API.request(`/api/budgets/${encodeURIComponent(agentId)}`, { method: 'POST', body: JSON.stringify({ quota_preset: presetId }) });
      const a = UI.getAgent(STATE, agentId);
      if (a) { a.budget = res.budget; if (res.quota) a.quota = res.quota; }
      UI.renderSidebar(STATE);
      renderActiveTab();
      toast(`已切换套餐预设`);
    } catch (err) { toast(`切换失败：${err.message}`); }
  }
  async function togglePriority(agentId, nextVal) {
    try {
      await API.request(`/api/budgets/${encodeURIComponent(agentId)}`, {
        method: 'POST',
        body: JSON.stringify({ priority_dispatch: Boolean(nextVal) })
      });
      const a = UI.getAgent(STATE, agentId);
      const name = a?.name || agentId;
      toast(nextVal ? `★ 已将 ${name} 设为强制优先派发` : `已取消 ${name} 的强制优先派发`);
      await loadOverview(false);
      if (document.getElementById('launcher-modal')?.classList.contains('open')) {
        const curSel = document.getElementById('lc-agent')?.value || '';
        UI.populateLauncherAgents(STATE, curSel);
      }
    } catch (err) { toast(`设置优先失败：${err.message}`); }
  }
  async function toggleDormant(agentId, dormant) {
    try {
      await API.request(`/api/budgets/${encodeURIComponent(agentId)}`, { method: 'POST', body: JSON.stringify({ dormant }) });
      toast(dormant ? `${agentId} 已移至休眠` : `${agentId} 已唤醒至主力`);
      if (dormant && !STATE.ecoOpen) toggleEcosystem();
      await loadOverview(false);
    } catch (err) { toast(`操作失败：${err.message}`); }
  }
  async function clearCooldown(agentId) {
    try {
      await API.request(`/api/budgets/${encodeURIComponent(agentId)}/clear_cooldown`, { method: 'POST', body: '{}' });
      toast(`已解除 ${agentId} 冷却`);
      await loadOverview(false);
    } catch (err) { toast(`解除失败：${err.message}`); }
  }
  async function pingAgent(agentId) {
    const btn = document.getElementById(`btn-ping-${agentId}`);
    if (btn) { btn.disabled = true; btn.textContent = '测试中...'; }
    try {
      const res = await API.request(`/api/agents/${encodeURIComponent(agentId)}/test`, { method: 'POST', body: '{}' });
      toast(res.ok ? `${agentId} 连通正常 (${((res.duration_ms || 0) / 1000).toFixed(1)}s)` : `${agentId} 失败：${res.error || '未知错误'}`);
      await loadOverview(false);
    } catch (err) { toast(`测试失败：${err.message}`); }
    finally { if (btn) { btn.disabled = false; btn.textContent = '连通测试'; } }
  }
  function openBudgetModal(agentId) {
    const a = UI.getAgent(STATE, agentId); if (!a) return;
    const b = a.budget || {};
    STATE.editAgentId = agentId;
    document.getElementById('bm-icon').innerHTML = UI.renderAgentIcon(a.id, 28);
    document.getElementById('bm-title').textContent = `${a.name} · 高级预算与角色`;
    document.getElementById('bm-enabled').value = b.enabled === false ? '0' : '1';
    document.getElementById('bm-dormant').value = b.dormant ? '1' : '0';
    document.getElementById('bm-daily').value = b.daily_token_limit || '';
    document.getElementById('bm-weekly').value = b.weekly_token_limit || '';
    document.getElementById('bm-credit').value = b.monthly_credit_limit || '';
    document.getElementById('bm-role').value = b.role_hint || '';
    document.getElementById('budget-modal').classList.add('open');
  }
  function closeBudgetModal() {
    document.getElementById('budget-modal').classList.remove('open');
    STATE.editAgentId = null;
  }
  async function saveBudgetModal() {
    const id = STATE.editAgentId; if (!id) return;
    const body = {
      enabled: document.getElementById('bm-enabled').value === '1',
      dormant: document.getElementById('bm-dormant').value === '1',
      daily_token_limit: document.getElementById('bm-daily').value ? Number(document.getElementById('bm-daily').value) : 0,
      weekly_token_limit: document.getElementById('bm-weekly').value ? Number(document.getElementById('bm-weekly').value) : 0,
      monthly_credit_limit: document.getElementById('bm-credit').value ? Number(document.getElementById('bm-credit').value) : 0,
      role_hint: document.getElementById('bm-role').value.trim()
    };
    try {
      await API.request(`/api/budgets/${encodeURIComponent(id)}`, { method: 'POST', body: JSON.stringify(body) });
      closeBudgetModal();
      toast('已保存预算与角色配置');
      await loadOverview(false);
    } catch (err) { toast(`保存失败：${err.message}`); }
  }

  function openCalibrateModal(agentId) {
    const a = UI.getAgent(STATE, agentId); if (!a) return;
    const isCredit = agentId === 'workbuddy' || agentId === 'qoder';
    const q = a.quota || {};
    const cal = q.calibration || {};
    STATE.calAgentId = agentId;
    document.getElementById('cal-icon').innerHTML = UI.renderAgentIcon(a.id, 26);
    document.getElementById('cal-title').textContent = `${a.name} · 校准官方剩余额度`;
    document.getElementById('cal-credits-fields').style.display = isCredit ? 'grid' : 'none';
    document.getElementById('cal-pct-fields').style.display = isCredit ? 'none' : 'grid';
    document.getElementById('cal-btn-clear').style.display = q.calibrated ? 'inline-flex' : 'none';
    if (isCredit) {
      document.getElementById('cal-rem-credits').value = q.remaining != null ? Math.round(q.remaining) : '';
      document.getElementById('cal-limit-credits').value = cal.anchor_limit || q.limit || '';
      document.getElementById('cal-reset-date').value = cal.reset_at ? String(cal.reset_at).slice(0, 10) : '';
    } else {
      document.getElementById('cal-window').value = cal.window || 'fiveHour';
      document.getElementById('cal-rem-pct').value = q.remainingPercent != null ? Math.round(q.remainingPercent) : '';
      document.getElementById('cal-reset-hours').value = '';
    }
    document.getElementById('calibrate-modal').classList.add('open');
  }
  function closeCalibrateModal() {
    document.getElementById('calibrate-modal').classList.remove('open');
    STATE.calAgentId = null;
  }
  async function saveCalibrateModal() {
    const id = STATE.calAgentId; if (!id) return;
    const isCredit = id === 'workbuddy' || id === 'qoder';
    let payload = {};
    if (isCredit) {
      const remStr = document.getElementById('cal-rem-credits').value;
      if (remStr === '') { toast('请填写当前官方剩余积分'); return; }
      payload = { mode: 'credits', remaining: Number(remStr) };
      const limStr = document.getElementById('cal-limit-credits').value;
      if (limStr !== '') payload.limit = Number(limStr);
      const rDate = document.getElementById('cal-reset-date').value;
      if (rDate) payload.reset_at = `${rDate}T00:00:00Z`;
    } else {
      const pctStr = document.getElementById('cal-rem-pct').value;
      if (pctStr === '') { toast('请填写当前官方剩余比例'); return; }
      payload = {
        mode: 'percent',
        window: document.getElementById('cal-window').value || 'fiveHour',
        remaining_percent: Number(pctStr)
      };
      const rHours = document.getElementById('cal-reset-hours').value;
      if (rHours !== '' && Number(rHours) > 0) {
        payload.reset_at = new Date(Date.now() + Number(rHours) * 3600 * 1000).toISOString();
      }
    }
    try {
      await API.request(`/api/budgets/${encodeURIComponent(id)}/calibrate`, { method: 'POST', body: JSON.stringify(payload) });
      closeCalibrateModal();
      toast(`已保存 ${id} 额度校准锚点`);
      await loadOverview(false);
    } catch (err) { toast(`校准失败：${err.message}`); }
  }
  async function clearCalibration() {
    const id = STATE.calAgentId; if (!id) return;
    try {
      await API.request(`/api/budgets/${encodeURIComponent(id)}/calibrate`, { method: 'POST', body: JSON.stringify({ clear: true }) });
      closeCalibrateModal();
      toast(`已清除 ${id} 校准锚点，恢复估算`);
      await loadOverview(false);
    } catch (err) { toast(`清除失败：${err.message}`); }
  }

  async function loadOverview(force) {
    const data = await API.request(`/api/overview${force ? '?force=1' : ''}`);
    STATE.overview = data;
    UI.renderSidebar(STATE);
    renderActiveTab();
    return data;
  }
  async function loadWatchdog(refresh) {
    try {
      const data = await API.request(`/api/watchdog/sessions${refresh ? '?refresh=1' : ''}`);
      STATE.watchdog = data;
      UI.renderSidebar(STATE);
      if (STATE.activeTab === 'overview') UI.renderOverviewTab(STATE);
      return data;
    } catch (_) {
      return null;
    }
  }
  async function scanWatchdogNow() {
    try {
      await API.request('/api/watchdog/scan', { method: 'POST', body: '{}' });
      await loadWatchdog(false);
      toast('已完成上下文水位扫描');
    } catch (err) { toast(`扫描失败：${err.message}`); }
  }
  function setWatchdogProjectFilter(slug) {
    STATE.watchdogProjectFilter = slug || 'all';
    UI.renderOverviewTab(STATE);
  }
  function toggleWatchdogIdle() {
    STATE.watchdogShowIdle = !STATE.watchdogShowIdle;
    UI.renderOverviewTab(STATE);
  }
  async function triggerWatchdogCompress(convId) {
    try {
      await API.request(`/api/watchdog/sessions/${encodeURIComponent(convId)}/compress`, {
        method: 'POST', body: JSON.stringify({ async: true })
      });
      toast('已加入后台压缩队列（零阻塞）');
      await loadWatchdog(false);
    } catch (err) { toast(`触发压缩失败：${err.message}`); }
  }
  async function muteWatchdogSession(convId, unmute) {
    try {
      await API.request(`/api/watchdog/sessions/${encodeURIComponent(convId)}/mute`, {
        method: 'POST', body: JSON.stringify(unmute ? { unmute: true } : { minutes: 120 })
      });
      toast(unmute ? '已恢复该窗口提醒' : '已静音 2 小时');
      await loadWatchdog(false);
    } catch (err) { toast(`操作失败：${err.message}`); }
  }
  async function linkWatchdogParent(convId, parentId) {
    try {
      await API.request(`/api/watchdog/sessions/${encodeURIComponent(convId)}/link`, {
        method: 'POST', body: JSON.stringify({ parent_conv_id: parentId || '' })
      });
      toast(parentId ? '已绑定同项目接力链' : '已解除接力关联');
      await loadWatchdog(false);
    } catch (err) { toast(`关联失败：${err.message}`); }
  }
  async function launchHandoff(convId) {
    try {
      const res = await API.request(`/api/watchdog/sessions/${encodeURIComponent(convId)}/launch_handoff`, {
        method: 'POST', body: JSON.stringify({ open_app: true, copy_prompt: true })
      });
      toast(res.tip || '已复制交接指令并切到 Antigravity');
      await loadWatchdog(false);
    } catch (err) { toast(`一键交接失败：${err.message}`); }
  }
  function _renderHandoffModalContent() {
    const hv = STATE.handoffView;
    if (!hv) return;
    const MD = window.AgentHubMD;
    const sess = hv.session || {};
    document.getElementById('ho-modal-title').textContent = `交接单 · ${sess.title || sess.conversation_id?.slice(0, 8) || ''}`;
    const metaParts = [
      `项目: ${sess.project_name || '未归类'}`,
      `水位: ${Math.round(Number(sess.context_tokens || 0) / 1000)}K`,
      `引擎: ${sess.compressor_used || '尚未生成'}`,
      `版本: v${sess.handoff_version || 0}`
    ];
    if (sess.parent_conv_id) metaParts.push(`接力第 ${sess.chain_depth || 2} 窗`);
    document.getElementById('ho-modal-meta').textContent = metaParts.join(' · ') + ` · ${hv.handoff_path || ''}`;
    document.getElementById('ho-prompt-box').textContent = hv.prompt || '';
    const prevBtn = document.getElementById('ho-btn-prev');
    if (hv.prev_markdown) {
      prevBtn.style.display = 'inline-flex';
      prevBtn.textContent = STATE.handoffShowPrev ? '返回最新版' : '查看上一版';
    } else {
      prevBtn.style.display = 'none';
    }
    const mdText = STATE.handoffShowPrev ? (hv.prev_markdown || '') : (hv.markdown || '');
    const viewEl = document.getElementById('ho-md-view');
    viewEl.innerHTML = mdText
      ? (MD ? MD.render(mdText) : `<pre>${UI.esc(mdText)}</pre>`)
      : '<div class="empty">尚未生成交接单，点击下方「重新压缩」立即生成。</div>';
  }
  async function openHandoffModal(convId) {
    try {
      const data = await API.request(`/api/watchdog/sessions/${encodeURIComponent(convId)}/handoff`);
      STATE.handoffView = data;
      STATE.handoffShowPrev = false;
      _renderHandoffModalContent();
      document.getElementById('handoff-modal').classList.add('open');
    } catch (err) { toast(`读取交接单失败：${err.message}`); }
  }
  function closeHandoffModal() {
    document.getElementById('handoff-modal').classList.remove('open');
    STATE.handoffView = null;
  }
  function toggleHandoffPrev() {
    STATE.handoffShowPrev = !STATE.handoffShowPrev;
    _renderHandoffModalContent();
  }
  function copyCurrentHandoffPrompt() {
    if (STATE.handoffView?.prompt) copyText(STATE.handoffView.prompt, '交接指令');
  }
  function copyCurrentHandoffFull() {
    const md = STATE.handoffShowPrev ? STATE.handoffView?.prev_markdown : STATE.handoffView?.markdown;
    if (md) copyText(md, '交接单全文');
    else toast('当前暂无内容可复制');
  }
  async function recompressCurrentHandoff() {
    const cid = STATE.handoffView?.session?.conversation_id;
    if (!cid) return;
    toast('正在后台重新压缩…');
    try {
      await API.request(`/api/watchdog/sessions/${encodeURIComponent(cid)}/compress`, {
        method: 'POST', body: JSON.stringify({ async: false })
      });
      await loadWatchdog(false);
      await openHandoffModal(cid);
      toast('交接单已更新');
    } catch (err) { toast(`重新压缩失败：${err.message}`); }
  }
  async function launchCurrentHandoff() {
    const cid = STATE.handoffView?.session?.conversation_id;
    if (!cid) return;
    await launchHandoff(cid);
  }
  function _populateWatchdogModelSelects(agentId, currentSpec) {
    const mSel = document.getElementById('wc-model');
    const eSel = document.getElementById('wc-effort');
    if (!mSel || !eSel) return;
    if (!agentId || agentId === 'auto') {
      mSel.innerHTML = '<option value="">自动选择低耗模型</option>';
      eSel.innerHTML = '<option value="">默认</option>';
      mSel.disabled = true;
      eSel.disabled = true;
      return;
    }
    const a = UI.getAgent(STATE, agentId);
    mSel.disabled = false;
    eSel.disabled = false;
    const rawSpec = String(currentSpec || '').split('+')[0].split('@')[0];
    const parts = rawSpec.split('$');
    const curModel = parts[0] || '';
    const curEffort = parts[1] || '';
    const opts = a?.models?.options || [];
    mSel.innerHTML = '<option value="">CLI 默认模型</option>'
      + opts.map(o => `<option value="${UI.esc(o.id)}" ${o.id === curModel ? 'selected' : ''}>${UI.esc(o.label || o.id)}</option>`).join('')
      + (curModel && !opts.some(o => o.id === curModel) ? `<option value="${UI.esc(curModel)}" selected>${UI.esc(curModel)}</option>` : '');
    eSel.innerHTML = UI.buildEffortOptions(a || { models: { options: [] } }, curModel, curEffort);
  }
  function openWatchdogConfig() {
    const cfg = STATE.watchdog?.config || {};
    const aSel = document.getElementById('wc-agent');
    const agents = (STATE.overview?.agents || []).filter(a => a.id !== 'antigravity');
    const curAgent = cfg.compressor_agent || 'zcode';
    aSel.innerHTML = `<option value="auto" ${curAgent === 'auto' ? 'selected' : ''}>auto（优先 ZCode）</option>`
      + agents.map(a => {
          const tag = !a.cli?.available ? ' (未装)' : (a.cli?.needsSetup ? ' (待登录)' : '');
          return `<option value="${UI.esc(a.id)}" ${a.id === curAgent ? 'selected' : ''}>${UI.esc(a.name)}${tag}</option>`;
        }).join('');
    _populateWatchdogModelSelects(curAgent, cfg.compressor_model || '');
    document.getElementById('wc-enabled').value = cfg.enabled === false ? '0' : '1';
    document.getElementById('wc-auto-compress').value = cfg.auto_compress === false ? '0' : '1';
    document.getElementById('wc-notify-yellow').value = cfg.notify_yellow ? '1' : '0';
    document.getElementById('wc-notify-red').value = cfg.notify_red === false ? '0' : '1';
    document.getElementById('wc-yellow-tok').value = cfg.yellow_tokens || 300000;
    document.getElementById('wc-red-tok').value = cfg.red_tokens || 400000;
    document.getElementById('wc-yellow-lat').value = cfg.yellow_avg_latency_sec || 45;
    document.getElementById('wc-red-lat').value = cfg.red_step_latency_sec || 90;
    document.getElementById('wc-cooldown').value = cfg.notify_cooldown_min || 20;
    document.getElementById('wc-archive-days').value = cfg.archive_after_days || 3;
    document.getElementById('watchdog-cfg-modal').classList.add('open');
  }
  function closeWatchdogConfig() {
    document.getElementById('watchdog-cfg-modal').classList.remove('open');
  }
  function onWatchdogAgentChange() {
    const agentId = document.getElementById('wc-agent').value;
    _populateWatchdogModelSelects(agentId, '');
  }
  function onWatchdogModelChange() {
    const agentId = document.getElementById('wc-agent').value;
    const modelId = document.getElementById('wc-model').value;
    const a = UI.getAgent(STATE, agentId);
    const eSel = document.getElementById('wc-effort');
    if (eSel) eSel.innerHTML = UI.buildEffortOptions(a || { models: { options: [] } }, modelId, '');
  }
  async function saveWatchdogConfig() {
    const payload = {
      compressor_agent: document.getElementById('wc-agent').value,
      compressor_model: document.getElementById('wc-model').value,
      compressor_effort: document.getElementById('wc-effort').value || '',
      enabled: document.getElementById('wc-enabled').value === '1',
      auto_compress: document.getElementById('wc-auto-compress').value === '1',
      notify_yellow: document.getElementById('wc-notify-yellow').value === '1',
      notify_red: document.getElementById('wc-notify-red').value === '1',
      yellow_tokens: Number(document.getElementById('wc-yellow-tok').value || 300000),
      red_tokens: Number(document.getElementById('wc-red-tok').value || 400000),
      yellow_avg_latency_sec: Number(document.getElementById('wc-yellow-lat').value || 45),
      red_step_latency_sec: Number(document.getElementById('wc-red-lat').value || 90),
      notify_cooldown_min: Number(document.getElementById('wc-cooldown').value || 20),
      archive_after_days: Number(document.getElementById('wc-archive-days').value || 3)
    };
    try {
      await API.request('/api/watchdog/config', { method: 'POST', body: JSON.stringify(payload) });
      closeWatchdogConfig();
      await loadWatchdog(false);
      toast('已保存看门狗与压缩引擎设置');
    } catch (err) { toast(`保存失败：${err.message}`); }
  }
  async function loadRuns() {
    const data = await API.request('/api/runs?limit=30');
    STATE.runs = data.runs || [];
    UI.renderRunSwitcher(STATE);
    return STATE.runs;
  }
  async function loadRunDetail(id) {
    if (!id) { STATE.currentRun = null; renderActiveTab(); return; }
    try {
      const data = await API.request(`/api/runs/${encodeURIComponent(id)}`);
      STATE.currentRun = data.run || data;
      renderActiveTab();
    } catch (err) { toast(`加载任务失败：${err.message}`); }
  }
  async function refreshAll(force) {
    const btn = document.getElementById('btn-refresh');
    if (btn) btn.disabled = true;
    try {
      const [, runs] = await Promise.all([loadOverview(Boolean(force)), loadRuns(), loadWatchdog(Boolean(force))]);
      const targetId = STATE.selectedRunId || runs[0]?.id || null;
      if (targetId) {
        STATE.selectedRunId = targetId;
        await loadRunDetail(targetId);
      } else {
        STATE.currentRun = null;
        renderActiveTab();
      }
    } catch (err) { toast(`刷新失败：${err.message}`); }
    finally { if (btn) btn.disabled = false; }
  }
  function scheduleDebouncedRefresh(incOv, incRun) {
    clearTimeout(STATE.refreshTimer);
    STATE.refreshTimer = setTimeout(async () => {
      const jobs = [];
      if (incOv) jobs.push(loadOverview(false));
      if (incRun) jobs.push(loadRuns().then(() => STATE.selectedRunId ? loadRunDetail(STATE.selectedRunId) : null));
      try { await Promise.all(jobs); } catch (_) {}
    }, 150);
  }
  function setSseState(live) {
    STATE.sseConnected = live;
    document.getElementById('sse-badge').classList.toggle('live', live);
    document.getElementById('sse-text').textContent = live ? 'SSE Live' : '轮询兜底';
  }
  function handleEsc() {
    if (STATE.hitlPending) { closeHitlBar('已取消写入操作'); return true; }
    const hoModal = document.getElementById('handoff-modal');
    if (hoModal && hoModal.classList.contains('open')) { closeHandoffModal(); return true; }
    const wcModal = document.getElementById('watchdog-cfg-modal');
    if (wcModal && wcModal.classList.contains('open')) { closeWatchdogConfig(); return true; }
    const lm = document.getElementById('launcher-modal');
    if (lm && lm.classList.contains('open')) {
      if (STATE.cwdMenuOpen) { closeCwdMenu(); return true; }
      closeLauncher();
      return true;
    }
    const wtModal = document.getElementById('wt-modal');
    if (wtModal && wtModal.classList.contains('open')) { WT.closeDiff(); return true; }
    const bm = document.getElementById('budget-modal');
    if (bm && bm.classList.contains('open')) { closeBudgetModal(); return true; }
    const cm = document.getElementById('calibrate-modal');
    if (cm && cm.classList.contains('open')) { closeCalibrateModal(); return true; }
    window.webkit?.messageHandlers?.agentHub?.postMessage('close');
    return false;
  }
  function wtDeps() { return { esc: UI.esc, toast, refreshAll }; }

  function init() {
    let savedTheme = 'system';
    try { savedTheme = localStorage.getItem('agenthub_theme') || 'system'; } catch (_) {}
    try {
      const savedCore = localStorage.getItem('agenthub_core_open');
      if (savedCore === '0') STATE.coreOpen = false;
    } catch (_) {}
    applyCoreState();
    applyTheme(savedTheme);
    window.addEventListener('resize', updateTabIndicator);
    document.getElementById('lc-kind')?.addEventListener('change', updateDirMetaUI);
    document.addEventListener('click', e => {
      if (STATE.cwdMenuOpen && !e.target.closest('.dir-picker-wrap')) closeCwdMenu();
    });
    document.addEventListener('keydown', e => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        openLauncher('', 'standard');
        return;
      }
      if (e.key === 'Escape' && handleEsc()) { e.preventDefault(); return; }
      const tag = (document.activeElement?.tagName || '').toLowerCase();
      if (tag === 'input' || tag === 'textarea' || tag === 'select' || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === '1') switchTab('overview');
      else if (e.key === '2') switchTab('board');
      else if (e.key === '3') switchTab('members');
      else if (e.key === '4') switchTab('topology');
    });

    STATE.tickTimer = setInterval(() => {
      document.querySelectorAll('[data-timer-step][data-running="1"]').forEach(el => {
        const sid = el.getAttribute('data-timer-step');
        const started = STATE.stepStartedAt[sid];
        if (started) el.textContent = UI.fmtDuration(Date.now() - started);
      });
    }, 1000);

    window.__agentHubHandleEsc = handleEsc;
    if (window.AgentHubI18n) window.AgentHubI18n.applyDom(document);
    switchTab('overview');

    refreshAll(false).then(() => {
      API.connectSSE(STATE, {
        onState: setSseState,
        onBudget: () => scheduleDebouncedRefresh(true, false),
        onRunUpdate: payload => {
          if (payload.run_id && (!STATE.selectedRunId || payload.status === 'running' || payload.status === 'queued')) {
            if (!STATE.currentRun || !['running', 'queued'].includes(STATE.currentRun.status)) {
              STATE.selectedRunId = payload.run_id;
            }
          }
          scheduleDebouncedRefresh(true, true);
          if (poller) poller.nudge();
        },
        onStepProgress: p => {
          if (!p.run_id || p.run_id !== STATE.selectedRunId) return;
          const sid = String(p.step_id || '');
          const tEl = document.querySelector(`[data-timer-step="${CSS.escape(sid)}"]`);
          if (tEl && p.elapsed_ms) tEl.textContent = UI.fmtDuration(p.elapsed_ms);
          if (p.phase_meta && p.phase_meta.label) {
            STATE.stepPhaseMeta[sid] = p.phase_meta;
            const pEl = document.querySelector(`[data-phase-step="${CSS.escape(sid)}"]`);
            if (pEl) {
              pEl.textContent = p.phase_meta.label;
              pEl.style.display = 'inline-flex';
              pEl.classList.toggle('extended', p.phase_meta.phase === 'extended' || Number(p.phase_meta.extensions_used || 0) > 0);
              if (p.phase_meta.policy_summary) pEl.title = p.phase_meta.policy_summary;
            }
          }
          if (STATE.activeTab === 'board') {
            scheduleDebouncedRefresh(false, true);
          }
        },
        onWatchdogUpdate: () => { loadWatchdog(false); },
        onWatchdogAlert: p => {
          const lvl = p.alert_level === 'red' ? '红灯预警' : '黄灯提醒';
          const tokK = Math.round(Number(p.context_tokens || 0) / 1000);
          toast(`Antigravity ${lvl} (${tokK}K) · ${p.project_name || ''} ${p.title || ''}`);
          loadWatchdog(false);
        },
        onHandoffReady: p => {
          toast(`交接单已就绪：${p.project_name || ''} · ${p.title || ''}`);
          loadWatchdog(false);
          if (STATE.handoffView?.session?.conversation_id === p.conversation_id) {
            openHandoffModal(p.conversation_id);
          }
        }
      });
      poller = API.startAdaptivePolling(STATE, refreshAll);
    }).catch(err => {
      toast(`初始化失败：${err.message}`);
      poller = API.startAdaptivePolling(STATE, refreshAll);
    });
  }

  return {
    init, applyTheme, applyLang, switchTab, toggleCore, toggleEcosystem, toggleOverviewAllRuns, toggleBoardPrompt, openRunInBoard,
    selectAgent, inspectFromTopology, jumpToStep,
    pickRolePreset, applySelectedRoleTemplate, markMemberPersonaDirty, onMemberPersonaInput,
    toggleMemberPersonaPreview, clearMemberPersona, saveMemberPersona,
    onSelectRunChange, toggleStepExpand, toggleStepRaw,
    openLauncher, closeLauncher, setLauncherProfile, submitLauncher,
    loadProjects, openCwdMenu, closeCwdMenu, toggleCwdMenu, onCwdInput,
    pickProjectDir, clearProjectDir, useActiveAntigravityProject, toggleProjectPin,
    browseProjectDirectory, onNativeDirectoryPicked,
    confirmHitl, closeHitlBar, pauseRun, resumeRun, submitFollowup, cancelActiveRun,
    onModelChange, saveModel, applyAdvisorPreset, saveQuotaPreset, togglePriority, toggleDormant, clearCooldown, pingAgent,
    openBudgetModal, closeBudgetModal, saveBudgetModal,
    openCalibrateModal, closeCalibrateModal, saveCalibrateModal, clearCalibration,
    scanWatchdogNow, setWatchdogProjectFilter, toggleWatchdogIdle,
    triggerWatchdogCompress, muteWatchdogSession, linkWatchdogParent, launchHandoff,
    openHandoffModal, closeHandoffModal, toggleHandoffPrev,
    copyCurrentHandoffPrompt, copyCurrentHandoffFull, recompressCurrentHandoff, launchCurrentHandoff,
    openWatchdogConfig, closeWatchdogConfig, onWatchdogAgentChange, onWatchdogModelChange, saveWatchdogConfig,
    refreshAll, copyText, copyCodeBlock,
    openWorktreeDiff: wtId => WT.openDiff(wtId, wtDeps()),
    closeWorktreeDiff: () => WT.closeDiff(),
    verifyWorktree: wtId => WT.verify(wtId, wtDeps()),
    mergeWorktree: (wtId, strategy) => WT.merge(wtId, strategy, wtDeps()),
    discardWorktree: wtId => WT.discard(wtId, wtDeps())
  };
})();

window.AgentHubApp.init();
