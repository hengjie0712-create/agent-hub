/* Agent Hub v0.7 interactive animated SVG hub-and-spoke topology graph */
window.AgentHubTopology = (function () {
  function esc(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  function quotaColor(rem) {
    if (rem == null) return 'var(--dim)';
    if (rem <= 15) return 'var(--err)';
    if (rem <= 35) return 'var(--warn)';
    return 'var(--ok)';
  }

  function render(container, state) {
    if (!container) return;
    const agents = state.overview?.agents || [];
    if (!agents.length) {
      container.innerHTML = '<div class="empty">正在扫描舰队拓扑...</div>';
      return;
    }

    const core = agents.find(a => a.tier === 'core' || a.id === 'antigravity') || agents[0];
    const run = state.currentRun;
    const runAgents = new Set((run && run.agents) || []);
    const activeStepsByAgent = {};
    if (run && Array.isArray(run.steps)) {
      run.steps.forEach(s => {
        if (s.status === 'running' || s.status === 'queued') activeStepsByAgent[s.agent_id] = s;
      });
    }

    // Show active fleet + dormant + any agent involved in the current run
    const spokes = agents.filter(a => a.id !== core.id && (a.tier === 'active' || a.tier === 'dormant' || runAgents.has(a.id)));
    const uninstalled = agents.filter(a => a.id !== core.id && a.tier === 'uninstalled' && !runAgents.has(a.id));

    const W = 860;
    const H = Math.max(420, Math.min(540, 120 + spokes.length * 76));
    const cx = 155;
    const cy = H / 2;
    const rx = 470;
    const topPad = 62;
    const span = H - topPad * 2;

    const positions = spokes.map((a, idx) => {
      const y = spokes.length === 1 ? cy : topPad + (span * idx) / (spokes.length - 1);
      const waveX = Math.sin((idx / Math.max(1, spokes.length - 1)) * Math.PI) * 38;
      return { agent: a, x: rx + waveX, y };
    });

    const defs = [
      '<defs>',
      '<linearGradient id="topo-flow-grad" x1="0%" y1="0%" x2="100%" y2="0%">',
      '<stop offset="0%" stop-color="var(--cyan)" stop-opacity="0.9"/>',
      '<stop offset="100%" stop-color="var(--ok)" stop-opacity="0.95"/>',
      '</linearGradient>',
      '<filter id="topo-glow" x="-40%" y="-40%" width="180%" height="180%">',
      '<feGaussianBlur stdDeviation="4" result="blur"/>',
      '<feMerge><feMergeNode in="blur"/><feMergeNode in="SourceGraphic"/></feMerge>',
      '</filter>',
      `<clipPath id="clip-core"><rect x="${cx - 24}" y="${cy - 24}" width="48" height="48" rx="12"/></clipPath>`,
      ...positions.map((p, i) => `<clipPath id="clip-sp-${i}"><rect x="${p.x - 18}" y="${p.y - 18}" width="36" height="36" rx="10"/></clipPath>`),
      '</defs>'
    ].join('');

    const edges = positions.map((p, i) => {
      const a = p.agent;
      const isLive = Boolean(activeStepsByAgent[a.id]) || a.activeRunCount > 0;
      const isInRun = runAgents.has(a.id);
      const isPaused = isInRun && run?.status === 'paused';
      const cp1x = cx + (p.x - cx) * 0.44;
      const cp2x = cx + (p.x - cx) * 0.56;
      const d = `M ${cx + 34} ${cy} C ${cp1x} ${cy}, ${cp2x} ${p.y}, ${p.x - 30} ${p.y}`;
      const pathId = `topo-edge-${i}`;

      if (isLive) {
        return `<g>
          <path id="${pathId}" d="${d}" fill="none" stroke="url(#topo-flow-grad)" stroke-width="2.6" opacity="0.88" class="topo-edge-active"/>
          <circle r="4.2" fill="var(--ok)" filter="url(#topo-glow)">
            <animateMotion dur="1.7s" repeatCount="indefinite" path="${d}"/>
          </circle>
          <circle r="3.0" fill="var(--cyan)" opacity="0.85">
            <animateMotion dur="1.7s" begin="0.85s" repeatCount="indefinite" path="${d}"/>
          </circle>
        </g>`;
      }
      if (isPaused) {
        return `<path id="${pathId}" d="${d}" fill="none" stroke="var(--warn)" stroke-width="2" stroke-dasharray="6 6" opacity="0.8"/>`;
      }
      if (isInRun) {
        return `<path id="${pathId}" d="${d}" fill="none" stroke="var(--cyan)" stroke-width="1.9" opacity="0.55"/>`;
      }
      return `<path id="${pathId}" d="${d}" fill="none" stroke="var(--border-strong)" stroke-width="1.4" stroke-dasharray="4 5" opacity="0.72"/>`;
    }).join('');

    const coreRem = core.quota?.remainingPercent;
    const coreRingC = 2 * Math.PI * 33;
    const coreDash = coreRem != null ? coreRingC * Math.max(0, Math.min(100, coreRem)) / 100 : coreRingC * 0.3;
    const hasAnyRunning = Object.keys(activeStepsByAgent).length > 0 || (state.overview?.activeRunsCount || 0) > 0;

    const coreNode = `<g class="topo-node topo-core" onclick="window.AgentHubApp.inspectFromTopology('${esc(core.id)}')">
      ${hasAnyRunning ? `<circle cx="${cx}" cy="${cy}" r="42" fill="none" stroke="var(--cyan)" stroke-width="1.5" class="topo-halo"/>` : ''}
      <circle cx="${cx}" cy="${cy}" r="33" fill="var(--surface)" stroke="var(--border)" stroke-width="3.5"/>
      <circle cx="${cx}" cy="${cy}" r="33" fill="none" stroke="${quotaColor(coreRem)}" stroke-width="3.5"
        stroke-dasharray="${coreDash.toFixed(1)} ${coreRingC.toFixed(1)}" transform="rotate(-90 ${cx} ${cy})" stroke-linecap="round"/>
      <image href="/api/icon/${encodeURIComponent(core.id)}" x="${cx - 24}" y="${cy - 24}" width="48" height="48" clip-path="url(#clip-core)"/>
      <text x="${cx}" y="${cy + 56}" text-anchor="middle" class="topo-name">${esc(core.name)}</text>
      <text x="${cx}" y="${cy + 73}" text-anchor="middle" class="topo-sub">COMMAND CORE${coreRem != null ? ` · 剩 ${Math.round(coreRem)}%` : ''}</text>
    </g>`;

    const spokeNodes = positions.map((p, i) => {
      const a = p.agent;
      const isLive = Boolean(activeStepsByAgent[a.id]) || a.activeRunCount > 0;
      const isPaused = runAgents.has(a.id) && run?.status === 'paused';
      const isSelected = a.id === state.selectedAgentId;
      const rem = a.quota?.remainingPercent;
      const rC = 2 * Math.PI * 26;
      const dash = rem != null ? rC * Math.max(0, Math.min(100, rem)) / 100 : rC * 0.2;
      const stLabel = isLive
        ? (run?.execution_profile === 'loop' ? `Loop 执行中` : 'Working')
        : isPaused ? '已暂停'
        : a.budget?.cooldown_active ? '冷却中'
        : a.tier === 'dormant' ? '按需休眠'
        : '就绪';
      const rawModel = a.models?.currentModel ? a.models.currentModel.split('/').pop() : '';
      const modelTxt = rawModel ? ` · ${rawModel}` : '';

      return `<g class="topo-node ${isSelected ? 'selected' : ''}" onclick="window.AgentHubApp.inspectFromTopology('${esc(a.id)}')">
        ${isLive ? `<circle cx="${p.x}" cy="${p.y}" r="34" fill="none" stroke="var(--ok)" stroke-width="1.6" class="topo-halo"/>` : ''}
        <circle cx="${p.x}" cy="${p.y}" r="26" fill="var(--surface)" stroke="var(--border)" stroke-width="3"/>
        <circle cx="${p.x}" cy="${p.y}" r="26" fill="none" stroke="${quotaColor(rem)}" stroke-width="3"
          stroke-dasharray="${dash.toFixed(1)} ${rC.toFixed(1)}" transform="rotate(-90 ${p.x} ${p.y})" stroke-linecap="round"/>
        <image href="/api/icon/${encodeURIComponent(a.id)}" x="${p.x - 18}" y="${p.y - 18}" width="36" height="36" clip-path="url(#clip-sp-${i})"/>
        <text x="${p.x + 38}" y="${p.y - 3}" text-anchor="start" class="topo-name">${esc(a.shortName || a.name)}</text>
        <text x="${p.x + 38}" y="${p.y + 13}" text-anchor="start" class="topo-sub">${esc(stLabel)}${rem != null ? ` · 剩 ${Math.round(rem)}%` : ''}${esc(modelTxt.slice(0, 22))}</text>
      </g>`;
    }).join('');

    const sel = agents.find(a => a.id === state.selectedAgentId) || core;
    const ecoFooter = uninstalled.length
      ? `<div class="topo-eco-bar">未安装生态节点：${uninstalled.map(u => `<button class="topo-eco-chip" onclick="window.AgentHubApp.inspectFromTopology('${esc(u.id)}')">${esc(u.name)}</button>`).join('')}</div>`
      : '';

    container.innerHTML = `
      <div class="topo-card">
        <div class="topo-head">
          <div>
            <div class="card-kicker">SWARM TOPOLOGY</div>
            <div class="topo-caption">${run ? `当前任务：${esc(run.title)}（${esc(run.execution_profile || 'standard')} · ${esc(run.status)}）` : '实时调度拓扑 — 点击任意节点查看详情或直接派发长任务'}</div>
          </div>
          <div class="topo-legend">
            <span><i class="leg-dot live"></i>执行中</span>
            <span><i class="leg-dot warn"></i>暂停</span>
            <span><i class="leg-dot idle"></i>待命</span>
          </div>
        </div>
        <div class="topo-svg-wrap">
          <svg viewBox="0 0 ${W} ${H}" class="topo-svg" preserveAspectRatio="xMidYMid meet">
            ${defs}
            ${edges}
            ${coreNode}
            ${spokeNodes}
          </svg>
        </div>
        <div class="topo-sel-bar">
          <div class="topo-sel-left">
            <img src="/api/icon/${encodeURIComponent(sel.id)}" width="24" height="24" style="border-radius:6px" alt="" />
            <strong>${esc(sel.name)}</strong>
            <span class="muted">${esc(sel.budget?.role_hint || sel.cli?.version || '')}</span>
          </div>
          <div class="topo-sel-actions">
            <button class="btn btn-xs" onclick="window.AgentHubApp.switchTab('members')">查看成员详情</button>
            ${sel.tier !== 'core' && sel.tier !== 'uninstalled' ? `<button class="btn btn-primary btn-xs" onclick="window.AgentHubApp.openLauncher('${esc(sel.id)}', 'long')">向它派发长任务</button>` : ''}
          </div>
        </div>
        ${ecoFooter}
      </div>
    `;
  }

  return { render };
})();
