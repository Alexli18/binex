import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useSearchParams } from 'react-router-dom';
import { useNodesState, useEdgesState } from 'reactflow';
import { EditorToolbar, type EditorMode } from '@/components/editor/EditorToolbar';
import { EditorCanvas } from '@/components/editor/EditorCanvas';
import { EditorYaml } from '@/components/editor/EditorYaml';
import { EditorSidebar } from '@/components/editor/EditorSidebar';
import { WorkflowEditorProvider } from '@/components/editor/WorkflowEditorContext';
import { WorkflowSettingsPanel, type McpServerConfig } from '@/components/editor/WorkflowSettingsPanel';
import { useWorkflows, useWorkflow, useSaveWorkflow } from '../hooks/useWorkflows';
import { useStartRun } from '../hooks/useStartRun';
import { shouldAutoSelectFirstWorkflow } from '@/lib/editor-autoselect';
import { parseWorkflowYaml, type WorkflowNode, type WorkflowEdge } from '../lib/yaml-to-graph';
import { applyGraphToYaml, yamlToRfGraph, type WorkflowGraph } from '../lib/workflow-graph';
import { api } from '../lib/api';
import { toast } from 'sonner';
import { useKeyboardShortcuts } from '../hooks/useKeyboardShortcuts';
import { Input } from '@/components/ui/input';
import { ErrorState } from '@/components/layout/ErrorState';
import { LoadingState } from '@/components/layout/LoadingState';

// ---------------------------------------------------------------------------
// Main orchestrator
// ---------------------------------------------------------------------------

export default function WorkflowEditor() {
  const location = useLocation();
  const [searchParams] = useSearchParams();
  const initialContent = (location.state as { initialContent?: string } | null)?.initialContent;
  const fileParam = searchParams.get('file');
  const { data: workflows, isLoading: loadingList } = useWorkflows();
  const [selectedPath, setSelectedPath] = useState<string | null>(fileParam);
  const { data: workflowData, error: loadError } = useWorkflow(selectedPath);
  const saveMutation = useSaveWorkflow();
  const { begin: beginRun, isPending: isStarting, dialog: variablesDialog } = useStartRun({
    onError: (message) => toast.error(`Run failed: ${message}`),
  });

  // Seeded on the first render, not in an effect: the workflow list can
  // arrive before effects run, and the auto-select guard below reads this.
  const [content, setContent] = useState(initialContent ?? '');
  const [originalContent, setOriginalContent] = useState('');
  const [mode, setMode] = useState<EditorMode>('yaml');
  const [graphNodes, setGraphNodes] = useState<WorkflowNode[]>([]);
  const [graphEdges, setGraphEdges] = useState<WorkflowEdge[]>([]);
  const [parseError, setParseError] = useState<string | null>(null);
  const [graphError, setGraphError] = useState<string | null>(null);
  const [showSaveAs, setShowSaveAs] = useState(false);
  const [filesOpen, setFilesOpen] = useState(false);
  const [fileFilter, setFileFilter] = useState('');
  const [mcpServers, setMcpServers] = useState<Record<string, McpServerConfig>>({});
  const [schedule, setSchedule] = useState('');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const syncDebounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const [rfNodes, setRfNodes, onRfNodesChange] = useNodesState([]);
  const [rfEdges, setRfEdges, onRfEdgesChange] = useEdgesState([]);

  const isDirty = content !== originalContent;

  // Read by timers and by the loading effect, which must see the latest values
  // without re-running when they change.
  const latest = useRef({ content, originalContent, mode, rfNodes, rfEdges, mcpServers, schedule });
  latest.current = { content, originalContent, mode, rfNodes, rfEdges, mcpServers, schedule };
  // The text the graph was built from; visual edits are patched into it.
  const baseRef = useRef('');
  const loadedPathRef = useRef<string | null>(null);
  // The same for rendering: until the file is here there is nothing to edit or save.
  const [loadedPath, setLoadedPath] = useState<string | null>(null);
  const markLoaded = useCallback((path: string | null) => {
    loadedPathRef.current = path;
    setLoadedPath(path);
  }, []);
  const isLoaded = selectedPath === null || loadedPath === selectedPath;
  // Remounts the canvas with a new graph: nodes keep their form state by id.
  const [graphVersion, setGraphVersion] = useState(0);

  const showGraph = useCallback((text: string, graph: WorkflowGraph) => {
    if (syncDebounceRef.current) clearTimeout(syncDebounceRef.current);
    syncDebounceRef.current = null;
    baseRef.current = text;
    setRfNodes(graph.nodes);
    setRfEdges(graph.edges);
    setMcpServers(graph.mcpServers as Record<string, McpServerConfig>);
    setSchedule(graph.schedule);
    setGraphVersion((v) => v + 1);
  }, [setRfNodes, setRfEdges]);

  const filteredFiles = useMemo(() => {
    const list = workflows ?? [];
    if (!fileFilter) return list;
    const q = fileFilter.toLowerCase();
    return list.filter((f) => f.toLowerCase().includes(q));
  }, [workflows, fileFilter]);

  // Load file content when workflow data arrives or selected path changes
  useEffect(() => {
    if (workflowData?.content == null) return;
    const fetched = workflowData.content;
    const samePath = loadedPathRef.current === selectedPath;
    markLoaded(selectedPath);
    // A refetch of what we loaded or saved must not discard edits made since.
    if (samePath && fetched === latest.current.originalContent) return;
    setOriginalContent(fetched);
    if (fetched === latest.current.content) return;
    setContent(fetched);
    try {
      showGraph(fetched, yamlToRfGraph(fetched));
    } catch {
      // The parse error is shown by the debounced effect; there is no graph to edit.
      setMode('yaml');
    }
  }, [workflowData, selectedPath, showGraph, markLoaded]);

  // Sync selectedPath with URL query param whenever it changes
  // Also clear stale content so old file data is never shown
  useEffect(() => {
    if (fileParam) {
      setSelectedPath((prev) => {
        if (prev !== fileParam) {
          setContent('');
          setOriginalContent('');
        }
        return fileParam;
      });
    }
  }, [fileParam]);

  // Auto-select first workflow when the editor has nothing to show
  useEffect(() => {
    if (shouldAutoSelectFirstWorkflow({ fileParam, selectedPath, content, workflows })) {
      setSelectedPath(workflows![0]);
    }
  }, [workflows, selectedPath, fileParam, content]);

  // Accept initialContent from Scaffold page
  useEffect(() => {
    if (initialContent) {
      setContent(initialContent);
      setOriginalContent('');
      setSelectedPath(null);
      window.history.replaceState({}, document.title);
    }
  }, [initialContent]);

  // Debounced YAML -> DAG preview
  useEffect(() => {
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => {
      if (!content.trim()) {
        setGraphNodes([]);
        setGraphEdges([]);
        setParseError(null);
        return;
      }
      try {
        const { nodes, edges } = parseWorkflowYaml(content);
        setGraphNodes(nodes);
        setGraphEdges(edges);
        setParseError(null);
      } catch (err) {
        setParseError(err instanceof Error ? err.message : String(err));
      }
    }, 500);
    return () => { if (debounceRef.current) clearTimeout(debounceRef.current); };
  }, [content]);

  // beforeunload
  useEffect(() => {
    const handler = (e: BeforeUnloadEvent) => { if (isDirty) e.preventDefault(); };
    window.addEventListener('beforeunload', handler);
    return () => window.removeEventListener('beforeunload', handler);
  }, [isDirty]);

  /** The text with visual edits applied, or null (and a message) if they cannot be. */
  const flushVisual = useCallback((): string | null => {
    if (syncDebounceRef.current) clearTimeout(syncDebounceRef.current);
    syncDebounceRef.current = null;
    const now = latest.current;
    if (now.mode !== 'visual') return now.content;
    try {
      const text = applyGraphToYaml(baseRef.current, {
        nodes: now.rfNodes, edges: now.rfEdges, mcpServers: now.mcpServers, schedule: now.schedule,
      });
      setContent(text);
      setGraphError(null);
      return text;
    } catch (err) {
      setGraphError(err instanceof Error ? err.message : String(err));
      return null;
    }
  }, []);

  // Sync visual -> YAML
  const syncVisualToYaml = useCallback(() => {
    if (syncDebounceRef.current) clearTimeout(syncDebounceRef.current);
    syncDebounceRef.current = setTimeout(flushVisual, 500);
  }, [flushVisual]);

  useEffect(() => () => { if (syncDebounceRef.current) clearTimeout(syncDebounceRef.current); }, []);

  useEffect(() => {
    window.addEventListener('binex:node-data-change', syncVisualToYaml);
    return () => window.removeEventListener('binex:node-data-change', syncVisualToYaml);
  }, [syncVisualToYaml]);

  const switchToVisual = useCallback(() => {
    if (latest.current.mode === 'visual') return;
    try {
      showGraph(content, yamlToRfGraph(content));
      setParseError(null);
      setGraphError(null);
      setMode('visual');
    } catch (err) {
      setParseError(err instanceof Error ? err.message : String(err));
    }
  }, [content, showGraph]);

  const switchToYaml = useCallback(() => {
    if (flushVisual() !== null) setMode('yaml');
  }, [flushVisual]);

  const openSettings = useCallback(() => {
    if (mode === 'yaml') {
      try {
        const graph = yamlToRfGraph(content);
        setMcpServers(graph.mcpServers as Record<string, McpServerConfig>);
        setSchedule(graph.schedule);
      } catch {
        toast.error('Fix the YAML before changing workflow settings');
        return;
      }
    }
    setSettingsOpen(true);
  }, [mode, content]);

  const changeSettings = useCallback((change: Partial<Pick<WorkflowGraph, 'mcpServers' | 'schedule'>>) => {
    if (change.mcpServers) setMcpServers(change.mcpServers as Record<string, McpServerConfig>);
    if (change.schedule !== undefined) setSchedule(change.schedule);
    if (mode === 'visual') {
      syncVisualToYaml();
      return;
    }
    try {
      setContent(applyGraphToYaml(content, { ...yamlToRfGraph(content), ...change }));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : String(err));
    }
  }, [mode, content, syncVisualToYaml]);

  const handleSave = useCallback(() => {
    if (!selectedPath) return;
    if (!isLoaded) {
      toast.error(`Not saved: ${selectedPath} is not loaded`);
      return;
    }
    const content = flushVisual();
    if (content === null) return;
    saveMutation.mutate(
      { path: selectedPath, content },
      {
        onSuccess: () => { setOriginalContent(content); toast.success('Workflow saved'); },
        onError: (err) => toast.error(`Not saved: ${err.message}`),
      },
    );
  }, [selectedPath, isLoaded, flushVisual, saveMutation]);

  const handleSaveAs = useCallback(
    (path: string) => {
      const content = flushVisual();
      if (content === null) return;
      saveMutation.mutate(
        { path, content },
        {
          onSuccess: () => {
            markLoaded(path);
            setSelectedPath(path);
            setOriginalContent(content);
            setShowSaveAs(false);
            toast.success('Workflow saved');
          },
          onError: (err) => toast.error(`Not saved: ${err.message}`),
        },
      );
    },
    [flushVisual, saveMutation, markLoaded],
  );

  const handleRun = useCallback(async () => {
    if (!isLoaded) {
      toast.error(`Not started: ${selectedPath} is not loaded`);
      return;
    }
    const notSaved = (err: unknown) =>
      toast.error(`Not started, the workflow could not be saved: ${err instanceof Error ? err.message : err}`);
    const content = flushVisual();
    if (content === null) return;
    let pathToRun = selectedPath;
    if (!pathToRun) {
      const tempPath = `_temp_workflow_${Date.now()}.yaml`;
      try {
        await api.put(`/workflows/${tempPath}`, { content });
        pathToRun = tempPath;
        markLoaded(tempPath);
        setSelectedPath(tempPath);
        setOriginalContent(content);
      } catch (err) { notSaved(err); return; }
    } else if (content !== originalContent) {
      try {
        await api.put(`/workflows/${pathToRun}`, { content });
        setOriginalContent(content);
      } catch (err) { notSaved(err); return; }
    }
    beginRun({ workflowPath: pathToRun, title: `Run ${pathToRun}` });
  }, [selectedPath, isLoaded, flushVisual, originalContent, beginRun, markLoaded]);

  // Keyboard shortcuts: Cmd+S to save, Cmd+Enter to run, Cmd+O to open files
  useKeyboardShortcuts(useMemo(() => [
    { key: 's', meta: true, handler: () => { if (selectedPath) { handleSave(); } else { setShowSaveAs(true); } } },
    { key: 'Enter', meta: true, handler: () => { handleRun(); } },
    { key: 'o', meta: true, handler: () => { setFilesOpen((v) => !v); } },
  ], [handleSave, handleRun, selectedPath]));

  // Escape to close file browser
  const filePanelRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!filesOpen) return;
    const handler = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        setFilesOpen(false);
      }
    };
    document.addEventListener('keydown', handler);
    return () => document.removeEventListener('keydown', handler);
  }, [filesOpen]);

  // Focus trap: keep focus inside file browser panel when open
  useEffect(() => {
    if (!filesOpen || !filePanelRef.current) return;
    const panel = filePanelRef.current;
    const focusable = panel.querySelectorAll<HTMLElement>(
      'button, input, [tabindex]:not([tabindex="-1"])',
    );
    if (focusable.length === 0) return;

    const handleTab = (e: KeyboardEvent) => {
      if (e.key !== 'Tab') return;
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    };
    panel.addEventListener('keydown', handleTab);
    return () => panel.removeEventListener('keydown', handleTab);
  }, [filesOpen]);

  const handleEditorChange = useCallback((value: string | undefined) => {
    setContent(value ?? '');
  }, []);

  return (
    <div className="flex flex-col h-screen">
      <EditorToolbar
        selectedPath={selectedPath}
        isDirty={isDirty}
        mode={mode}
        isSaving={saveMutation.isPending}
        isRunning={isStarting}
        hasContent={!!content.trim()}
        onOpenFiles={() => setFilesOpen(true)}
        onSwitchToVisual={switchToVisual}
        onSwitchToYaml={switchToYaml}
        onSave={() => (selectedPath ? handleSave() : setShowSaveAs(true))}
        onRun={handleRun}
        onOpenSettings={openSettings}
      />

      <WorkflowEditorProvider value={{ mcpServerNames: Object.keys(mcpServers) }}>
      <div className="flex flex-1 min-h-0">
        {!isLoaded ? (
          <div className="flex-1 min-w-0 p-6">
            {loadError
              ? <ErrorState title={`Could not open ${selectedPath}`} message={loadError.message} />
              : <LoadingState message="Loading workflow..." />}
          </div>
        ) : mode === 'visual' ? (
          <EditorCanvas
            key={graphVersion}
            rfNodes={rfNodes}
            rfEdges={rfEdges}
            setRfNodes={setRfNodes}
            setRfEdges={setRfEdges}
            onRfNodesChange={onRfNodesChange}
            onRfEdgesChange={onRfEdgesChange}
            onGraphChange={syncVisualToYaml}
          />
        ) : (
          <EditorYaml
            content={content}
            selectedPath={selectedPath}
            onContentChange={handleEditorChange}
          />
        )}
      </div>

      </WorkflowEditorProvider>

      {/* Workflow Settings Panel */}
      <WorkflowSettingsPanel
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        mcpServers={mcpServers}
        onMcpServersChange={(servers) => changeSettings({ mcpServers: servers as Record<string, unknown> })}
        schedule={schedule}
        onScheduleChange={(cron) => changeSettings({ schedule: cron })}
      />

      {/* Status bar */}
      <div style={{ display: "flex", alignItems: "center", gap: 16, padding: "4px 16px", background: "#131315", borderTop: "1px solid #252528", fontSize: 10, color: "#4a4a52" }}>
        {graphError ? (
          <span role="alert" style={{ color: "#ef4444" }}>Not applied to YAML: {graphError}</span>
        ) : parseError ? (
          <span style={{ color: "#ef4444" }}>Parse error: {parseError}</span>
        ) : content.trim() ? (
          <span style={{ color: "#e8a020" }}>YAML valid</span>
        ) : null}
        {graphNodes.length > 0 && (
          <span>Nodes: {graphNodes.length}</span>
        )}
        {graphEdges.length > 0 && (
          <span>Edges: {graphEdges.length}</span>
        )}
      </div>

      {/* Slide-out file browser */}
      {filesOpen && (
        <>
          {/* Backdrop */}
          <div
            className="fixed inset-0 bg-black/60 z-40 transition-opacity"
            onClick={() => setFilesOpen(false)}
          />
          {/* Panel */}
          <div
            ref={filePanelRef}
            role="dialog"
            aria-label="Open workflow file"
            className="fixed left-12 top-0 bottom-0 w-72 bg-slate-900 border-r border-slate-700 z-50 shadow-xl animate-slide-in-right overflow-y-auto"
          >
            <div className="flex items-center justify-between px-4 py-3 border-b border-slate-700/50">
              <span className="text-sm font-semibold text-slate-200">Open Workflow</span>
              <button
                onClick={() => {
                  setSelectedPath(null);
                  setContent('');
                  setOriginalContent('');
                  markLoaded(null);
                  showGraph('', yamlToRfGraph(''));
                  setGraphError(null);
                  setMode('visual');
                  setFilesOpen(false);
                }}
                className="text-xs px-2 py-1 rounded bg-blue-600 text-white hover:bg-blue-500 transition-colors"
              >
                + New
              </button>
            </div>
            {/* Search */}
            <div className="px-3 py-2">
              <Input
                type="text"
                placeholder="Filter workflows..."
                className="h-8"
                onChange={(e) => setFileFilter(e.target.value)}
                autoFocus
              />
            </div>
            {/* File list */}
            {loadingList ? (
              <div className="px-4 py-3 text-sm text-slate-500">Loading...</div>
            ) : filteredFiles.length === 0 ? (
              <div className="px-4 py-3 text-sm text-slate-500">No files found</div>
            ) : (
              filteredFiles.map((f) => (
                <button
                  key={f}
                  onClick={() => {
                    setFilesOpen(false);
                    if (f === selectedPath) return;
                    markLoaded(null);
                    setSelectedPath(f);
                    setContent('');
                    setOriginalContent('');
                    showGraph('', yamlToRfGraph(''));
                    setGraphError(null);
                  }}
                  className={`w-full text-left px-4 py-2.5 text-sm transition-colors ${
                    f === selectedPath
                      ? 'bg-blue-600/20 text-blue-400 font-medium'
                      : 'text-slate-400 hover:bg-slate-800 hover:text-slate-200'
                  }`}
                  title={f}
                >
                  {f}
                </button>
              ))
            )}
          </div>
        </>
      )}

      <EditorSidebar
        showCost={false}
        hasContent={!!content.trim()}
        yamlContent={content}
        showSaveAs={showSaveAs}
        isSaving={saveMutation.isPending}
        onSaveAs={handleSaveAs}
        onCloseSaveAs={() => setShowSaveAs(false)}
      />
      {variablesDialog}
    </div>
  );
}
