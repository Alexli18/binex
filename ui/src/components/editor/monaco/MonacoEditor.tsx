/**
 * Monaco from our own build: the editor core and YAML highlighting (#242).
 *
 * Without `loader.config` @monaco-editor/react downloads Monaco from a CDN.
 * Import this module lazily, it is bigger than the rest of the UI.
 */
import Editor, { loader } from '@monaco-editor/react';
import * as monaco from 'monaco-editor/editor/editor.api.js';
import EditorWorker from 'monaco-editor/editor/editor.worker.js?worker';
import 'monaco-editor/features/register.all.js';
import 'monaco-editor/languages/definitions/yaml/register.js';

self.MonacoEnvironment = { getWorker: () => new EditorWorker() };
loader.config({ monaco });
// The CDN build set this global, and the browser tests read it. Monaco's own
// `globalAPI` option is no use here: it is read before this module runs.
Object.assign(window, { monaco });

export default Editor;
