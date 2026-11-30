import { useState, useRef, useEffect, useCallback, useMemo } from 'react';
import GraphPanel, { TYPE_COLOR, CFG_KIND_COLOR } from './GraphPanel.jsx';
import CodeViewer from './CodeViewer.jsx';
import {
  fetchFileContent,
  explainNode,
  downloadResultsAsJson,
} from '../api.js';

function extractSnippet(fullCode, startLine, maxLines = 60) {
  if (!fullCode || !startLine) return fullCode || '';
  const lines = fullCode.split('\n');
  const start = Math.max(0, startLine - 1);
  const end   = Math.min(lines.length, start + maxLines);
  return lines.slice(start, end).join('\n');
}

function findSymbolFile(symbolTable, funcName) {
  if (!symbolTable || !funcName) return null;
  if (symbolTable.functions?.[funcName]?.file) {
    return symbolTable.functions[funcName].file;
  }
  if (funcName.includes('.')) {
    const [cls, mth] = funcName.split('.', 2);
    if (symbolTable.classes?.[cls]?.methods?.[mth]?.file) {
      return symbolTable.classes[cls].methods[mth].file;
    }
  }
  for (const clsInfo of Object.values(symbolTable.classes || {})) {
    if (clsInfo.methods?.[funcName]?.file) {
      return clsInfo.methods[funcName].file;
    }
  }
  return null;
}

// ── Tiny AI summary component ─────────────────────────────
function AiSummary({ loading, summary }) {
  if (!loading && !summary) return null;
  return (
    <div className="ai-summary-box">
      {loading ? (
        <div className="ai-summary-loading">
          <span style={{ color: 'var(--accent)', fontSize: 10, letterSpacing: '0.05em' }}>AI THINKING</span>
          <div className="ai-dot-pulse">
            <span /><span /><span />
          </div>
        </div>
      ) : (
        <span style={{ whiteSpace: 'pre-wrap' }}>{summary}</span>
      )}
    </div>
  );
}

const CFG_LEGEND = [
  ['entry',     CFG_KIND_COLOR.entry],
  ['branch',    CFG_KIND_COLOR.branch],
  ['loop',      CFG_KIND_COLOR.loop],
  ['statement', CFG_KIND_COLOR.statement],
  ['return',    CFG_KIND_COLOR.return],
  ['exit',      CFG_KIND_COLOR.exit],
];

export default function DashboardView({ result, projectName, onReset }) {
  const cfgKeys = useMemo(() => Object.keys(result?.cfgs || {}), [result]);

  const [graphType,       setGraphType]       = useState('call_graph');
  const [selectedCfgFunc, setSelectedCfgFunc] = useState(() => cfgKeys[0] || '');
  const [searchTerm,      setSearchTerm]      = useState('');
  const [selectedNode,    setSelectedNode]    = useState(null);
  const [note,            setNote]            = useState('');
  const [noteSaved,       setNoteSaved]       = useState(false);
  const [codeContent,     setCodeContent]     = useState('');
  const [codeFile,        setCodeFile]        = useState('');
  const [codeLine,        setCodeLine]        = useState(null);
  const [aiSummary,       setAiSummary]       = useState('');
  const [aiLoading,       setAiLoading]       = useState(false);
  const cyRef = useRef(null);

  // Sync CFG selection & clear stale state when project result changes
  useEffect(() => {
    setSelectedCfgFunc(cfgKeys[0] || '');
    setSelectedNode(null);
    setCodeContent('');
    setCodeFile('');
    setCodeLine(null);
    setAiSummary('');
    setNote('');
  }, [result, cfgKeys]);

  // Fit graph on type/search/cfg change
  useEffect(() => {
    const cy = cyRef.current;
    if (cy) {
      cy.resize();
      cy.fit(undefined, 40);
    }
  }, [graphType, selectedCfgFunc, searchTerm]);

  const isCfg = graphType === 'cfg';
  const graph = isCfg
    ? (selectedCfgFunc ? result?.cfgs?.[selectedCfgFunc] : null)
    : result?.[graphType];

  const nodeCount = (graph?.nodes || []).length;
  const edgeCount = (graph?.edges || []).length;
  const st = result?.symbol_table;
  const stats = st ? {
    functions: Object.keys(st.functions || {}).length,
    classes:   Object.keys(st.classes   || {}).length,
    methods:   Object.values(st.classes  || {})
                     .reduce((a, c) => a + Object.keys(c.methods || {}).length, 0),
  } : null;

  // Collect active nodes for metadata lookup
  const allNodes = useMemo(() => [
    ...(result?.call_graph?.nodes || []),
    ...(result?.dep_graph?.nodes  || []),
    ...(isCfg && selectedCfgFunc ? (result?.cfgs?.[selectedCfgFunc]?.nodes || []) : []),
  ], [result, isCfg, selectedCfgFunc]);

  const handleNodeClick = useCallback(async (nodeId) => {
    if (!nodeId) {
      setSelectedNode(null);
      setCodeContent('');
      setCodeFile('');
      setCodeLine(null);
      setAiSummary('');
      setNote('');
      const cy = cyRef.current;
      if (cy) cy.elements().removeClass('highlighted faded');
      return;
    }

    setSelectedNode(nodeId);
    setNoteSaved(false);
    try {
      const savedNote = localStorage.getItem(`note:${projectName}:${nodeId}`) || '';
      setNote(savedNote);
    } catch {
      setNote('');
    }
    setAiSummary('');
    setAiLoading(false);

    // Sync CFG function dropdown if user clicked a callable node in call_graph
    if (!isCfg && result?.cfgs?.[nodeId]) {
      setSelectedCfgFunc(nodeId);
    }

    // Highlight neighborhood in graph
    const cy = cyRef.current;
    if (cy) {
      cy.elements().removeClass('highlighted faded');
      const node         = cy.$(`#${CSS.escape(nodeId)}`);
      const neighborhood = node.closedNeighborhood();
      neighborhood.addClass('highlighted');
      cy.elements().not(neighborhood).addClass('faded');
    }

    const nodeEl = allNodes.find((n) => n.data.id === nodeId);
    if (!nodeEl) return;

    let file = nodeEl.data.file;
    const line = nodeEl.data.line;
    const type = nodeEl.data.type || nodeEl.data.kind || 'function';

    // Handle internal file nodes in dependency graph
    if (!file && nodeEl.data.type === 'file' && !nodeEl.data.external) {
      file = nodeEl.data.id;
    }
    // Handle CFG nodes by resolving their parent function's file
    if (!file && isCfg && selectedCfgFunc) {
      file = findSymbolFile(st, selectedCfgFunc);
    }

    if (!file) return;

    setCodeFile(file);
    setCodeLine(line || null);

    try {
      const data = await fetchFileContent(projectName, file, result?.project_id);
      const fullCode = data.content || '';
      setCodeContent(fullCode);

      if (isCfg) {
        return; // CFG blocks jump directly to line without triggering redundant per-statement AI calls
      }

      const snippet  = extractSnippet(fullCode, line);
      const cacheKey = `ai:${projectName}:${nodeId}`;
      const cached   = sessionStorage.getItem(cacheKey);

      if (cached) {
        setAiSummary(cached);
      } else {
        setAiLoading(true);
        try {
          const aiData = await explainNode(nodeId, snippet, type);
          const summary = aiData.summary || aiData.explanation || '';
          setAiSummary(summary);
          if (summary) sessionStorage.setItem(cacheKey, summary);
        } catch {
          /* AI explanation is optional */
        } finally {
          setAiLoading(false);
        }
      }
    } catch (err) {
      console.error('File fetch error:', err);
      setCodeContent(`// Could not load file: ${file}\n// ${err.message}`);
    }
  }, [allNodes, isCfg, projectName, result, selectedCfgFunc, st]);

  const fitGraph = () => {
    const cy = cyRef.current;
    if (cy) cy.fit(undefined, 40);
  };

  const selectedNodeEl = selectedNode
    ? allNodes.find((n) => n.data.id === selectedNode)
    : null;

  const badgeColor = selectedNodeEl
    ? (isCfg
      ? (CFG_KIND_COLOR[selectedNodeEl.data.kind] || '#00e5ff')
      : (TYPE_COLOR[selectedNodeEl.data.type] || '#5a5a7a'))
    : '#5a5a7a';

  return (
    <div className="dashboard anim-fade-in">

      {/* ── Top bar ── */}
      <div className="dash-topbar">
        <div className="dash-topbar-left">
          <div className="dash-project-badge">
            <span>{projectName}</span>
          </div>
        </div>

        <div className="dash-graph-tabs">
          {[
            ['call_graph', 'Call Graph'],
            ['dep_graph',  'Dependencies'],
            ['cfg',        'Control Flow'],
          ].map(([key, label]) => (
            <button
              key={key}
              className={`dash-tab-btn${graphType === key ? ' active' : ''}`}
              onClick={() => { setGraphType(key); setSelectedNode(null); }}
            >
              {label}
            </button>
          ))}
        </div>

        {isCfg && cfgKeys.length > 0 && (
          <select
            className="cfg-func-select"
            value={selectedCfgFunc}
            onChange={(e) => {
              setSelectedCfgFunc(e.target.value);
              setSelectedNode(null);
            }}
            aria-label="Select function for Control Flow Graph"
          >
            {cfgKeys.map((fn) => (
              <option key={fn} value={fn}>
                {fn}
              </option>
            ))}
          </select>
        )}

        {/* Search */}
        <input
          className="graph-search"
          style={{ position: 'static', transform: 'none', width: 160 }}
          placeholder="Search nodes…"
          value={searchTerm}
          onChange={(e) => setSearchTerm(e.target.value)}
        />

        <div className="dash-stats">
          <span className="dash-stat-chip"><b>{nodeCount}</b> nodes</span>
          <span className="dash-stat-chip"><b>{edgeCount}</b> edges</span>
          {stats && <>
            <span className="dash-stat-chip"><b>{stats.functions}</b> fn</span>
            <span className="dash-stat-chip green"><b>{stats.classes}</b> cls</span>
            <span className="dash-stat-chip amber"><b>{stats.methods}</b> mth</span>
          </>}
        </div>

        <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
          <button
            className="dash-fit-btn"
            onClick={() => downloadResultsAsJson({ ...result, project_name: projectName })}
            title="Download analysis JSON"
          >
            Export JSON
          </button>
          <button className="dash-fit-btn" onClick={fitGraph} title="Fit graph to view">
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
              <path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"/>
            </svg>
            Fit
          </button>
          <button className="dash-reset-btn" onClick={onReset} title="Close project">
            ✕ Close
          </button>
        </div>
      </div>

      {/* ── Legend bar ── */}
      <div className="dash-legend">
        {isCfg ? (
          CFG_LEGEND.map(([kind, color]) => (
            <div key={kind} className="legend-item">
              <div className="legend-dot" style={{ background: color }} />
              <span>{kind}</span>
            </div>
          ))
        ) : (
          <>
            {Object.entries(TYPE_COLOR).map(([type, color]) => (
              <div key={type} className="legend-item">
                <div className="legend-dot" style={{ background: color }} />
                <span>{type}</span>
              </div>
            ))}
            <div className="legend-item" style={{ gap: 4 }}>
              <div className="legend-dot" style={{ background: 'transparent', border: '2px solid white', borderRadius: '50%' }} />
              <span>entry point</span>
            </div>
          </>
        )}
      </div>

      {/* ── Main split ── */}
      <div className="dash-split">

        {/* ── Graph panel (left 55%) ── */}
        <div className="graph-panel">
          <div className="panel-header">
            <div className="panel-title">
              <span className="panel-title-icon">⬡</span>
              Flow Architecture
            </div>
            <span className="panel-sub">
              {graphType === 'call_graph'
                ? 'call graph'
                : graphType === 'dep_graph'
                  ? 'dependency graph'
                  : `CFG • ${selectedCfgFunc || 'none'}`}
            </span>
          </div>
          <div className="cy-container" style={{ position: 'relative' }}>
            <GraphPanel
              result={result}
              graphType={graphType}
              selectedCfgFunc={selectedCfgFunc}
              searchTerm={searchTerm}
              onNodeClick={handleNodeClick}
              cyRef={cyRef}
            />
          </div>
        </div>

        {/* ── Right panel (code + inspector) ── */}
        <div className="right-panel">
          <div className="panel-header">
            <div className="panel-title">
              <span className="panel-title-icon">{'</>'}</span>
              What Is Inside?
            </div>
            {selectedNode && (
              <button
                style={{
                  background: 'transparent',
                  border: 'none',
                  color: 'var(--muted)',
                  cursor: 'pointer',
                  fontSize: 11,
                  fontFamily: 'var(--font-mono)',
                }}
                onClick={() => handleNodeClick(null)}
              >
                Clear
              </button>
            )}
          </div>

          {/* Node inspector */}
          {selectedNode && selectedNodeEl && (
            <div className="node-inspector">
              <div className="node-inspector-top">
                <span
                  className="node-type-badge"
                  style={{ background: badgeColor }}
                >
                  {(selectedNodeEl.data.type || selectedNodeEl.data.kind || 'node').toUpperCase()}
                </span>
                <span className="node-name">
                  {selectedNodeEl.data.label || selectedNode}
                </span>
              </div>
              {(selectedNodeEl.data.file || codeFile) && (
                <div className="node-meta">
                  📄 {selectedNodeEl.data.file || codeFile}
                  {selectedNodeEl.data.line ? ` : line ${selectedNodeEl.data.line}` : ''}
                </div>
              )}
              <AiSummary loading={aiLoading} summary={aiSummary} />
            </div>
          )}

          {/* Notes */}
          {selectedNode && (
            <div className="node-notes">
              <textarea
                className="note-textarea"
                value={note}
                onChange={(e) => {
                  setNote(e.target.value);
                  if (noteSaved) setNoteSaved(false);
                }}
                placeholder="Add notes about this node…"
              />
              <button
                className="note-save-btn"
                onClick={() => {
                  try {
                    const key = `note:${projectName}:${selectedNode}`;
                    localStorage.setItem(key, note);
                    setNoteSaved(true);
                    setTimeout(() => setNoteSaved(false), 1800);
                  } catch {}
                }}
              >
                {noteSaved ? 'Saved!' : 'Save'}
              </button>
            </div>
          )}

          {/* Code viewer */}
          <CodeViewer
            code={codeContent}
            filename={codeFile}
            targetLine={codeLine}
          />
        </div>
      </div>
    </div>
  );
}
