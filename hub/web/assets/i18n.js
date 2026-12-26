/* Agent Hub v0.10.0 Lightweight Bilingual i18n (ZH / EN) */
window.AgentHubI18n = (function () {
  const STORAGE_KEY = 'agenthub_lang';
  const DICT = {
    zh: {
      new_task: '+ 新建任务',
      theme_light: '亮',
      theme_dark: '暗',
      theme_system: '系统',
      sse_connecting: '连接中',
      sse_live: '实时',
      sse_offline: '离线',
      hitl_approve: '批准执行',
      hitl_readonly: '改只读执行',
      hitl_cancel: '取消',
      swarm_title: 'Agent Hub 舰队工作台',
      hdr_overview: '舰队总控概览',
      hdr_board: '任务消息板',
      hdr_member_prefix: '成员配置 · ',
      hdr_members: '舰队成员',
      hdr_topology: '舰队拓扑关系图',
      tab_overview: '概览',
      tab_board: '消息板',
      tab_members: '成员',
      tab_topology: '关系图',
      current_run: '当前任务',
      no_runs: '暂无任务记录',
      followup_placeholder: '针对当前任务继续追问或修正方向…',
      followup_btn: '追问',
      modal_close: '关闭',
      modal_cancel: '取消',
      lc_title: '新建调度任务',
      lc_profile: '执行时长策略',
      lc_prof_std: '标准',
      lc_prof_long: '长程单次',
      lc_prof_loop: '持续循环 Loop',
      lc_agent: '目标 Agent',
      lc_kind: '任务模式',
      lc_cwd: '项目目录（可选，worktree 必填）',
      lc_browse: '选择文件夹…',
      lc_verify_cmd: '独立验收命令（可选，仅 write/worktree/loop 生效）',
      lc_verify_placeholder: '如：pytest -q 或 python3 -m unittest',
      lc_prompt: '任务指令',
      lc_submit: '启动任务',
      wt_title: 'Worktree Diff 与独立验收',
      wt_verify_placeholder: '验收命令（如 pytest -q），留空使用任务默认命令',
      wt_run_verify: '运行验收',
      wt_discard: '丢弃并清理',
      wt_squash: 'Squash 合并',
      wt_merge: '合并到主分支',
      ho_title: '会话交接单',
      ho_copy_prompt: '复制 2 行指令',
      ho_copy_full: '复制全文',
      ho_recompress: '重新压缩',
      ho_launch: '一键交接（切到 Antigravity）',
    },
    en: {
      new_task: '+ New Task',
      theme_light: 'Light',
      theme_dark: 'Dark',
      theme_system: 'Auto',
      sse_connecting: 'Connecting',
      sse_live: 'Live',
      sse_offline: 'Offline',
      hitl_approve: 'Approve',
      hitl_readonly: 'Run Readonly',
      hitl_cancel: 'Cancel',
      swarm_title: 'Agent Hub Fleet Cockpit',
      hdr_overview: 'Agent Hub Fleet Cockpit',
      hdr_board: 'Task Board',
      hdr_member_prefix: 'Member · ',
      hdr_members: 'Fleet Members',
      hdr_topology: 'Fleet Topology',
      tab_overview: 'Overview',
      tab_board: 'Board',
      tab_members: 'Members',
      tab_topology: 'Topology',
      current_run: 'Active Run',
      no_runs: 'No runs yet',
      followup_placeholder: 'Send a follow-up or steer this run…',
      followup_btn: 'Send',
      modal_close: 'Close',
      modal_cancel: 'Cancel',
      lc_title: 'New Orchestration Task',
      lc_profile: 'Execution Profile',
      lc_prof_std: 'Standard',
      lc_prof_long: 'Long Single',
      lc_prof_loop: 'Continuous Loop',
      lc_agent: 'Target Agent',
      lc_kind: 'Mode',
      lc_cwd: 'Project Directory (required for worktree)',
      lc_browse: 'Browse…',
      lc_verify_cmd: 'Independent Verification Command (write/worktree/loop)',
      lc_verify_placeholder: 'e.g. pytest -q or npm test',
      lc_prompt: 'Task Prompt',
      lc_submit: 'Launch Task',
      wt_title: 'Worktree Diff & Verification',
      wt_verify_placeholder: 'Verification cmd (e.g. pytest -q), blank uses run default',
      wt_run_verify: 'Run Verification',
      wt_discard: 'Discard & Clean',
      wt_squash: 'Squash Merge',
      wt_merge: 'Merge to Main',
      ho_title: 'Session Handoff',
      ho_copy_prompt: 'Copy 2-Line Prompt',
      ho_copy_full: 'Copy Full Markdown',
      ho_recompress: 'Recompress',
      ho_launch: 'Launch in Antigravity',
    },
  };

  function detectDefaultLang() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (saved === 'en' || saved === 'zh') return saved;
    } catch (_) {}
    const nav = (navigator.language || '').toLowerCase();
    return nav.startsWith('en') ? 'en' : 'zh';
  }

  let current = detectDefaultLang();

  function getLang() {
    return current;
  }

  function t(key, fallback) {
    const table = DICT[current] || DICT.zh;
    if (Object.prototype.hasOwnProperty.call(table, key)) return table[key];
    return fallback !== undefined ? fallback : key;
  }

  function applyDom(root) {
    const scope = root || document;
    document.documentElement.setAttribute('lang', current === 'en' ? 'en' : 'zh-CN');
    scope.querySelectorAll('[data-i18n]').forEach(el => {
      const key = el.getAttribute('data-i18n');
      if (key) el.textContent = t(key, el.textContent);
    });
    scope.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
      const key = el.getAttribute('data-i18n-placeholder');
      if (key) el.setAttribute('placeholder', t(key, el.getAttribute('placeholder') || ''));
    });
    scope.querySelectorAll('.lang-btn').forEach(btn => {
      btn.classList.toggle('active', btn.getAttribute('data-lang-opt') === current);
    });
  }

  function setLang(lang) {
    const next = lang === 'en' ? 'en' : 'zh';
    current = next;
    try { localStorage.setItem(STORAGE_KEY, next); } catch (_) {}
    applyDom(document);
    return next;
  }

  return { getLang, setLang, t, applyDom };
})();
