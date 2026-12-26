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
    partial: '部分结果',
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

  const ROLE_PRESETS = [
    {
      label: '架构设计',
      template: '## 角色：首席架构师\n- 先梳理模块边界、数据流与核心不变量，再给出最小可行改动方案。\n- 优先评估向后兼容性、扩展性与故障隔离，不轻易引入新依赖。\n- 结论使用「核心方案 / 权衡取舍 / 实施步骤」三段结构。'
    },
    {
      label: '代码实现',
      template: '## 角色：高级研发工程师\n- 严格遵循现有仓库代码风格与最小改动原则，不顺手重构无关代码。\n- 处理好边界条件、异常路径与资源回收，避免静默吞错。\n- 完成后给出改动文件清单、关键逻辑说明与验证命令。'
    },
    {
      label: '独立复核 / Red Team',
      template: '## 角色：独立红队复核官\n- 以挑刺与证伪视角审查方案或 Diff，不盲目赞同前置结论。\n- 按 **P0 阻塞 / P1 重要 / P2 建议** 分级输出，每条必须附精确位置与触发条件。\n- 没有发现问题的部分直接写「已核验无异常」，禁止空话凑字数。'
    },
    {
      label: '安全审计',
      template: '## 角色：应用安全审计师\n- 重点排查鉴权绕过、CSRF/Origin、路径穿越、命令注入、敏感文件与密钥泄露。\n- 给出可复现的攻击向量、影响范围以及最小修复补丁建议。\n- 严禁读取或回显任何真实密钥/凭据内容。'
    },
    {
      label: '前端 UI / 交互',
      template: '## 角色：前端体验工程师\n- 兼顾信息层级、亮/暗双主题对比度、防遮挡裁切与键盘可访问性。\n- 重点关注状态管理、加载骨架、错误兜底与异步刷新不丢失用户输入。\n- 避免无意义的视觉噪音，优先保持桌面工作台克制、清晰、高效率。'
    },
    {
      label: '深度研究 / 检索',
      template: '## 角色：深度研究员\n- 所有关键事实与数据必须标注来源与时间基准，明确区分「已证实事实」与「推断判断」。\n- 对比方案时使用结构化表格，突出核心差异、适用场景与潜在风险。\n- 遇到信息缺失或冲突时显式说明，禁止编造引用或指标。'
    },
    {
      label: '测试与排错',
      template: '## 角色：质量与排错专家\n- 先复现并定位根因，再提出修复方案，拒绝治标不治本的补丁。\n- 为每个修复补充最小回归测试用例，排查竞态、超时与环境隔离隐患。\n- 汇报时清晰区分「已实测通过」与「仍需人工验证」的部分。'
    },
    {
      label: '文档与总结',
      template: '## 角色：技术文档工程师\n- 用直白简洁的语言表达复杂流程，优先用列表、表格和可执行命令示例。\n- 文档口径必须与当前代码和真实版本号一致，清理过期描述。\n- 结尾附清晰的「下一步行动」或「注意事项」。'
    }
  ];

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
    const isRich = tier === 'active';
    const hasCustomPrompt = Boolean((a.budget?.system_prompt || '').trim());

    let roleTxt = '';
    if (a.activeRunCount > 0) roleTxt = `执行中 · ${a.activeRunCount} 任务`;
    else if (tier === 'uninstalled') roleTxt = '未安装';
    else if (tier === 'dormant') roleTxt = '按需休眠';
    else if (a.budget?.cooldown_active) roleTxt = `冷却 · ${fmtCountdown(a.budget.cooldown_until)}`;
    else roleTxt = a.budget?.role_hint || a.models?.currentModel || '就绪';

    const barWidth = rem != null ? Math.max(0, Math.min(100, rem)) : 0;
    const pctTxt = rem != null ? `${Math.round(rem)}%` : '-';
    const quickBtn = (tier === 'active' || tier === 'dormant')
      ? `<button class="quick-long-btn" title="向它派发长任务" onclick="event.stopPropagation();window.AgentHubApp.openLauncher('${esc(a.id)}', 'long')">⚡</button>`
      : '';
    const isPrio = Boolean(a.priorityDispatch || a.budget?.priority_dispatch);
    const prioOrd = Number(a.priorityOrder || a.budget?.priority_order || 0);
    const prioBypass = String(a.priorityBypassReason || '');
    const activePrioCount = (state.overview?.agents || []).filter(x => x.priorityDispatch || x.budget?.priority_dispatch).length;
    const prioLabel = isPrio
      ? (prioBypass ? '★ 暂避' : (activePrioCount > 1 && prioOrd ? `★ #${prioOrd}` : '★ 优先'))
      : '☆';
    const prioTitle = isPrio
      ? (prioBypass ? `强制优先（${prioBypass}，已自动跳过）· 点击取消` : '已开启强制优先派发 · 点击取消')
      : '点击设为强制优先派发（每一轮调度优先派给它）';
    const prioBtn = isRich
      ? `<button class="priority-btn ${isPrio ? 'active' : ''} ${prioBypass ? 'bypassed' : ''}" title="${esc(prioTitle)}" onclick="event.stopPropagation();window.AgentHubApp.togglePriority('${esc(a.id)}', ${isPrio ? 'false' : 'true'})">${esc(prioLabel)}</button>`
      : '';
    let wdBadge = '';
    if (tier === 'core' && state.watchdog?.summary) {
      const ws = state.watchdog.summary;
      if (ws.redCount > 0) wdBadge = `<span class="wd-mini-badge red" title="Antigravity 红灯窗口数">红 ${ws.redCount}</span>`;
      else if (ws.notifyYellow && ws.yellowCount > 0) wdBadge = `<span class="wd-mini-badge yellow" title="Antigravity 黄灯窗口数">黄 ${ws.yellowCount}</span>`;
    }

    if (isRich) {
    const fullModelSpec = a.models?.currentSpec || a.models?.currentModel || '默认模型';
    const modelSpec = formatModelDisplay(a.models) || fullModelSpec;
      const roleChip = a.budget?.role_hint || '通用协作者';
      const rawSrc = a.quota?.source || 'estimated';
      const qSrc = rawSrc === 'official' ? 'official' : (rawSrc === 'calibrated' ? 'calibrated' : (rawSrc === 'observed_limit' ? 'observed_limit' : 'plan'));
      const srcTag = qSrc === 'official' ? '官' : (qSrc === 'calibrated' ? '校' : (qSrc === 'observed_limit' ? '限' : '估'));
      const srcTitle = qSrc === 'official' ? '官方实时窗口' : (qSrc === 'calibrated' ? '已校准锚点追踪' : (qSrc === 'observed_limit' ? '实测触发 429 限流' : '套餐估算'));
      const todayTok = a.usage?.today?.total || 0;
      const weekTok = a.usage?.week?.total || 0;
      const todayCr = Number(a.usage?.today?.credits || 0);
      const monthCr = Number((a.usage?.calendarMonth || a.usage?.month || {}).credits || 0);
      const isCreditAgent = a.id === 'workbuddy' || a.id === 'qoder';
      const todayUSD = a.costEstimate?.todayUSD || 0;
      let leftTel = isCreditAgent && (todayCr > 0 || monthCr > 0)
        ? `<span>${todayCr > 0 ? `今日 ${todayCr.toFixed(todayCr >= 100 ? 0 : 1)} 积分` : `本月 ${monthCr.toFixed(monthCr >= 100 ? 0 : 1)} 积分`}</span>`
        : `<span>今日 ${fmtTok(todayTok)} · ${fmtUSD(todayUSD)}</span>`;
      if (a.activeRunCount > 0) {
        leftTel = `<span class="live-txt">⚡ 执行中 ${a.activeRunCount} 任务</span>`;
      } else if (a.budget?.cooldown_active) {
        leftTel = `<span class="cd-txt">冷却 · ${esc(fmtCountdown(a.budget.cooldown_until))}</span>`;
      }
      const rightTel = a.pace?.shortLabel
        ? `<span>${esc(a.pace.shortLabel)}</span>`
        : `<span>7天 ${fmtTok(weekTok)}</span>`;

      return `<div class="agent-row active-rich ${selected ? 'selected' : ''} ${isPrio ? 'priority-pinned' : ''} ${prioBypass ? 'priority-bypassed' : ''}" onclick="window.AgentHubApp.selectAgent('${esc(a.id)}')">
        <div class="agent-row-top">
          ${renderAgentIcon(a.id, 26)}
          <div class="agent-row-info">
            <div class="agent-row-name">${esc(a.name)}${a.running ? ' <span class="gui-dot" title="桌面端运行中"></span>' : ''}${hasCustomPrompt ? '<span class="agent-md-badge" title="已配置专属 Markdown 角色指导">MD</span>' : ''}</div>
          </div>
          ${prioBtn}
          ${quickBtn}
          <span class="state-dot ${dotCls}"></span>
        </div>
        <div class="agent-row-meta">
          <span class="agent-model-pill" title="${esc(fullModelSpec)}">${esc(modelSpec)}</span>
          <span class="agent-role-chip" title="${esc(roleChip)}">${esc(roleChip)}</span>
        </div>
        <div class="mini-quota" style="padding-left:34px">
          <div class="mini-bar-bg"><div class="mini-bar-fg" style="width:${barWidth}%;background:${remBarColor(rem)}"></div></div>
          <span class="mini-src-tag ${qSrc}" title="${srcTitle}">${srcTag}</span>
          <span class="mini-pct" style="min-width:30px">${esc(pctTxt)}</span>
        </div>
        <div class="agent-telemetry-row">${leftTel}${rightTel}</div>
      </div>`;
    }

    return `<div class="agent-row ${selected ? 'selected' : ''} ${tier === 'uninstalled' ? 'uninstalled' : ''}" onclick="window.AgentHubApp.selectAgent('${esc(a.id)}')">
      <div class="agent-row-top">
        ${renderAgentIcon(a.id, 25)}
        <div class="agent-row-info">
          <div class="agent-row-name">${esc(a.name)}${a.running ? ' <span class="gui-dot" title="桌面端运行中"></span>' : ''}${hasCustomPrompt ? '<span class="agent-md-badge" title="已配置专属 Markdown 角色指导">MD</span>' : ''}${wdBadge}</div>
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
    const ov = state.overview || {};
    const titleEl = document.getElementById('swarm-title');
    const pillsEl = document.getElementById('swarm-head-pills');
    const parts = [];

    const tr = (k, fb) => (window.AgentHubI18n ? window.AgentHubI18n.t(k, fb) : fb);
    if (state.activeTab === 'overview') {
      if (titleEl) titleEl.textContent = tr('hdr_overview', '舰队总控概览');
      if (ov.readyExternalCount != null) parts.push(`<span class="pill ready">就绪 ${ov.readyExternalCount} 个 CLI</span>`);
      if ((ov.activeRunsCount || 0) > 0) parts.push(`<span class="pill running">执行中 ${ov.activeRunsCount}</span>`);
    } else if (state.activeTab === 'board') {
      if (titleEl) titleEl.textContent = tr('hdr_board', '任务消息板');
      if (run) {
        const prof = run.execution_profile || 'standard';
        if (prof !== 'standard') parts.push(`<span class="pill profile">${esc(PROFILE_LABEL[prof] || prof)}</span>`);
        parts.push(`<span class="pill ${esc(run.status)}">${esc(STATUS_MAP[run.status] || run.status)}</span>`);
      }
    } else if (state.activeTab === 'members') {
      const a = getAgent(state, state.selectedAgentId);
      if (titleEl) titleEl.textContent = a ? `${tr('hdr_member_prefix', '成员配置 · ')}${a.name}` : tr('hdr_members', '舰队成员');
      if (a) {
        const tier = agentTier(a);
        const st = a.activeRunCount > 0 ? 'running' : (a.budget?.cooldown_active ? 'cooldown' : (tier === 'uninstalled' ? 'uninstalled' : (tier === 'dormant' ? 'dormant' : (a.health?.status || 'ready'))));
        parts.push(`<span class="pill ${esc(st)}">${esc(a.activeRunCount > 0 ? `Working · ${a.activeRunCount}` : (STATUS_MAP[st] || st))}</span>`);
        parts.push(`<span class="pill dormant">${esc(TIER_LABEL[tier] || tier)}</span>`);
      }
    } else if (state.activeTab === 'topology') {
      if (titleEl) titleEl.textContent = tr('hdr_topology', '舰队拓扑关系图');
      if (ov.readyExternalCount != null) parts.push(`<span class="pill ready">就绪 ${ov.readyExternalCount}</span>`);
      if ((ov.activeRunsCount || 0) > 0) parts.push(`<span class="pill running">活跃任务 ${ov.activeRunsCount}</span>`);
    }

    if (ov.estimatedTodayUSD != null) {
      parts.push(`<span class="cost-pill" title="基于公开模型单价估算，非厂商官方账单">今日 ${fmtUSD(ov.estimatedTodayUSD)} (est)</span>`);
    }
    if (pillsEl) pillsEl.innerHTML = parts.join('');

    const stepCount = (run && Array.isArray(run.steps)) ? run.steps.length : 0;
    const memberCount = (ov.agents || []).filter(a => agentTier(a) !== 'uninstalled').length;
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

    const sorted = filtered.slice().sort((a, b) => {
      const busyDiff = (b.is_busy ? 1 : 0) - (a.is_busy ? 1 : 0);
      if (busyDiff !== 0) return busyDiff;
      return String(b.last_modified_at || '').localeCompare(String(a.last_modified_at || ''));
    });

    const TOP_N = 3;
    const extraCount = Math.max(0, sorted.length - TOP_N);
    const visible = showIdle ? sorted : sorted.slice(0, TOP_N);

    const redTok = Number(cfg.red_tokens || 400000);
    const yellowTok = Number(cfg.yellow_tokens || 300000);
    const archiveDays = Number(cfg.archive_after_days || 3);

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
      : `<div class="wd-empty">${filtered.length ? '当前筛选下没有活跃窗口' : `暂未检测到近 ${archiveDays} 天内的 Antigravity 顶层会话`}</div>`;

    const foldToggle = extraCount > 0
      ? `<button class="link-btn" onclick="window.AgentHubApp.toggleWatchdogIdle()">${showIdle ? '收起其余窗口（仅看最近 3 个）' : `展开其余 ${extraCount} 个较早窗口`}</button>`
      : '<span></span>';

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
      <div class="wd-foot">${foldToggle}<span class="muted" style="font-size:11px">阈值：黄灯 ≥${Math.round(yellowTok / 1000)}K · 红灯 ≥${Math.round(redTok / 1000)}K · 对话已归档或 ${archiveDays} 天无对话自动归档</span></div>
    </section>`;
  }

  function renderRecentRunsSection(state) {
    const runs = Array.isArray(state.runs) ? state.runs : [];
    const showAll = Boolean(state.overviewShowAllRuns);
    const TOP_N = 3;
    const visible = showAll ? runs : runs.slice(0, TOP_N);
    const extra = Math.max(0, runs.length - TOP_N);

    if (!runs.length) {
      return `<section class="recent-runs-section">
        <div class="wd-head">
          <div class="wd-head-left">
            <span class="card-kicker" style="margin:0">DISPATCH RUNS</span>
            <span class="wd-head-title">最近调度任务</span>
          </div>
          <button class="btn btn-primary btn-xs" onclick="window.AgentHubApp.openLauncher('', 'standard')">+ 新建任务</button>
        </div>
        <div class="wd-empty">暂无历史调度任务 — 可点击「+ 新建任务」启动单任务、独立复核、长程或 Loop 任务。</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn btn-accent btn-xs" onclick="window.AgentHubApp.openLauncher('', 'long')">+ 启动长任务</button>
          <button class="btn btn-xs" onclick="window.AgentHubApp.openLauncher('', 'loop')">+ 启动持续循环 (Loop)</button>
        </div>
      </section>`;
    }

    const cards = visible.map(r => {
      const isCur = r.id === state.selectedRunId;
      const dotCls = (r.status === 'running' || r.status === 'queued') ? 'working'
        : (r.status === 'succeeded' ? 'ready' : (r.status === 'failed' ? 'cooldown' : (r.status === 'paused' ? 'warn' : 'dormant')));
      const prof = r.execution_profile && r.execution_profile !== 'standard'
        ? `<span class="lane-tag">${esc(PROFILE_LABEL[r.execution_profile] || r.execution_profile)}</span>` : '';
      const modeTag = `<span class="lane-tag">${esc(r.kind || 'run')}/${esc(r.mode || 'readonly')}</span>`;
      const agentsIcons = (r.agents || []).slice(0, 5).map(aid => renderAgentIcon(aid, 18)).join('');
      const stepInfo = r.rounds_planned ? `计划 ${r.rounds_planned} 轮` : '';
      return `<div class="run-entry-card ${isCur ? 'current' : ''}" onclick="window.AgentHubApp.openRunInBoard('${esc(r.id)}')">
        <div class="run-entry-left">
          <span class="state-dot ${dotCls}"></span>
          <div class="run-entry-info">
            <div class="run-entry-title">${esc(r.title || r.id)}</div>
            <div class="run-entry-meta">
              <span class="pill ${esc(r.status)}" style="font-size:10px;padding:1px 7px">${esc(STATUS_MAP[r.status] || r.status)}</span>
              ${modeTag}${prof}${stepInfo ? `<span>${esc(stepInfo)}</span>` : ''}
            </div>
          </div>
        </div>
        <div class="run-entry-right">
          <div class="run-agent-stack">${agentsIcons}</div>
          <span class="run-entry-cta">查看消息板 →</span>
        </div>
      </div>`;
    }).join('');

    const toggleHtml = extra > 0
      ? `<div class="wd-foot"><button class="link-btn" onclick="window.AgentHubApp.toggleOverviewAllRuns()">${showAll ? '收起较早任务（仅看最近 3 条）' : `展开其余 ${extra} 条较早任务`}</button><span></span></div>`
      : '';

    return `<section class="recent-runs-section">
      <div class="wd-head">
        <div class="wd-head-left">
          <span class="card-kicker" style="margin:0">DISPATCH RUNS</span>
          <span class="wd-head-title">最近调度任务</span>
          <span class="muted" style="font-size:11.5px">${runs.length} 条记录 · 点击进入消息板</span>
        </div>
        <button class="btn btn-primary btn-xs" onclick="window.AgentHubApp.openLauncher('', 'standard')">+ 新建任务</button>
      </div>
      <div class="recent-runs-list">${cards}</div>
      ${toggleHtml}
    </section>`;
  }

  function renderOverviewTab(state) {
    const container = document.getElementById('tab-overview');
    if (!container) return;
    const agents = state.overview?.agents || [];
    const watchdogHtml = renderWatchdogSection(state);
    const runsHtml = renderRecentRunsSection(state);
    const latestByAgent = {};
    const curRun = state.currentRun;
    if (curRun && Array.isArray(curRun.steps)) {
      curRun.steps.forEach(s => { latestByAgent[s.agent_id] = s; });
    }

    container.innerHTML = `
      <div class="tab-panel">
        ${watchdogHtml}
        ${runsHtml}
        <div class="section-head"><span>团队速览</span><span class="muted" style="font-size:11.5px;font-weight:500">点击卡片配置模型、额度与专属角色</span></div>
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

  function renderBoardContext(state) {
    const run = state.currentRun;
    const pillsEl = document.getElementById('board-ctx-pills');
    const actsEl = document.getElementById('board-ctx-actions');
    const detailEl = document.getElementById('board-ctx-detail');
    if (!pillsEl || !actsEl || !detailEl) return;

    if (!run) {
      pillsEl.innerHTML = '';
      actsEl.innerHTML = `<button class="btn btn-primary btn-xs" onclick="window.AgentHubApp.openLauncher('', 'standard')">+ 新建任务</button>`;
      detailEl.innerHTML = '';
      return;
    }

    const steps = Array.isArray(run.steps) ? run.steps : [];
    const doneCount = steps.filter(s => s.status === 'succeeded').length;
    const totalPlanned = Math.max(steps.length, Number(run.rounds_planned || 1));
    const pct = totalPlanned > 0 ? Math.min(100, Math.round((doneCount / totalPlanned) * 100)) : 0;
    const isRunning = run.status === 'running' || run.status === 'queued';
    const isPaused = run.status === 'paused';
    const isLongOrLoop = run.execution_profile === 'long' || run.execution_profile === 'loop';
    const promptOpen = Boolean(state.boardPromptOpen);

    pillsEl.innerHTML = [
      `<span class="lane-tag">${esc(run.kind || 'run')}/${esc(run.mode || 'readonly')}</span>`,
      run.execution_profile && run.execution_profile !== 'standard' ? `<span class="pill profile">${esc(PROFILE_LABEL[run.execution_profile] || run.execution_profile)}</span>` : '',
      `<span class="pill ${esc(run.status)}">${esc(STATUS_MAP[run.status] || run.status)}</span>`
    ].filter(Boolean).join('');

    const ctrlBtns = [];
    if (isRunning && isLongOrLoop) ctrlBtns.push(`<button class="btn btn-warn btn-xs" onclick="window.AgentHubApp.pauseRun('${esc(run.id)}')">暂停</button>`);
    if (isPaused) ctrlBtns.push(`<button class="btn btn-ok btn-xs" onclick="window.AgentHubApp.resumeRun('${esc(run.id)}')">恢复继续</button>`);
    if (isRunning || isPaused) ctrlBtns.push(`<button class="btn btn-danger btn-xs" onclick="window.AgentHubApp.cancelActiveRun()">终止</button>`);
    if (run.prompt) ctrlBtns.push(`<button class="btn btn-xs" onclick="window.AgentHubApp.toggleBoardPrompt()">${promptOpen ? '收起指令' : '查看原始指令'}</button>`);
    ctrlBtns.push(`<button class="btn btn-xs" onclick="window.AgentHubApp.switchTab('overview')">← 返回概览</button>`);
    actsEl.innerHTML = ctrlBtns.join('');

    const agentsIcons = (run.agents || []).map(aid => {
      const a = getAgent(state, aid);
      return `<span class="lane-tag" style="display:inline-flex;align-items:center;gap:4px">${renderAgentIcon(aid, 14)}${esc(a?.name || aid)}</span>`;
    }).join('');
    const pauseBanner = run.pause_reason ? `<div class="pause-banner">${esc(run.pause_reason)}</div>` : '';
    const promptBox = (promptOpen && run.prompt) ? `<div class="board-ctx-prompt">${esc(run.prompt)}</div>` : '';

    detailEl.innerHTML = `
      <div class="board-ctx-summary">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">${agentsIcons}</div>
        <div style="display:flex;align-items:center;gap:8px;min-width:160px;flex:0 1 240px">
          <div class="prog-track" style="flex:1"><div class="prog-fill" style="width:${pct}%"></div></div>
          <span style="font-variant-numeric:tabular-nums;white-space:nowrap">${doneCount}/${totalPlanned} (${pct}%)</span>
        </div>
      </div>
      ${pauseBanner}
      ${promptBox}
    `;
  }

  function renderBoardTab(state) {
    renderBoardContext(state);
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
      (run.steps || []).map(s => [s.id, s.status, s.output_text?.length || 0, s.duration_ms || 0, s.error_text || '', s.phase_meta?.label || '', s.phase_meta?.extensions_used || 0, state.expandedSteps.has(String(s.id)), state.rawSteps.has(String(s.id))])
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

      const pmeta = state.stepPhaseMeta?.[sid] || s.phase_meta || {};
      const extUsed = Number(pmeta.extensions_used || 0);
      const showPhase = (isStepRun && pmeta.label) || extUsed > 0;
      const phaseTxt = isStepRun ? (pmeta.label || '运行中') : (extUsed > 0 ? `已续期 ×${extUsed}` : '');
      const phaseCls = (pmeta.phase === 'extended' || extUsed > 0) ? 'extended' : '';
      const phaseTip = pmeta.policy_summary ? `${pmeta.policy_summary}${pmeta.hard_wall_sec ? ` (软限 ${pmeta.effective_wall_sec || pmeta.soft_wall_sec}s / 硬顶 ${pmeta.hard_wall_sec}s)` : ''}` : '';
      const phaseBadgeHtml = showPhase
        ? `<span class="phase-badge ${phaseCls}" data-phase-step="${esc(sid)}" title="${esc(phaseTip)}">${esc(phaseTxt)}</span>`
        : `<span class="phase-badge" data-phase-step="${esc(sid)}" style="display:none"></span>`;

      html += `<div class="lane ${esc(s.status)}" id="board-step-${esc(sid)}" data-step-id="${esc(sid)}">
        <div class="lane-head">
          <div class="lane-agent">
            <span class="state-dot ${isStepRun ? 'working' : (s.status === 'succeeded' ? 'ready' : (s.status === 'partial' ? 'warn' : (s.status === 'failed' ? 'cooldown' : 'dormant')))}"></span>
            ${renderAgentIcon(s.agent_id, 24)}
            <span>${esc(agent?.name || s.agent_id)}</span>
            ${s.role_label ? `<span class="lane-tag">${esc(s.role_label)}</span>` : ''}
            ${s.model ? `<span class="lane-tag">${esc(s.model)}</span>` : ''}
          </div>
          <div class="lane-right">
            ${phaseBadgeHtml}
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
    if (state.memberPersonaDirty) return;
    if (focused && focused.closest('#tab-members') && ['SELECT', 'INPUT', 'TEXTAREA'].includes(focused.tagName)) return;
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
      if (tier === 'active') {
        const isPrioM = Boolean(a.priorityDispatch || b.priority_dispatch);
        btns.push(`<button class="btn btn-xs btn-prio-member ${isPrioM ? 'active' : ''}" onclick="window.AgentHubApp.togglePriority('${esc(a.id)}', ${isPrioM ? 'false' : 'true'})">${isPrioM ? '★ 取消优先' : '☆ 强制优先'}</button>`);
      }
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
    const supportsAdvisor = Boolean(m.supportsAdvisor);
    const curAdvisor = m.currentAdvisor || '';
    const defaultAdvisor = m.defaultAdvisor || '';
    const advOpts = Array.isArray(m.advisorOptions) && m.advisorOptions.length ? m.advisorOptions : opts;
    const modelOptsHtml = `<option value="">默认</option>`
      + opts.map(o => `<option value="${esc(o.id)}" ${o.id === curModel ? 'selected' : ''}>${esc(o.label || o.id)}</option>`).join('')
      + (curModel && !opts.some(o => o.id === curModel) ? `<option value="${esc(curModel)}" selected>${esc(curModel)}</option>` : '');
    const presets = Array.isArray(q.presets) ? q.presets : [];
    const curPreset = q.presetId || b.quota_preset || '';
    const presetOptsHtml = presets.length
      ? presets.map(p => `<option value="${esc(p.id)}" ${p.id === curPreset ? 'selected' : ''}>${esc(p.label)}</option>`).join('')
      : `<option value="">${q.source === 'official' ? '官方实时窗口' : '无预设'}</option>`;

    const shortAdvName = val => {
      const s = String(val || '').split('/').pop();
      return s.replace(/^MiniMax-/i, '');
    };
    const defaultAdvLbl = defaultAdvisor === 'off' ? '关闭' : (defaultAdvisor ? shortAdvName(defaultAdvisor) : '');
    const advOptsHtml = supportsAdvisor
      ? `<option value="" ${curAdvisor === '' ? 'selected' : ''}>跟随 CLI 默认${defaultAdvLbl ? ` (${esc(defaultAdvLbl)})` : ''}</option>`
        + `<option value="off" ${curAdvisor === 'off' ? 'selected' : ''}>关闭顾问模式（单模型）</option>`
        + advOpts.map(o => `<option value="${esc(o.id)}" ${o.id === curAdvisor ? 'selected' : ''}>${esc(o.label || o.id)}</option>`).join('')
        + (curAdvisor && curAdvisor !== 'off' && !advOpts.some(o => o.id === curAdvisor) ? `<option value="${esc(curAdvisor)}" selected>${esc(curAdvisor)}</option>` : '')
      : '';
    const effectiveAdv = curAdvisor || defaultAdvisor || '';
    const advActive = supportsAdvisor && effectiveAdv && effectiveAdv !== 'off';
    const isDsM4Preset = supportsAdvisor
      && curModel === 'minimax/DeepSeek-Flash'
      && effectiveAdv === 'minimax/MiniMax-M4';
    const advisorBannerHtml = supportsAdvisor ? `<div class="advisor-banner ${advActive ? 'active' : ''}">
      <div class="advisor-info">
        <span class="advisor-badge">${advActive ? '顾问模式已开启' : '单模型模式'}</span>
        <span>${advActive
          ? `执行：<strong>${esc((curModel || '默认').split('/').pop())}</strong>${curEffort ? ` (${esc(curEffort)})` : ''} · 规划顾问：<strong>${esc(effectiveAdv.split('/').pop())}</strong>${curAdvisor === '' ? ' <span class="muted">(CLI 默认)</span>' : ''}`
          : '当前未启用规划顾问，全程由单个执行模型处理'
        }</span>
      </div>
      <div class="advisor-actions">
        <button type="button" class="btn btn-xs ${isDsM4Preset ? 'btn-primary' : 'btn-accent'}" onclick="window.AgentHubApp.applyAdvisorPreset('${esc(a.id)}', 'minimax/DeepSeek-Flash', 'xhigh', 'minimax/MiniMax-M4')">${isDsM4Preset ? '✓ DS 执行 + M4 规划' : 'DS 执行 + M4 规划'}</button>
        ${advActive ? `<button type="button" class="btn btn-xs" onclick="window.AgentHubApp.applyAdvisorPreset('${esc(a.id)}', '${esc(curModel)}', '${esc(curEffort)}', 'off')">关闭顾问</button>` : ''}
      </div>
    </div>` : '';

    const controlsHtml = (!isCore && tier !== 'uninstalled') ? `<div class="insp-controls ${supportsAdvisor ? 'has-advisor' : ''}">
      <div><span class="field-lbl">${supportsAdvisor ? '执行模型 (Execution)' : '模型 (Model)'}</span><select class="ctl" id="insp-model" onchange="window.AgentHubApp.onModelChange('${esc(a.id)}')">${modelOptsHtml}</select></div>
      <div><span class="field-lbl">思考强度 (Effort)</span><select class="ctl" id="insp-effort" onchange="window.AgentHubApp.saveModel('${esc(a.id)}')">${buildEffortOptions(a, curModel, curEffort)}</select></div>
      ${supportsAdvisor ? `<div><span class="field-lbl">顾问/规划模型 (Advisor)</span><select class="ctl" id="insp-advisor" onchange="window.AgentHubApp.saveModel('${esc(a.id)}')">${advOptsHtml}</select></div>` : ''}
      <div><span class="field-lbl">套餐额度预设</span><select class="ctl" id="insp-preset" ${presets.length ? '' : 'disabled'} onchange="window.AgentHubApp.saveQuotaPreset('${esc(a.id)}', this.value)">${presetOptsHtml}</select></div>
    </div>${advisorBannerHtml}` : (isCore ? `<div class="muted" style="font-size:12.5px">主控核心窗口，负责规划、审阅与调度活跃舰队（不参与外部 CLI 自动派单）。</div>` : '');

    const qSrc = q.source || ((a.usage?.windows || []).length ? 'official' : 'none');
    const qSrcLabel = q.sourceLabel || (qSrc === 'official' ? '官方实时' : '套餐估算');
    const rem = agentQuotaPct(a);
    const qSummary = q.summary || (rem != null ? `剩余 ${Math.round(rem)}%` : '暂无额度数据');
    const officialWins = (a.usage?.windows || []);
    const quotaWins = Array.isArray(q.windows) ? q.windows : [];
    const winItems = officialWins.length
      ? officialWins.map(w => {
          const wRem = Number(w.remainingPercent ?? (100 - (w.usedPercent ?? 0)));
          const resetSub = w.resetsAtText ? `<span class="win-detail">${esc(w.resetsAtText)}</span>` : '';
          return `<div class="win-item"><div class="win-head"><span>${esc(w.label)}</span><strong style="color:var(--text)">剩 ${Math.round(wRem)}%</strong></div><div class="mini-bar-bg"><div class="mini-bar-fg" style="width:${Math.max(0, Math.min(100, wRem))}%;background:${remBarColor(wRem)}"></div></div>${resetSub}</div>`;
        }).join('')
      : quotaWins.map(w => {
          const wRem = Number(w.remainingPercent ?? (100 - (w.usedPercent ?? 0)));
          const detSub = w.detail ? `<span class="win-detail">${esc(w.detail)}</span>` : '';
          return `<div class="win-item"><div class="win-head"><span>${esc(w.label)}</span><strong style="color:var(--text)">剩 ${Math.round(wRem)}%</strong></div><div class="mini-bar-bg"><div class="mini-bar-fg" style="width:${Math.max(0, Math.min(100, wRem))}%;background:${remBarColor(wRem)}"></div></div>${detSub}</div>`;
        }).join('');
    const paceHtml = pace.etaText ? `<span class="pace-badge ${esc(pace.status || 'calm')}">${esc(pace.etaText)}</span>` : '';
    const calBtnHtml = (!isCore && qSrc !== 'official')
      ? `<button type="button" class="btn btn-xs" onclick="window.AgentHubApp.openCalibrateModal('${esc(a.id)}')">${q.calibrated ? '更新校准' : '校准余量'}</button>`
      : '';
    const todayTok = a.usage?.today?.total || 0, weekTok = a.usage?.week?.total || 0;
    const todayCredits = Number(a.usage?.today?.credits || 0);
    const weekCredits = Number(a.usage?.week?.credits || 0);
    const monthCredits = Number((a.usage?.calendarMonth || a.usage?.month || {}).credits || 0);
    const creditLine = (todayCredits > 0 || weekCredits > 0 || monthCredits > 0)
      ? ` · 今日 ${todayCredits.toFixed(1)} / 7天 ${weekCredits.toFixed(1)} / 本月 ${monthCredits.toFixed(1)} 积分`
      : '';
    const basisHtml = q.basisNote ? `<div class="quota-basis">${esc(q.basisNote)}</div>` : '';

    const curRole = String(b.role_hint || '').trim();
    const curSysPrompt = String(b.system_prompt || '');
    const showPreview = Boolean(state.memberPersonaPreview);
    const chipsHtml = ROLE_PRESETS.map(p => {
      const act = curRole === p.label ? 'active' : '';
      return `<button type="button" class="role-chip ${act}" data-role-label="${esc(p.label)}" onclick="window.AgentHubApp.pickRolePreset(this.dataset.roleLabel)">${esc(p.label)}</button>`;
    }).join('');

    const personaHtml = !isCore ? `<div class="persona-card">
      <div class="persona-head">
        <div class="persona-title-wrap">
          <span class="persona-title">角色定位与专属指导 (Markdown)</span>
          <span class="pill ${curSysPrompt.trim() ? 'ready' : 'dormant'}" id="persona-status-pill">${curSysPrompt.trim() ? '已配置专属指导' : '未配置'}</span>
        </div>
        <div style="display:flex;gap:6px;align-items:center">
          <button type="button" class="btn btn-xs" onclick="window.AgentHubApp.toggleMemberPersonaPreview()">${showPreview ? '继续编辑' : '预览 Markdown'}</button>
        </div>
      </div>
      <div class="role-chip-row">${chipsHtml}</div>
      <div class="persona-role-row">
        <input type="text" class="ctl" id="member-role-input" value="${esc(curRole)}" placeholder="自定义角色名称（如：安全审查官 / 架构复核）" oninput="window.AgentHubApp.markMemberPersonaDirty()" />
        <button type="button" class="btn btn-xs" onclick="window.AgentHubApp.applySelectedRoleTemplate()">套用该角色模板</button>
      </div>
      ${showPreview
        ? `<div class="persona-preview md-prose" id="member-sysprompt-preview">${curSysPrompt.trim() ? MD.render(curSysPrompt) : '<span class="muted">暂无专属 Markdown 指导内容，切回「继续编辑」填写或点「套用该角色模板」。</span>'}</div>`
        : `<textarea class="persona-editor" id="member-sysprompt-input" maxlength="8000" placeholder="类似自带的 AGENTS.md / Markdown 指导：每次 Agent Hub 调度 ${esc(a.name)} 执行任务（委派/复核/圆桌/长程/Loop）时都会自动附带到指令前面。&#10;&#10;示例：&#10;## 审查要求&#10;- 优先检查安全边界与回归风险&#10;- 按 P0/P1/P2 分级列出精确行号" oninput="window.AgentHubApp.onMemberPersonaInput()">${esc(curSysPrompt)}</textarea>`
      }
      <div class="persona-foot">
        <span class="persona-meta"><span id="persona-char-count">${curSysPrompt.length}</span> / 8000 字符 · 调度该成员时自动注入（不影响后台看门狗压缩器）</span>
        <div style="display:flex;gap:6px">
          <button type="button" class="btn btn-xs" onclick="window.AgentHubApp.clearMemberPersona()">清空指导</button>
          <button type="button" class="btn btn-primary btn-xs" onclick="window.AgentHubApp.saveMemberPersona('${esc(a.id)}')">保存角色与指导</button>
        </div>
      </div>
    </div>` : '';

    container.innerHTML = `<div class="tab-panel">
      <div class="member-detail-card">
        <div class="insp-head">
          <div class="insp-id">
            ${renderAgentIcon(a.id, 44)}
            <div>
              <div class="insp-name">${esc(a.name)} <span class="pill ${esc(status)}">${esc(pillTxt)}</span> <span class="pill dormant">${esc(TIER_LABEL[tier] || tier)}</span> ${adapterTag}</div>
              <div class="insp-sub">${cliText}${a.running ? ' · <span class="gui-dot"></span> 桌面端运行中' : ''}${curRole ? ` · ${esc(curRole)}` : ''}</div>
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
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              <span style="font-size:12px;font-weight:650;color:${rem != null ? remBarColor(rem) : 'var(--muted)'};font-variant-numeric:tabular-nums">
                ${rem != null ? `剩 ${rem.toFixed(rem % 1 === 0 ? 0 : 1)}%` : '未计算'}
                <span class="muted" style="font-weight:400;margin-left:6px">${esc(qSummary)}</span>
              </span>
              ${calBtnHtml}
            </div>
          </div>
          <div class="bar-bg"><div class="bar-fg" style="width:${rem != null ? Math.max(0, Math.min(100, rem)) : 0}%;background:${remBarColor(rem)}"></div></div>
          ${winItems ? `<div class="win-grid">${winItems}</div>` : ''}
          <div class="stats-line">
            <span>今日 ${fmtTok(todayTok)} tok · 7天 ${fmtTok(weekTok)} tok${creditLine}</span>
            <span title="${esc(cost.disclaimer || '基于公开模型单价估算，非厂商官方账单')}">估算成本：今日 ${fmtUSD(cost.todayUSD)} · 7天 ${fmtUSD(cost.weekUSD)} (est)</span>
          </div>
          ${basisHtml}
        </div>
        ${personaHtml}
      </div>
    </div>`;
  }

  function populateLauncherAgents(state, preselectAgent) {
    const sel = document.getElementById('lc-agent');
    if (!sel) return;
    const allAgents = state.overview?.agents || [];
    const agents = allAgents.filter(a => agentTier(a) !== 'core');
    const prioNames = allAgents
      .filter(a => a.priorityDispatch && !a.priorityBypassReason)
      .sort((x, y) => (Number(x.priorityOrder || 999) - Number(y.priorityOrder || 999)))
      .map(a => a.shortName || a.name);
    const autoLbl = prioNames.length
      ? `自动路由 (Auto · 强制优先: ${prioNames.join(' → ')})`
      : '自动路由 (Auto)';
    sel.innerHTML = `<option value="">${esc(autoLbl)}</option>` + agents.map(a => {
      const t = agentTier(a);
      const tags = [];
      if (a.priorityDispatch) tags.push(a.priorityBypassReason ? `★暂避` : `★#${a.priorityOrder || 1}`);
      if (t === 'uninstalled') tags.push('未安装');
      else if (t === 'dormant') tags.push('休眠');
      else if (a.budget?.cooldown_active) tags.push('冷却');
      const suffix = tags.length ? ` (${tags.join(' · ')})` : '';
      return `<option value="${esc(a.id)}" ${a.id === preselectAgent ? 'selected' : ''}>${esc(a.name)}${suffix}</option>`;
    }).join('');
  }

  function renderProjectDropdown(state, filterText) {
    const menu = document.getElementById('lc-cwd-menu');
    if (!menu) return;
    const q = String(filterText || '').trim().toLowerCase();
    const list = Array.isArray(state.projects) ? state.projects : [];
    const filtered = q
      ? list.filter(p => (p.name || '').toLowerCase().includes(q) || (p.path || '').toLowerCase().includes(q) || (p.shortPath || '').toLowerCase().includes(q))
      : list;
    if (!filtered.length) {
      menu.innerHTML = `<div class="dir-empty">${list.length ? '未匹配到项目目录，可直接输入路径或点「选择文件夹…」' : '暂未发现本地项目目录，可点击「选择文件夹…」手动选取'}</div>`;
      return;
    }
    const curVal = (document.getElementById('lc-cwd')?.value || '').trim().replace(/\/+$/, '');
    menu.innerHTML = filtered.map(p => {
      const sel = curVal && curVal === String(p.path || '').replace(/\/+$/, '');
      const badges = [];
      if (p.pinned) badges.push('<span class="dir-badge pin">收藏</span>');
      if (p.activeInAntigravity || (p.sources || []).includes('antigravity')) badges.push('<span class="dir-badge agy">AGY</span>');
      if ((p.sources || []).includes('history') && !p.pinned) badges.push('<span class="dir-badge">历史</span>');
      if (p.isGit) badges.push('<span class="dir-badge git">Git</span>');
      return `<div class="dir-item ${sel ? 'selected' : ''}" onmousedown="event.preventDefault();window.AgentHubApp.pickProjectDir(this.dataset.path)" data-path="${esc(p.path)}">
        <div class="dir-item-main">
          <div class="dir-item-top">
            <span class="dir-item-name">${esc(p.name)}</span>
            ${badges.join('')}
          </div>
          <div class="dir-item-path" title="${esc(p.path)}">${esc(p.shortPath || p.path)}</div>
        </div>
        <button type="button" class="dir-pin-btn ${p.pinned ? 'active' : ''}" title="${p.pinned ? '取消收藏' : '收藏到顶部'}"
          onmousedown="event.preventDefault();event.stopPropagation();window.AgentHubApp.toggleProjectPin(this.dataset.path, ${p.pinned ? 'false' : 'true'})" data-path="${esc(p.path)}">${p.pinned ? '★' : '☆'}</button>
      </div>`;
    }).join('');
  }

  function formatModelDisplay(m) {
    if (!m) return '';
    const curM = String(m.currentModel || '').trim();
    const curEff = String(m.currentEffort || '').trim();
    const base = curM ? curM.split('/').pop() : '';
    const main = curEff && curEff !== 'default' ? `${base}$${curEff}` : base;
    if (m.supportsAdvisor) {
      const adv = String(m.currentAdvisor || m.defaultAdvisor || '').trim();
      if (adv && adv !== 'off') {
        const advShort = adv.split('/').pop().replace(/^MiniMax-/i, '');
        return `${main} + 顾问 ${advShort}`;
      }
    }
    return String(m.currentSpec || main || '');
  }

  return {
    ROLE_PRESETS,
    esc,
    fmtDuration,
    getAgent,
    formatModelDisplay,
    buildEffortOptions,
    renderRunSwitcher,
    renderSidebar,
    renderHeaderMeta,
    renderOverviewTab,
    renderBoardTab,
    renderMembersTab,
    populateLauncherAgents,
    renderProjectDropdown
  };
})();
