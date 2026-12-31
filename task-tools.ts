// Copyright 2026 Google LLC
//
// Licensed under the Apache License, Version 2.0 (the "License");
// you may not use this file except in compliance with the License.
// You may obtain a copy of the License at
//
//     http://www.apache.org/licenses/LICENSE-2.0
//
// Unless required by applicable law or agreed to in writing, software
// distributed under the License is distributed on an "AS IS" BASIS,
// WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
// See the License for the specific language governing permissions and
// limitations under the License.

/**
 * Routes pi's read, write, edit, and bash tools to the task container through
 * the taskbridge Relay (TASK_RELAY_URL). The tools resolve relative paths and
 * run commands in the task's working directory (TASK_WORKDIR).
 */
import {
  type ExtensionAPI,
  createBashToolDefinition,
  createEditToolDefinition,
  createReadToolDefinition,
  createWriteToolDefinition,
} from '@earendil-works/pi-coding-agent';
import { readFileSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import http from 'node:http';
import { tmpdir } from 'node:os';
import path from 'node:path';

const RELAY = process.env.TASK_RELAY_URL ?? '';
const WORKDIR = process.env.TASK_WORKDIR ?? '/';

// These paths are fixed for the life of Pi. The policy CONTENT is not.
const CONTROL_FILE = process.env.AGENT_CONTROL_FILE ?? '';
const TASK_SCRATCH = process.env.AGENT_TASK_SCRATCH_DIR ?? '';
// Supervisor mode is fixed for this independent Pi subprocess.
// Python supplies a list of fingerprint-checked snapshot file paths.
const SUPERVISOR_FLAG = process.env.AGENT_SUPERVISOR_READ_ONLY ?? '';
const SUPERVISOR_EVIDENCE_JSON = process.env.AGENT_SUPERVISOR_EVIDENCE_PATHS ?? '';

const MAX_EXEC_SEC = 600;
const EXEC_SAFETY_BUFFER_SEC = 5;
const IMAGES: Record<string, string> = {
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
  '.gif': 'image/gif', '.webp': 'image/webp',
};
const MANAGED = new Set([
  'project_state.json', 'project_state.checkpoint.json', 'plan.json',
  'verification.json', 'file_inventory.json', 'capabilities.json',
  'state_manager.py', 'plan_manager.py', 'verifier.py', 'preprocessor.py',
]);

export interface ControlPolicy {
  version: 1;
  stage: string;
  allowed_tools: string[];
  deadline_ms: number;
  verified_state_hash: string | null;
}

/**
 * Read the atomic policy written by PiRunner. Never use the task relay to
 * access this file, and never fall back to permissive behavior if it is absent.
 */
export function readControlPolicy(): ControlPolicy {
  let raw: unknown;
  try {
    if (!path.isAbsolute(CONTROL_FILE)) throw new Error('missing policy path');
    raw = JSON.parse(readFileSync(CONTROL_FILE, 'utf8'));
  } catch {
    throw new Error('Controller policy unavailable; tools are locked');
  }
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) {
    throw new Error('Invalid controller policy; tools are locked');
  }
  const p = raw as Record<string, unknown>;
  if (
    p.version !== 1 ||
    typeof p.stage !== 'string' || !p.stage.trim() ||
    !Array.isArray(p.allowed_tools) ||
    !p.allowed_tools.every(n => typeof n === 'string' && n.trim().length > 0) ||
    typeof p.deadline_ms !== 'number' ||
    !Number.isSafeInteger(p.deadline_ms) || p.deadline_ms < 0 ||
    !(p.verified_state_hash === null ||
      (typeof p.verified_state_hash === 'string' &&
       /^[0-9a-f]{64}$/.test(p.verified_state_hash)))
  ) {
    throw new Error('Invalid controller policy; tools are locked');
  }
  return {
    version: 1,
    stage: p.stage,
    allowed_tools: p.allowed_tools as string[],
    deadline_ms: p.deadline_ms,
    verified_state_hash: p.verified_state_hash as string | null,
  };
}

export function remainingMs(policy: ControlPolicy = readControlPolicy()): number {
  if (policy.stage === 'idle' || policy.deadline_ms === 0) return 0;
  return Math.max(0, policy.deadline_ms - Date.now());
}

export function requireTool(name: string): ControlPolicy {
  const policy = readControlPolicy();
  if (remainingMs(policy) <= 0) {
    throw new Error('No active stage or stage deadline reached; tools are locked');
  }
  if (isSupervisorRestricted(policy)) {
    if (name !== 'read') throw new Error('Supervisor has read-only access to approved extracted evidence');
    readSupervisorAllowlist();
  }
  if (!policy.allowed_tools.includes(name)) {
    throw new Error('Tool not authorized for the current stage; wait for the controller');
  }
  return policy;
}

function scratchRoot(): string | null {
  if (!path.posix.isAbsolute(TASK_SCRATCH)) return null;
  const root = path.posix.resolve(TASK_SCRATCH);
  // Reject broad or accidentally misconfigured scratch roots.
  if (root === '/' || root === '/tmp' || root === path.posix.resolve(WORKDIR)) return null;
  return root;
}

function within(p: string, root: string): boolean {
  return p === root || p.startsWith(root + '/');
}

/**
 * Fail closed if a supervisor stage is started without its separate
 * read-only policy, or a supervisor process is given another assignment.
 */
export function isSupervisorRestricted(policy: ControlPolicy): boolean {
  if (SUPERVISOR_FLAG !== '' && SUPERVISOR_FLAG !== '0' && SUPERVISOR_FLAG !== '1') {
    throw new Error('Invalid supervisor mode; tools are locked');
  }
  const enabled = SUPERVISOR_FLAG === '1';
  if (enabled !== (policy.stage === 'supervisor_review')) {
    throw new Error('Supervisor mode and active stage do not match; tools are locked');
  }
  return enabled;
}

/** Exact approved snapshot paths. Reject missing/malformed policy. */
export function readSupervisorAllowlist(): Set<string> {
  if (SUPERVISOR_FLAG !== '1') {
    throw new Error('Supervisor evidence policy not active');
  }
  const root = scratchRoot();
  if (!root || path.posix.basename(root) !== 'supervisor') {
    throw new Error('Invalid supervisor evidence root; tools are locked');
  }
  let raw: unknown;
  try {
    raw = JSON.parse(SUPERVISOR_EVIDENCE_JSON);
  } catch {
    throw new Error('Supervisor evidence allowlist unavailable; tools are locked');
  }
  if (!Array.isArray(raw) || raw.length < 1 || raw.length > 24) {
    throw new Error('Invalid supervisor evidence allowlist; tools are locked');
  }
  const result = new Set<string>();
  for (const p of raw) {
    if (typeof p !== 'string' || !path.posix.isAbsolute(p) ||
        p.startsWith('//') || p.includes('\0') ||
        path.posix.normalize(p) !== p || !within(p, root)) {
      throw new Error('Invalid approved evidence path; tools are locked');
    }
    const parts = path.posix.relative(root, p).split('/');
    if (parts.length !== 2 || !/^review-[0-9a-f]{32}$/.test(parts[0]) ||
        !/^E[0-9]{4,}\.[a-z0-9]{1,12}$/.test(parts[1])) {
      throw new Error('Approved evidence must be a controller snapshot file');
    }
    result.add(p);
  }
  if (result.size !== raw.length) {
    throw new Error('Duplicate supervisor evidence path; tools are locked');
  }
  return result;
}

/** No original source, worker state, scratch search, or local temp reads. */
export function assertSupervisorReadable(p: string, policy: ControlPolicy = readControlPolicy()): void {
  if (!isSupervisorRestricted(policy)) return;
  if (!readSupervisorAllowlist().has(p)) {
    throw new Error('Supervisor may read only the exact approved extracted evidence paths');
  }
}

/**
 * Preserve the previous guard for controller-owned working files.
 * Check the explicit scratch root as well as the legacy scratch layout.
 * This is a lexical path guard; it cannot resolve remote symlinks.
 */
export function assertWritable(p: string): void {
  const resolved = path.posix.resolve(WORKDIR, p);
  const root = scratchRoot();
  const parts = resolved.split('/');
  const scratchIndex = parts.findIndex((part, i) =>
    i > 0 && parts[i - 1] === 'tmp' && /^ple-agent-[0-9a-f]+$/.test(part));
  const relativeParts = root && within(resolved, root)
    ? path.posix.relative(root, resolved).split('/')
    : scratchIndex >= 0 ? parts.slice(scratchIndex + 1) : null;
  if (relativeParts !== null &&
      (MANAGED.has(path.posix.basename(resolved)) || relativeParts.includes('extracted_data'))) {
    throw new Error('Controller-managed file is read-only. Write a proposal instead.');
  }
}

/** Before execution authorization, direct writes are restricted to scratch. */
export function assertStageWritable(
  p: string, policy: ControlPolicy = readControlPolicy(),
): void {
  if (isSupervisorRestricted(policy)) {
    throw new Error('Supervisor cannot write or edit any file');
  }
  if (remainingMs(policy) <= 1000) {
    throw new Error('Insufficient stage time to start a write');
  }
  assertWritable(p);
  if (policy.verified_state_hash === null) {
    const root = scratchRoot();
    const resolved = path.posix.resolve(WORKDIR, p);
    if (!root || resolved === root || !within(resolved, root)) {
      throw new Error('Before execution authorization, direct writes must stay in the assigned scratch directory');
    }
  }
}

interface RelayResponse {
  ok?: boolean;
  error?: string;
  truncated?: boolean;
  size?: number;
  content_b64?: string;
  output?: string;
  timed_out?: boolean;
  exit_code: number;
}

function relay(route: string, body: object): Promise<RelayResponse> {
  const policy = readControlPolicy();
  const remaining = remainingMs(policy);
  if (remaining <= 0) return Promise.reject(new Error('No active stage or stage deadline reached'));
  if (isSupervisorRestricted(policy)) {
    // Defense in depth: even if a future tool reaches relay directly, the
    // supervisor cannot submit an exec or write request.
    requireTool('read');
    if (route !== 'read_file') throw new Error('Supervisor relay is read-only');
    const requested = (body as Record<string, unknown>).path;
    if (typeof requested !== 'string') throw new Error('Invalid supervisor evidence read');
    assertSupervisorReadable(requested, policy);
  }
  const url = new URL(`${RELAY}/${route}`);
  const data = Buffer.from(JSON.stringify(body));

  return new Promise((resolve, reject) => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const finish = () => {
      if (timer !== undefined) clearTimeout(timer);
    };
    const fail = (error: unknown) => {
      finish();
      reject(error);
    };
    const req = http.request({
      hostname: url.hostname,
      port: url.port,
      path: url.pathname,
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Content-Length': data.length },
    }, (res) => {
      const chunks: Buffer[] = [];
      res.on('data', chunk => chunks.push(chunk));
      res.on('error', fail);
      res.on('aborted', () => fail(new Error('Relay response interrupted')));
      res.on('end', () => {
        finish();
        try {
          const out = JSON.parse(Buffer.concat(chunks).toString() || '{}') as RelayResponse;
          if (res.statusCode !== 200) {
            reject(new Error(out.error ?? `relay answered ${res.statusCode}`));
          } else if (out.ok === false) {
            reject(new Error(out.error));
          } else {
            resolve(out);
          }
        } catch (err) {
          reject(err);
        }
      });
    });
    req.on('error', fail);
    req.on('close', finish);
    // Total request deadline, not a socket-inactivity timeout.
    timer = setTimeout(
      () => req.destroy(new Error('Stage deadline reached while waiting for relay')),
      Math.min(Math.max(1, Math.floor(remaining)), 2_147_483_647),
    );
    req.end(data);
  });
}

function quote(s: string): string {
  return "'" + s.replace(/'/g, "'\\''") + "'";
}

export function inTask(tool: any, workdir: string): any {
  return {
    ...tool,
    execute: (id: string, params: unknown, signal: unknown, onUpdate: unknown, ctx: any) => {
      // Defense in depth in addition to the global tool_call hook.
      requireTool(tool.name);
      return tool.execute(id, params, signal, onUpdate,
        ctx && Object.create(ctx, { cwd: { value: workdir } }));
    },
  };
}

export function execLimit(timeout: unknown, max: number): number {
  const seconds = typeof timeout === 'string' && timeout.trim() !== '' ? Number(timeout) : timeout;
  const usable = typeof seconds === 'number' && Number.isFinite(seconds) && seconds > 0;
  return usable ? Math.max(1, Math.ceil(Math.min(seconds, max))) : max;
}

export function stageExecLimit(timeout: unknown): number {
  // Recalculate from the current policy, not from the process startup time.
  const available = Math.floor(remainingMs() / 1000) - EXEC_SAFETY_BUFFER_SEC;
  if (available < 1) throw new Error('Insufficient stage time for remote execution');
  return execLimit(timeout, Math.min(MAX_EXEC_SEC, available));
}

export function execOutput(output: string, truncated: boolean): string {
  return truncated
    ? output + '\n[the output was over 100 KB, so its middle was cut; write it to a file and read that in parts]\n'
    : output;
}

export function isLocalTemp(p: string, tmp: string): boolean {
  return path.dirname(p) === tmp && /^pi-[a-z]+-[0-9a-f]{16}\.log$/.test(path.basename(p));
}

export default function registerTaskTools(pi: ExtensionAPI) {
  const readOp = async (p: string) => {
    const policy = readControlPolicy();
    if (remainingMs(policy) <= 0) throw new Error('Stage deadline reached');
    const restricted = isSupervisorRestricted(policy);
    if (restricted) {
      requireTool('read');
      assertSupervisorReadable(p, policy);
    } else if (isLocalTemp(p, tmpdir())) {
      return readFile(p);
    }
    const r = await relay('read_file', { path: p });
    if (r.truncated) {
      if (restricted) {
        throw new Error('Approved evidence exceeds read limit; report insufficient evidence');
      }
      throw new Error(`${p} is ${r.size} bytes, over the 10 MB a read returns; use bash on it`);
    }
    return Buffer.from(r.content_b64 ?? '', 'base64');
  };

  const writeOp = async (p: string, content: string) => {
    // Recheck immediately before mutation, including when edit writes back.
    assertStageWritable(p);
    await relay('write_file', {
      path: p,
      content_b64: Buffer.from(content).toString('base64'),
    });
  };

  const access = async () => {};
  const register = (tool: any) => pi.registerTool(inTask(tool, WORKDIR));

  register(createReadToolDefinition(WORKDIR, {
    operations: {
      readFile: readOp,
      access,
      detectImageMimeType: async p => IMAGES[path.extname(p).toLowerCase()] ?? null,
    },
  }));
  register(createWriteToolDefinition(WORKDIR, {
    operations: { writeFile: writeOp, mkdir: async () => {} },
  }));
  register(createEditToolDefinition(WORKDIR, {
    operations: { readFile: readOp, writeFile: writeOp, access },
  }));
  register(createBashToolDefinition(WORKDIR, {
    operations: {
      exec: async (command, cwd, { onData, signal, timeout }) => {
        requireTool('bash');
        if (signal?.aborted) throw new Error('aborted');
        const limit = stageExecLimit(timeout);

        // The remote side cannot cancel running execs. Once sent, wait for
        // its reply/deadline rather than immediately declaring it finished
        // on an abort. Python retires an uncertain RPC session on timeout.
        const r = await relay('exec', {
          command: `cd ${quote(cwd)} || exit 1\n${command}`,
          timeout_sec: limit,
        });
        if (signal?.aborted) throw new Error('aborted');
        const output = execOutput(r.output ?? '', Boolean(r.truncated));
        if (output) onData(Buffer.from(output));
        if (r.timed_out) throw new Error(`timeout:${limit}`);
        return { exitCode: r.exit_code };
      },
    },
  }));

  // Enforce EVERY tool call, including tools not registered by this extension.
  // Pi's API calls this hook for nested tool invocations as well.
  pi.on('tool_call', async event => {
    try {
      requireTool(event.toolName);
    } catch (error) {
      return {
        block: true,
        reason: error instanceof Error ? error.message : 'Controller denied tool call',
      };
    }
  });

  // Reduce invalid tool selection: declare only the tools selected by Python.
  // This is a usability optimization; the per-call hook is the actual guard.
  pi.on('before_agent_start', event => {
    event.systemPromptOptions.cwd = WORKDIR;
    let next: string[] = [];
    try {
      const policy = readControlPolicy();
      if (remainingMs(policy) > 0) {
        const registered = new Set(pi.getAllTools().map(t => t.name));
        next = [...new Set(policy.allowed_tools)].filter(n => {
          if (!registered.has(n)) return false;
          try {
            requireTool(n);
            return true;
          } catch {
            return false;
          }
        });
      }
    } catch {
      // Malformed/missing policy: leave the model with no declared tools.
    }
    const active = pi.getActiveTools();
    if (active.length !== next.length || active.some(n => !next.includes(n))) {
      pi.setActiveTools(next);
    }
  });
}
