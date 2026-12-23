/* Agent Hub v0.7 Swarm-Style 4-Tab Cockpit UI Renderers */
window.AgentHubUI = (function () {
  const MD = window.AgentHubMD;
  const STATUS_MAP = {
    ready: 'CLI 就绪',
    running: 'Working',
    paused: '已暂停',
    budget_warn: '接近上限',
    cooldown: '冷却中',
    unavailable: '未就绪',
    disabled: '已停用',
    dormant: '按需休眠',
    uninstalled: '未安装',
    core: 'Command Core',
    queued: '排队中',
    succeeded: 'Done',
    failed: 'Failed',
    cancelled: 'Cancelled'
  };
  const PROFILE_LABEL = {
    standard: '标准',
    long: '长程单次',
    loop: '持续循环 Loop'
  };
  const TIER_LABEL = {
    core: 'COMMAND CORE',
    active: 'ACTIVE FLEET',
    dormant: '按需休眠',
    uninstalled: '未安装'
  };

  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function renderAgentIcon(agentId, size) {
    const sz = size || 26;
    return `<img class="agent-icon-img" src="/api/icon/${encodeURIComponent(agentId)}" alt="${esc(agentId)}" width="${sz}" height="${sz}" style="width:${sz}px;height:${sz}px" loading="lazy" />`;
  }
  function fmtTok(n) {
    n = Number(n || 0);
    if (n >= 1e8) return (n / 1e8).toFixed(2) + '亿';
    if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
    if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k';
    return String(Math.round(n));
  }
  function fmtUSD(v) {
    const n = Number(v || 0);
    if (n <= 0) return '$0.00';
    if (n < 0.01) return '<$0.01';
    return '$' + n.toFixed(2);
  }
  function fmtDuration(ms) {
    const sec = Math.max(0, Math.floor((ms || 0) / 1000));
    if (sec < 60) return `${sec}s`;
    const m = Math.floor(sec / 60), s = sec % 60;
    if (m < 60) return `${m}m${String(s).padStart(2, '0')}s`;
    return `${Math.floor(m / 60)}h${String(m % 60).padStart(2, '0')}m`;
  }
  function remBarColor(remPct) {
    if (remPct == null) return 'var(--dim)';
    if (remPct <= 15) return 'var(--err)';
    if (remPct <= 35) return 'var(--warn)';
    return 'var(--ok)';
  }
  function fmtCountdown(iso) {
    if (!iso) return '';
    const ms = Date.parse(iso) - Date.now();
    if (!Number.isFinite(ms) || ms <= 0) return '即将恢复';
    const m = Math.floor(ms / 60000), s = Math.floor((ms % 60000) / 1000);
    return m > 0 ? `${m}分${s}秒` : `${s}秒`;
  }
  function getAgent(state, id) {
    return (state.overview?.agents || []).find(a => a.id === id) || null;
  }
  function agentTier(a) {
    if (!a) return 'uninstalled';
    if (a.tier) return a.tier;
    if (a.id === 'antigravity') return 'core';
    if (!a.cli?.available && !a.installed) return 'uninstalled';
    return a.budget?.dormant ? 'dormant' : 'active';
  }
  function agentQuotaPct(a) {
    const q = a?.quota;
    if (q && typeof q.remainingPercent === 'number' && Number.isFinite(q.remainingPercent)) return q.remainingPercent;
    const wins = a?.usage?.windows || [];
    if (wins.length) {
      const vals = wins.map(w => Number(w.remainingPercent)).filter(Number.isFinite);
      if (vals.length) return Math.min(...vals);
    }
    return null;
  }
  function agentDotClass(a) {
    const tier = agentTier(a);
    if (tier === 'core') return 'core';
    if (a.activeRunCount > 0) return 'working';
    if (tier === 'uninstalled') return 'uninstalled';
    if (tier === 'dormant') return 'dormant';
    if (a.budget?.cooldown_active) return 'cooldown';
    if (a.health?.status === 'budget_warn') return 'warn';
    if (a.health?.status === 'ready') return 'ready';
    return 'dormant';
  }
  function oneLine(text, limit) {
    const clean = String(text || '').replace(/[#*`>|]/g, ' ').replace(/\s+/g, ' ').trim();
    const max = limit || 86;
    return clean.length > max ? clean.slice(0, max) + '…' : clean;
  }

  function renderRunSwitcher(state) {
    const sel = document.getElementById('run-switcher');
    if (!sel) return;
    if (!state.runs.length) {
      sel.innerHTML = '<option value="">暂无任务记录</option>';
      return;
    }
    if (!state.runs.some(r => r.id === state.selectedRunId)) state.selectedRunId = state.runs[0].id;
    sel.innerHTML = state.runs.map(r => {
      const icon = (r.status === 'running' || r.status === 'queued') ? '⚡ '
        : r.status === 'paused' ? '⏸ '
        : r.status === 'succeeded' ? '✓ '
        : r.status === 'failed' ? '✗ ' : '';
      const prof = r.execution_profile && r.execution_profile !== 'standard' ? ` · ${r.execution_profile}` : '';
      return `<option value="${esc(r.id)}" ${r.id === state.selectedRunId ? 'selected' : ''}>${icon}${esc((r.title || r.id).slice(0, 28))}${esc(prof)}</option>`;
    }).join('');
  }

  function renderAgentRowHtml(state, a) {
    const tier = agentTier(a);
    const selected = a.id === state.selectedAgentId;
    const rem = agentQuotaPct(a);
    const dotCls = agentDotClass(a);
    let roleTxt = '';
    if (a.activeRunCount > 0) roleTxt = `执行中 · ${a.activeRunCount} 任务`;
    else if (tier === 'uninstalled') roleTxt = '未安装';
    else if (tier === 'dormant') roleTxt = '按需休眠';
    else if (a.budget?.cooldown_active) roleTxt = `冷却 · ${fmtCountdown(a.budget.cooldown_until)}`;
    else roleTxt = a.budget?.role_hint || a.models?.currentModel || '就绪';

    const barWidth = rem != null ? Math.max(0, Math.min(100, rem)) : 0;
    const pctTxt = rem != null ? `${Math.round(rem)}%` : (tier === 'uninstalled' ? '-' : '-');
    const quickBtn = (tier === 'active' || tier === 'dormant')
      ? `<button class="quick-long-btn" title="向它派发长任务" onclick="event.stopPropagation();window.AgentHubApp.openLauncher('${esc(a.id)}', 'long')">⚡</button>`
      : '';
    let wdBadge = '';
    if (tier === 'core' && state.watchdog?.summary) {
      const ws = state.watchdog.summary;
      if (ws.redCount > 0) wdBadge = `<span class="wd-mini-badge red" title="Antigravity 红灯窗口数">红 ${ws.redCount}</span>`;
      else if (ws.yellowCount > 0) wdBadge = `<span class="wd-mini-badge yellow" title="Antigravity 黄灯窗口数">黄 ${ws.yellowCount}</span>`;
    }
    return `<div class="agent-row ${selected ? 'selected' : ''} ${tier === 'uninstalled' ? 'uninstalled' : ''}" onclick="window.AgentHubApp.selectAgent('${esc(a.id)}')">
      <div class="agent-row-top">
        ${renderAgentIcon(a.id, 25)}
        <div class="agent-row-info">
          <div class="agent-row-name">${esc(a.name)}${a.running ? ' <span class="gui-dot" title="桌面端运行中"></span>' : ''}${wdBadge}</div>
          <div class="agent-row-role">${esc(roleTxt)}</div>
        </div>
        ${quickBtn}
        <span class="state-dot ${dotCls}"></span>
      </div>
      <div class="mini-quota">
        <div class="mini-bar-bg"><div class="mini-bar-fg" style="width:${barWidth}%;background:${remBarColor(rem)}"></div></div>
        <span class="mini-pct">${esc(pctTxt)}</span>
      </div>
    </div>`;
  }

  function renderSidebar(state) {
    const agents = state.overview?.agents || [];
    if (!agents.length) {
      document.getElementById('sidebar-active').innerHTML =
        '<div class="skeleton skeleton-row"></div><div class="skeleton skeleton-row"></div><div class="skeleton skeleton-row"></div>';
      return;
    }
    const core = agents.filter(a => agentTier(a) === 'core');
    const active = agents.filter(a => agentTier(a) === 'active');
    active.sort((x, y) => (y.activeRunCount > 0 ? 1 : 0) - (x.activeRunCount > 0 ? 1 : 0));
    const eco = agents.filter(a => ['dormant', 'uninstalled'].includes(agentTier(a)));

    document.getElementById('count-core').textContent = `(${core.length})`;
    document.getElementById('count-active').textContent = `(${active.length})`;
    document.getElementById('count-eco').textContent = `(${eco.length})`;

    document.getElementById('sidebar-core').innerHTML = core.map(a => renderAgentRowHtml(state, a)).join('') || '';
    document.getElementById('sidebar-active').innerHTML = active.map(a => renderAgentRowHtml(state, a)).join('') || '<div class="empty" style="padding:10px;font-size:11px">暂无主力 Agent</div>';
    document.getElementById('sidebar-eco').innerHTML = eco.map(a => renderAgentRowHtml(state, a)).join('') || '<div class="empty" style="padding:8px;font-size:11px">全部已启用</div>';

    if (!state.selectedAgentId || !agents.some(a => a.id === state.selectedAgentId)) {
      const pick = active[0] || core[0] || eco[0];
      if (pick) state.selectedAgentId = pick.id;
    }
  }

  function renderHeaderMeta(state) {
    const run = state.currentRun;
    const titleEl = document.getElementById('swarm-title');
    if (titleEl) {
      titleEl.textContent = run ? (run.title || run.id) : 'Agent Hub 舰队工作台';
    }
    const pillsEl = document.getElementById('swarm-head-pills');
    if (pillsEl) {
      const parts = [];
      if (run) {
        const prof = run.execution_profile || 'standard';
        if (prof !== 'standard') parts.push(`<span class="pill profile">${esc(PROFILE_LABEL[prof] || prof)}</span>`);
        parts.push(`<span class="pill ${esc(run.status)}">${esc(STATUS_MAP[run.status] || run.status)}</span>`);
      }
      if (state.overview && state.overview.estimatedTodayUSD != null) {
        parts.push(`<span class="cost-pill" title="基于公开模型单价估算，非厂商官方账单">今日 ${fmtUSD(state.overview.estimatedTodayUSD)} (est)</span>`);
      }
      pillsEl.innerHTML = parts.join('');
    }
    const stepCount = (run && Array.isArray(run.steps)) ? run.steps.length : 0;
    const memberCount = (state.overview?.agents || []).filter(a => agentTier(a) !== 'uninstalled').length;
    document.getElementById('tab-count-board').textContent = stepCount ? String(stepCount) : '';
    document.getElementById('tab-count-members').textContent = memberCount ? String(memberCount) : '';
  }

  function renderWatchdogSection(state) {
    const wd = state.watchdog;
    if (!wd) return '';
    const cfg = wd.config || {};
    const sum = wd.summary || {};
    const allSessions = Array.isArray(wd.sessions) ? wd.sessions : [];
    const projects = Array.isArray(wd.projects) ? wd.projects : [];
    const projFilter = state.watchdogProjectFilter || 'all';
    const showIdle = Boolean(state.watchdogShowIdle);

    const compLabel = cfg.compressor_agent === 'auto'
      ? 'auto（优先 ZCode）'
      : `${cfg.compressor_agent || 'zcode'}${cfg.compressor_model ? ' · ' + cfg.compressor_model : ''}`;

    const filterPills = [
      `<button class="wd-chip ${projFilter === 'all' ? 'active' : ''}" onclick="window.AgentHubApp.setWatchdogProjectFilter('all')">全部 (${allSessions.length})</button>`
    ].concat(projects.map(p => {
      const alertMark = p.red > 0 ? ` 🔴${p.red}` : (p.yellow > 0 ? ` 🟡${p.yellow}` : '');
      return `<button class="wd-chip ${projFilter === p.slug ? 'active' : ''}" onclick="window.AgentHubApp.setWatchdogProjectFilter('${esc(p.slug)}')">${esc(p.project_name)} (${p.total})${alertMark}</button>`;
    })).join('');

    const filtered = projFilter === 'all'
      ? allSessions
      : allSessions.filter(s => s.project_slug === projFilter);

    const important = filtered.filter(s => s.alert_level !== 'green' || s.is_busy || s.handoff_ready);
    const idleGreen = filtered.filter(s => s.alert_level === 'green' && !s.is_busy && !s.handoff_ready);
    const visible = showIdle ? important.concat(idleGreen) : important;

    const redTok = Number(cfg.red_tokens || 350000);
    const yellowTok = Number(cfg.yellow_tokens || 220000);

    function renderSessionCard(s) {
      const cid = s.conversation_id;
      const lvl = s.alert_level || 'green';
      const tok = Number(s.context_tokens || 0);
      const pct = Math.min(100, Math.round((tok / Math.max(1, redTok)) * 100));
      const barCol = lvl === 'red' ? 'var(--err)' : (lvl === 'yellow' ? 'var(--warn)' : 'var(--ok)');
      const tokStr = tok >= 1000 ? `${Math.round(tok / 1000)}K` : String(tok);
      const targetStr = `${Math.round(redTok / 1000)}K`;
      const latTxt = s.inflight_sec > 0
        ? `在途 ${Math.round(s.inflight_sec)}s`
        : (s.avg_latency_sec > 0 ? `均耗 ${s.avg_latency_sec}s · 峰 ${s.max_latency_sec}s` : '耗时正常');

      let hoTxt = '';
      let hoCls = 'idle';
      const stepLbl = (s.last_compressed_step !== undefined && s.last_compressed_step !== null && s.last_compressed_step >= 0) ? s.last_compressed_step : '—';
      if (s.compress_status === 'running') { hoTxt = '压缩中…'; hoCls = 'running'; }
      else if (s.handoff_ready && s.compress_status === 'fallback') { hoTxt = `本地降级 · Step ${stepLbl}`; hoCls = 'warn'; }
      else if (s.handoff_ready) { hoTxt = `交接就绪 · Step ${stepLbl} · ${s.compressor_used || 'local'}`; hoCls = 'ready'; }
      else if (s.skip_auto_compress) { hoTxt = '短会话免压'; hoCls = 'idle'; }
      else if (s.compress_status === 'error') { hoTxt = '压缩异常'; hoCls = 'err'; }
      else { hoTxt = '待触发'; hoCls = 'idle'; }

      const chainTxt = s.parent_conv_id
        ? `<span class="wd-chain-tag" title="接力根会话 ${esc(s.chain_root_id)}">接力 #${s.chain_depth} · 续自 ${esc(s.parent_conv_id.slice(0, 8))}</span>`
        : '';

      const sameProjOptions = allSessions
        .filter(o => o.conversation_id !== cid && o.project_slug === s.project_slug)
        .map(o => `<option value="${esc(o.conversation_id)}" ${o.conversation_id === s.parent_conv_id ? 'selected' : ''}>${esc((o.title || o.conversation_id.slice(0, 8)).slice(0, 22))}${o.handoff_ready ? ' ✓' : ''}</option>`)
        .join('');

      const linkSelect = sameProjOptions
        ? `<select class="wd-link-sel" title="关联同项目上游窗口（形成接力链）" onchange="window.AgentHubApp.linkWatchdogParent('${esc(cid)}', this.value)">
            <option value="">独立任务</option>${sameProjOptions}
          </select>`
        : '';

      const reasonLine = (s.alert_reasons && s.alert_reasons.length)
        ? `<div class="wd-reason ${lvl}">${esc(s.alert_reasons[0])}</div>`
        : '';

      const muteBtn = s.muted_active
        ? `<button class="btn btn-xs" onclick="window.AgentHubApp.muteWatchdogSession('${esc(cid)}', true)">取消静音</button>`
        : `<button class="btn btn-xs" onclick="window.AgentHubApp.muteWatchdogSession('${esc(cid)}', false)">静音2h</button>`;

      return `<div class="wd-card ${esc(lvl)}">
        <div class="wd-card-top">
          <div class="wd-card-title-wrap">
            <span class="wd-light ${esc(lvl)}"></span>
            <span class="wd-title" title="${esc(s.title)}">${esc(s.title || cid.slice(0, 8))}</span>
            <span class="wd-proj-tag">${esc(s.project_name || '未归类')}</span>
            ${chainTxt}
            ${s.is_busy ? '<span class="wd-busy-tag">活跃中</span>' : ''}
            ${s.muted_active ? '<span class="wd-muted-tag">已静音</span>' : ''}
          </div>
          <span class="wd-ho-badge ${hoCls}">${esc(hoTxt)}</span>
        </div>
        <div class="wd-meter-row">
          <div class="wd-meter-bg"><div class="wd-meter-fg" style="width:${pct}%;background:${barCol}"></div></div>
          <span class="wd-meter-txt">${esc(tokStr)} / ${esc(targetStr)} tok · ${esc(latTxt)}</span>
        </div>
        ${reasonLine}
        <div class="wd-card-actions">
          <div class="wd-link-wrap">${linkSelect}</div>
          <div class="wd-btn-group">
            ${muteBtn}
            <button class="btn btn-xs" onclick="window.AgentHubApp.triggerWatchdogCompress('${esc(cid)}')">${s.handoff_ready ? '更新压缩' : '立即压缩'}</button>
            <button class="btn btn-xs" onclick="window.AgentHubApp.openHandoffModal('${esc(cid)}')">预览</button>
            <button class="btn btn-accent btn-xs" onclick="window.AgentHubApp.launchHandoff('${esc(cid)}')">一键交接</button>
          </div>
        </div>
      </div>`;
    }

    const cardsHtml = visible.length
      ? visible.map(renderSessionCard).join('')
      : `<div class="wd-empty">${filtered.length ? '当前筛选下没有预警或活跃窗口' : '暂未检测到 72h 内的 Antigravity 顶层会话'}</div>`;

    const idleToggle = idleGreen.length
      ? `<button class="link-btn" onclick="window.AgentHubApp.toggleWatchdogIdle()">${showIdle ? '收起绿灯空闲窗口' : `展开 ${idleGreen.length} 个绿灯空闲窗口`}</button>`
      : '';

    const statusBadge = sum.redCount > 0
      ? `<span class="pill cooldown">红灯 ${sum.redCount}</span>`
      : (sum.yellowCount > 0 ? `<span class="pill budget_warn">黄灯 ${sum.yellowCount}</span>` : `<span class="pill ready">水位健康</span>`);

    return `<section class="wd-section">
      <div class="wd-head">
        <div class="wd-head-left">
          <span class="card-kicker" style="margin:0">CONTEXT SIDECAR</span>
          <span class="wd-head-title">Antigravity 上下文看门狗</span>
          ${statusBadge}
          <span class="lane-tag" title="可在设置中切换任意已安装 CLI 与模型">压缩引擎: ${esc(compLabel)}</span>
        </div>
        <div class="wd-head-right">
          <button class="btn btn-xs" onclick="window.AgentHubApp.scanWatchdogNow()">立即扫描</button>
          <button class="btn btn-xs" onclick="window.AgentHubApp.openWatchdogConfig()">⚙ 设置</button>
        </div>
      </div>
      <div class="wd-tip">💡 傻瓜续接：打开同项目新窗口后直接输入 <code>/handoff</code> 或「接着上次做」即可零复制续接；在旧窗口说「帮我交接开新窗」可自动建窗。</div>
      <div class="wd-filters">${filterPills}</div>
      <div class="wd-list">${cardsHtml}</div>
      ${idleToggle ? `<div class="wd-foot">${idleToggle}<span class="muted" style="font-size:11px">阈值：黄灯 ≥${Math.round(yellowTok / 1000)}K · 红灯 ≥${Math.round(redTok / 1000)}K</span></div>` : ''}
    </section>`;
  }

  function renderOverviewTab(state) {
    const container = document.getElementById('tab-overview');
    if (!container) return;
    const run = state.currentRun;
    const agents = state.overview?.agents || [];
    const watchdogHtml = renderWatchdogSection(state);

    if (!run) {
      container.innerHTML = `
        <div class="tab-panel">
          ${watchdogHtml}
          <div class="goal-card">
            <div class="card-kicker">GOAL</div>
            <div class="goal-title">准备就绪，随时派发单任务或长程 Loop</div>
            <div class="goal-sub">点击右上角「+ 新建任务 (⌘K)」或左侧栏任意 Agent 的 ⚡ 图标，即可指定单个 Agent 跑数小时长任务或持续循环任务。</div>
            <div style="margin-top:8px">
              <button class="btn btn-accent" onclick="window.AgentHubApp.openLauncher('', 'long')">+ 启动长任务</button>
              <button class="btn" onclick="window.AgentHubApp.openLauncher('', 'loop')">+ 启动持续循环 (Loop)</button>
            </div>
          </div>
          <div class="section-head"><span>团队</span></div>
          <div class="team-grid">${renderTeamCardsHtml(agents, {})}</div>
        </div>
      `;
      return;
    }

    const steps = Array.isArray(run.steps) ? run.steps : [];
    const doneCount = steps.filter(s => s.status === 'succeeded').length;
    const totalPlanned = Math.max(steps.length, Number(run.rounds_planned || 1));
    const pct = totalPlanned > 0 ? Math.min(100, Math.round((doneCount / totalPlanned) * 100)) : 0;
    const isRunning = run.status === 'running' || run.status === 'queued';
    const isPaused = run.status === 'paused';
    const isLongOrLoop = run.execution_profile === 'long' || run.execution_profile === 'loop';

    const ctrlBtns = [];
    if (isRunning && isLongOrLoop) {
      ctrlBtns.push(`<button class="btn btn-warn btn-xs" onclick="window.AgentHubApp.pauseRun('${esc(run.id)}')">暂停</button>`);
    }
    if (isPaused) {
      ctrlBtns.push(`<button class="btn btn-ok btn-xs" onclick="window.AgentHubApp.resumeRun('${esc(run.id)}')">恢复继续</button>`);
    }
    if (isRunning || isPaused) {
      ctrlBtns.push(`<button class="btn btn-danger btn-xs" onclick="window.AgentHubApp.cancelActiveRun()">终止</button>`);
    }
    ctrlBtns.push(`<button class="btn btn-xs" onclick="window.AgentHubApp.switchTab('board')">进入消息板</button>`);

    const pauseBanner = run.pause_reason
      ? `<div class="pause-banner">${esc(run.pause_reason)}</div>`
      : '';

    const threadsHtml = steps.length
      ? steps.map(s => {
          const a = getAgent(state, s.agent_id);
          const dotCls = (s.status === 'running' || s.status === 'queued') ? 'working' : (s.status === 'succeeded' ? 'ready' : (s.status === 'failed' ? 'cooldown' : 'dormant'));
          const sub = s.output_text ? oneLine(s.output_text, 92) : (s.error_text ? oneLine(s.error_text, 92) : '等待输出…');
          const dur = s.duration_ms ? ` · ${fmtDuration(s.duration_ms)}` : '';
          return `<div class="thread-card" onclick="window.AgentHubApp.jumpToStep('${esc(s.id)}')">
            <div class="thread-top">
              <div class="thread-left">
                <span class="state-dot ${dotCls}"></span>
                <span class="thread-title">${esc(s.round_label || `Round ${s.round_num}`)} — ${esc(a?.name || s.agent_id)}</span>
              </div>
              <span class="thread-status">${esc(STATUS_MAP[s.status] || s.status)}${esc(dur)}</span>
            </div>
            <div class="thread-desc">${esc(sub)}</div>
          </div>`;
        }).join('')
      : '<div class="empty">任务正在初始化，等待首个步骤启动…</div>';

    const latestByAgent = {};
    steps.forEach(s => { latestByAgent[s.agent_id] = s; });

    container.innerHTML = `
      <div class="tab-panel">
        ${watchdogHtml}
        <div class="goal-card">
          <div class="goal-top">
            <div style="min-width:0;flex:1">
              <div class="card-kicker">GOAL · ${esc(run.kind)}/${esc(run.mode)} · ${esc(PROFILE_LABEL[run.execution_profile || 'standard'])}</div>
              <div class="goal-title">${esc(run.title || run.id)}</div>
            </div>
            <div class="goal-controls">${ctrlBtns.join('')}</div>
          </div>
          <div class="goal-sub">${esc(run.prompt || '')}</div>
          ${pauseBanner}
        </div>

        <div class="progress-banner">
          <div class="progress-top">
            <div class="progress-label">
              <span class="progress-icon ${isRunning ? 'run' : (isPaused ? 'pause' : 'done')}">
                ${isRunning ? '<span class="spinner"></span>' : (isPaused ? '⏸' : '✓')}
              </span>
              <span>${doneCount} / ${totalPlanned} 项步骤已完成${isLongOrLoop && run.execution_profile === 'loop' ? `（Loop 第 ${Math.max(1, steps.length)} / ${totalPlanned} 轮）` : ''}</span>
            </div>
            <span class="muted" style="font-size:12px;font-variant-numeric:tabular-nums">${pct}%</span>
          </div>
          <div class="prog-track"><div class="prog-fill" style="width:${pct}%"></div></div>
        </div>

        <div class="section-head"><span>Threads</span><span class="muted" style="font-size:12px;font-weight:500">${steps.length} 条记录</span></div>
        <div class="threads-list">${threadsHtml}</div>

        <div class="section-head"><span>团队</span></div>
        <div class="team-grid">${renderTeamCardsHtml(agents.filter(a => agentTier(a) !== 'uninstalled'), latestByAgent)}</div>
      </div>
    `;
  }

  function renderTeamCardsHtml(agents, latestByAgent) {
    return agents.map(a => {
      const lastStep = latestByAgent[a.id];
      const sub = lastStep
        ? (lastStep.output_text ? oneLine(lastStep.output_text, 44) : (STATUS_MAP[lastStep.status] || lastStep.status))
        : (a.budget?.role_hint || a.models?.currentModel || '待命');
      return `<div class="team-card" onclick="window.AgentHubApp.inspectFromTopology('${esc(a.id)}')">
        ${renderAgentIcon(a.id, 38)}
        <div class="team-info">
          <div class="team-name">${esc(a.name)}<span class="state-dot ${agentDotClass(a)}"></span></div>
          <div class="team-sub">${esc(sub)}</div>
        </div>
      </div>`;
    }).join('');
  }

  function renderBoardTab(state) {
    const run = state.currentRun;
    const box = document.getElementById('board-inner');
    const fInput = document.getElementById('followup-input');
    const fBtn = document.getElementById('btn-followup');
    if (!box) return;

    if (!run) {
      fInput.disabled = true; fBtn.disabled = true;
      box.innerHTML = '<div class="empty">暂无消息 — 点击右上角「+ 新建任务」启动多 Agent 协作或长任务。</div>';
      return;
    }

    const isLoopLive = run.execution_profile === 'loop' && (run.status === 'running' || run.status === 'queued' || run.status === 'paused');
    fInput.disabled = false;
    fBtn.disabled = false;
    fInput.placeholder = isLoopLive
      ? '输入中途纠偏/补充指令，将在下一轮 Loop 自动注入…'
      : '针对当前任务继续追问或修正方向（SSE 实时刷新不会清空输入）…';
    fBtn.textContent = isLoopLive ? '注入纠偏' : '追问';

    const wts = Array.isArray(run.worktrees) ? run.worktrees : [];
    const wtByAgent = {};
    wts.forEach(w => { wtByAgent[w.agent_id] = w; });

    const sig = JSON.stringify([
      run.id, run.status, run.synthesis_text, run.pause_reason,
      (run.steering_queue || []).length,
      wts.map(w => [w.id, w.status, w.diff_stat?.length || 0]),
      (run.steps || []).map(s => [s.id, s.status, s.output_text?.length || 0, s.duration_ms || 0, s.error_text || '', state.expandedSteps.has(String(s.id)), state.rawSteps.has(String(s.id))])
    ]);
    if (sig === state.lastLaneSig) return;
    state.lastLaneSig = sig;

    let html = '';
    if (run.steering_queue && run.steering_queue.length) {
      html += `<div class="pause-banner">已排队 ${run.steering_queue.length} 条中途纠偏指令，将在下一轮启动时自动注入。</div>`;
    }
    if (run.synthesis_text) {
      html += `<div class="synth-box">
        <div class="card-kicker" style="color:var(--indigo)">综合结论</div>
        ${MD.render(run.synthesis_text)}
      </div>`;
    }

    let curRound = null;
    for (const s of (run.steps || [])) {
      if (s.round_num !== curRound) {
        curRound = s.round_num;
        html += `<div class="round-lbl">${esc(s.round_label || `Round ${curRound}`)}</div>`;
      }
      const sid = String(s.id);
      const expanded = state.expandedSteps.has(sid);
      const isRaw = state.rawSteps.has(sid);
      const agent = getAgent(state, s.agent_id);
      const isStepRun = s.status === 'running' || s.status === 'queued';
      if (isStepRun && !state.stepStartedAt[sid]) {
        state.stepStartedAt[sid] = s.started_at ? Date.parse(s.started_at) : Date.now();
      }
      const durMs = s.duration_ms || (isStepRun && state.stepStartedAt[sid] ? (Date.now() - state.stepStartedAt[sid]) : 0);
      const text = s.output_text || '';
      const hasLong = text.length > 340 || text.split('\n').length > 7;
      const wt = wtByAgent[s.agent_id];
      const wtHtml = wt ? `<div class="wt-actions">
        <span class="lane-tag">${esc(wt.branch_name)} · ${esc(wt.status)}</span>
        <button class="btn btn-xs" onclick="window.AgentHubApp.openWorktreeDiff('${esc(wt.id)}')">查看 Diff</button>
        ${wt.status === 'active' ? `<button class="btn btn-ok btn-xs" onclick="window.AgentHubApp.mergeWorktree('${esc(wt.id)}', 'merge')">合并</button>
        <button class="btn btn-xs" onclick="window.AgentHubApp.mergeWorktree('${esc(wt.id)}', 'squash')">Squash</button>
        <button class="btn btn-danger btn-xs" onclick="window.AgentHubApp.discardWorktree('${esc(wt.id)}')">丢弃</button>` : ''}
      </div>` : '<span></span>';

      const bodyHtml = text
        ? (isRaw
            ? `<div class="lane-raw" data-snippet-step="${esc(sid)}">${esc(text)}</div>`
            : `<div class="lane-body ${expanded || !hasLong ? '' : 'collapsed'}" data-snippet-step="${esc(sid)}">${MD.render(text)}</div>`)
        : (isStepRun ? `<div class="lane-raw" data-snippet-step="${esc(sid)}" style="color:var(--dim)">等待流式输出…</div>` : '');

      html += `<div class="lane ${esc(s.status)}" id="board-step-${esc(sid)}" data-step-id="${esc(sid)}">
        <div class="lane-head">
          <div class="lane-agent">
            <span class="state-dot ${isStepRun ? 'working' : (s.status === 'succeeded' ? 'ready' : (s.status === 'failed' ? 'cooldown' : 'dormant'))}"></span>
            ${renderAgentIcon(s.agent_id, 24)}
            <span>${esc(agent?.name || s.agent_id)}</span>
            ${s.role_label ? `<span class="lane-tag">${esc(s.role_label)}</span>` : ''}
            ${s.model ? `<span class="lane-tag">${esc(s.model)}</span>` : ''}
          </div>
          <div class="lane-right">
            <span class="lane-timer" data-timer-step="${esc(sid)}" data-running="${isStepRun ? '1' : '0'}">${durMs ? fmtDuration(durMs) : '-'}</span>
            <span class="pill ${esc(s.status)}">${esc(STATUS_MAP[s.status] || s.status)}</span>
          </div>
        </div>
        ${bodyHtml}
        ${s.diff_summary ? `<div class="lane-diff">${esc(s.diff_summary)}</div>` : ''}
        ${s.error_text ? `<div class="lane-err">${esc(s.error_text)}</div>` : ''}
        <div class="lane-foot">
          ${wtHtml}
          <div style="display:flex;gap:10px">
            ${text ? `<button class="link-btn" onclick="window.AgentHubApp.toggleStepRaw('${esc(sid)}')">${isRaw ? '渲染 Markdown' : '查看源码'}</button>` : ''}
            ${hasLong && !isRaw ? `<button class="link-btn" onclick="window.AgentHubApp.toggleStepExpand('${esc(sid)}')">${expanded ? '收起' : '展开全文'}</button>` : ''}
          </div>
        </div>
      </div>`;
    }

    box.innerHTML = html || '<div class="empty">暂无步骤输出</div>';
  }

  function buildEffortOptions(agent, modelId, currentEffort) {
    const opts = (agent.models?.options || []).find(o => o.id === modelId)?.efforts || [];
    if (!opts.length) return '<option value="">默认</option>';
    return opts.map(e => `<option value="${esc(e)}" ${e === currentEffort ? 'selected' : ''}>${esc(e)}</option>`).join('');
  }

  function renderMembersTab(state) {
    const focused = document.activeElement;
    if (focused && focused.closest('#tab-members') && focused.tagName === 'SELECT') return;
    const container = document.getElementById('tab-members');
    if (!container) return;

    const a = getAgent(state, state.selectedAgentId);
    if (!a) {
      container.innerHTML = '<div class="tab-panel"><div class="skeleton" style="height:220px"></div></div>';
      return;
    }

    const tier = agentTier(a);
    const b = a.budget || {}, m = a.models || {}, cli = a.cli || {}, q = a.quota || {};
    const cost = a.costEstimate || {}, pace = a.pace || {};
    const isCore = a.id === 'antigravity';
    const status = a.activeRunCount > 0 ? 'running' : (b.cooldown_active ? 'cooldown' : (tier === 'uninstalled' ? 'uninstalled' : (tier === 'dormant' ? 'dormant' : (a.health?.status || 'ready'))));
    const pillTxt = a.activeRunCount > 0 ? `Working · ${a.activeRunCount}` : (STATUS_MAP[status] || status);
    const cliText = cli.available ? `CLI ${esc(cli.version || 'ok')}` : (cli.needsSetup ? 'CLI 待配置' : 'CLI 未安装');
    const adapterTag = a.adapter === 'declarative' ? '<span class="lane-tag">声明式插件</span>' : '';

    const btns = [];
    if (!isCore && tier !== 'uninstalled') {
      btns.push(`<button class="btn btn-accent btn-xs" onclick="window.AgentHubApp.openLauncher('${esc(a.id)}', 'long')">向它派发长任务</button>`);
      btns.push(`<button class="btn btn-xs" id="btn-ping-${esc(a.id)}" onclick="window.AgentHubApp.pingAgent('${esc(a.id)}')">连通测试</button>`);
      btns.push(`<button class="btn btn-xs" onclick="window.AgentHubApp.toggleDormant('${esc(a.id)}', ${b.dormant ? 'false' : 'true'})">${b.dormant ? '唤醒至主力' : '移至休眠'}</button>`);
    }
    if (!isCore) btns.push(`<button class="btn btn-xs" onclick="window.AgentHubApp.openBudgetModal('${esc(a.id)}')">预算/角色</button>`);

    const cdHtml = b.cooldown_active ? `<div class="cd-banner"><span>冷却中 · 剩余 ${esc(fmtCountdown(b.cooldown_until))}${b.cooldown_reason ? ' · ' + esc(b.cooldown_reason) : ''}</span><button class="btn btn-xs btn-danger" onclick="window.AgentHubApp.clearCooldown('${esc(a.id)}')">解除冷却</button></div>` : '';
    const installHtml = (tier === 'uninstalled' && a.installHint) ? `<div class="install-box">
      <div style="min-width:0;display:flex;flex-direction:column;gap:5px">
        <span style="font-size:12px;font-weight:600;color:var(--cyan)">检测到本机尚未安装 ${esc(a.name)}</span>
        <code class="install-cmd">${esc(a.installHint)}</code>
      </div>
      <button class="btn btn-primary btn-xs" data-copy="${esc(a.installHint)}" onclick="window.AgentHubApp.copyText(this.dataset.copy, '安装命令')">复制</button>
    </div>` : '';

    const curModel = m.currentModel || '', curEffort = m.currentEffort || '', opts = m.options || [];
    const modelOptsHtml = `<option value="">默认</option>`
      + opts.map(o => `<option value="${esc(o.id)}" ${o.id === curModel ? 'selected' : ''}>${esc(o.label || o.id)}</option>`).join('')
      + (curModel && !opts.some(o => o.id === curModel) ? `<option value="${esc(curModel)}" selected>${esc(curModel)}</option>` : '');
    const presets = Array.isArray(q.presets) ? q.presets : [];
    const curPreset = q.presetId || b.quota_preset || '';
    const presetOptsHtml = presets.length
      ? presets.map(p => `<option value="${esc(p.id)}" ${p.id === curPreset ? 'selected' : ''}>${esc(p.label)}</option>`).join('')
      : `<option value="">${q.source === 'official' ? '官方实时窗口' : '无预设'}</option>`;

    const controlsHtml = (!isCore && tier !== 'uninstalled') ? `<div class="insp-controls">
      <div><span class="field-lbl">模型 (Model)</span><select class="ctl" id="insp-model" onchange="window.AgentHubApp.onModelChange('${esc(a.id)}')">${modelOptsHtml}</select></div>
      <div><span class="field-lbl">思考强度 (Effort)</span><select class="ctl" id="insp-effort" onchange="window.AgentHubApp.saveModel('${esc(a.id)}')">${buildEffortOptions(a, curModel, curEffort)}</select></div>
      <div><span class="field-lbl">套餐额度预设</span><select class="ctl" id="insp-preset" ${presets.length ? '' : 'disabled'} onchange="window.AgentHubApp.saveQuotaPreset('${esc(a.id)}', this.value)">${presetOptsHtml}</select></div>
    </div>` : (isCore ? `<div class="muted" style="font-size:12.5px">主控核心窗口，负责规划、审阅与调度活跃舰队（不参与外部 CLI 自动派单）。</div>` : '');

    const qSrc = q.source || ((a.usage?.windows || []).length ? 'official' : 'none');
    const qSrcLabel = q.sourceLabel || (qSrc === 'official' ? '官方实时' : '套餐估算');
    const rem = agentQuotaPct(a);
    const qSummary = q.summary || (rem != null ? `剩余 ${Math.round(rem)}%` : '暂无额度数据');
    const winItems = (a.usage?.windows || []).map(w => {
      const wRem = Number(w.remainingPercent ?? (100 - (w.usedPercent ?? 0)));
      return `<div class="win-item"><div class="win-head"><span>${esc(w.label)}</span><strong style="color:var(--text)">剩 ${Math.round(wRem)}%</strong></div><div class="mini-bar-bg"><div class="mini-bar-fg" style="width:${Math.max(0, Math.min(100, wRem))}%;background:${remBarColor(wRem)}"></div></div></div>`;
    }).join('');
    const paceHtml = pace.etaText ? `<span class="pace-badge ${esc(pace.status || 'calm')}">${esc(pace.etaText)}</span>` : '';
    const todayTok = a.usage?.today?.total || 0, weekTok = a.usage?.week?.total || 0, monthCredits = a.usage?.month?.credits;

    container.innerHTML = `<div class="tab-panel">
      <div class="member-detail-card">
        <div class="insp-head">
          <div class="insp-id">
            ${renderAgentIcon(a.id, 44)}
            <div>
              <div class="insp-name">${esc(a.name)} <span class="pill ${esc(status)}">${esc(pillTxt)}</span> <span class="pill dormant">${esc(TIER_LABEL[tier] || tier)}</span> ${adapterTag}</div>
              <div class="insp-sub">${cliText}${a.running ? ' · <span class="gui-dot"></span> 桌面端运行中' : ''}${b.role_hint ? ` · ${esc(b.role_hint)}` : ''}</div>
            </div>
          </div>
          <div class="goal-controls">${btns.join('')}</div>
        </div>
        ${cdHtml}
        ${installHtml}
        ${controlsHtml}
        <div class="quota-card">
          <div class="quota-top">
            <div class="quota-title"><span>统一额度视图</span><span class="src-badge ${esc(qSrc)}">${esc(qSrcLabel)}</span>${paceHtml}</div>
            <span style="font-size:12px;font-weight:650;color:${rem != null ? remBarColor(rem) : 'var(--muted)'};font-variant-numeric:tabular-nums">
              ${rem != null ? `剩 ${rem.toFixed(rem % 1 === 0 ? 0 : 1)}%` : '未计算'}
              <span class="muted" style="font-weight:400;margin-left:6px">${esc(qSummary)}</span>
            </span>
          </div>
          <div class="bar-bg"><div class="bar-fg" style="width:${rem != null ? Math.max(0, Math.min(100, rem)) : 0}%;background:${remBarColor(rem)}"></div></div>
          ${winItems ? `<div class="win-grid">${winItems}</div>` : ''}
          <div class="stats-line">
            <span>今日 ${fmtTok(todayTok)} tok · 7天 ${fmtTok(weekTok)} tok${monthCredits > 0 ? ` · 本月 ${Number(monthCredits).toLocaleString()} 积分` : ''}</span>
            <span title="${esc(cost.disclaimer || '基于公开模型单价估算，非厂商官方账单')}">估算成本：今日 ${fmtUSD(cost.todayUSD)} · 7天 ${fmtUSD(cost.weekUSD)} (est)</span>
          </div>
        </div>
      </div>
    </div>`;
  }

  function populateLauncherAgents(state, preselectAgent) {
    const sel = document.getElementById('lc-agent');
    if (!sel) return;
    const agents = (state.overview?.agents || []).filter(a => agentTier(a) !== 'core');
    sel.innerHTML = `<option value="">自动路由 (Auto)</option>` + agents.map(a => {
      const t = agentTier(a);
      const tag = t === 'uninstalled' ? ' (未安装)' : (t === 'dormant' ? ' (休眠)' : (a.budget?.cooldown_active ? ' (冷却)' : ''));
      return `<option value="${esc(a.id)}" ${a.id === preselectAgent ? 'selected' : ''}>${esc(a.name)}${tag}</option>`;
    }).join('');
  }

  return {
    esc,
    fmtDuration,
    getAgent,
    buildEffortOptions,
    renderRunSwitcher,
    renderSidebar,
    renderHeaderMeta,
    renderOverviewTab,
    renderBoardTab,
    renderMembersTab,
    populateLauncherAgents
  };
})();
