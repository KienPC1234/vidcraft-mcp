#!/usr/bin/env node
/**
 * VIDCraft optional Remotion worker.
 *
 * Fixed-argv Node process. The Python adapter writes a JSON request file and
 * passes request/response paths as argv[2]/argv[3]. This worker never runs
 * package scripts, never installs packages and never downloads a browser.
 * Every filesystem path in the request is validated against an allowed root
 * supplied by the adapter before Node or Chromium touches it.
 *
 * Actions: status | bundle | inspect | still | frames | media | preview
 */
import fs from 'node:fs';
import fsp from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {createHash, randomUUID} from 'node:crypto';
import {spawnSync} from 'node:child_process';
import readline from 'node:readline';
import {
  openBrowser,
  renderFrames,
  renderMedia,
  renderStill,
  selectComposition,
} from '@remotion/renderer';

const INTEGRATION_ROOT = path.dirname(fileURLToPath(import.meta.url));
const COMPONENTS_ENTRY = path.join(INTEGRATION_ROOT, 'src', 'components', 'index.ts');
const PLAYER_APP_ENTRY = path.join(INTEGRATION_ROOT, 'src', 'preview', 'PreviewApp.tsx');
const PLAYER_CSS = path.join(INTEGRATION_ROOT, 'src', 'preview', 'preview.css');
const BUNDLE_MARKER = '.vidcraft-bundle.json';
const WORKER_VERSION = 'remotion-worker/2';
const COMPONENTS_DIR = path.join(INTEGRATION_ROOT, 'src', 'components');

const componentRuntimeHash = () => {
  const digest = createHash('sha256');
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, {withFileTypes: true}).sort((a, b) => a.name.localeCompare(b.name))) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(full);
      } else if (entry.isFile()) {
        digest.update(path.relative(INTEGRATION_ROOT, full));
        digest.update('\0');
        digest.update(fs.readFileSync(full));
        digest.update('\0');
      }
    }
  };
  try {
    walk(COMPONENTS_DIR);
    for (const file of ['worker.mjs', 'package.json']) {
      digest.update(file);
      digest.update('\0');
      digest.update(fs.readFileSync(path.join(INTEGRATION_ROOT, file)));
      digest.update('\0');
    }
    // Installed package versions change rendering/bundling even when the
    // pinned package.json is untouched (e.g. a manual node_modules swap).
    for (const name of [
      'remotion', '@remotion/renderer', '@remotion/bundler', '@remotion/player',
      'react', 'react-dom', 'esbuild',
    ]) {
      try {
        const pkg = JSON.parse(fs.readFileSync(
          path.join(INTEGRATION_ROOT, 'node_modules', ...name.split('/'), 'package.json'), 'utf8'));
        digest.update(`${name}:${String(pkg.version ?? '')}\0`);
      } catch {
        digest.update(`${name}:missing\0`);
      }
    }
  } catch {
    digest.update('components-unavailable');
  }
  return digest.digest('hex');
};
const COMPONENT_RUNTIME_HASH = componentRuntimeHash();

// Inside a bubblewrap network namespace the loopback interface starts down,
// while Remotion serves the bundle over 127.0.0.1. Bring lo up with a fixed
// argv (no shell); the parent Python adapter only sets this inside bwrap.
if (process.env.REMOTION_BRING_LO_UP === '1') {
  const result = spawnSync('ip', ['link', 'set', 'lo', 'up'], {stdio: 'ignore'});
  if (result.status !== 0) {
    process.stderr.write('warning: could not bring loopback up inside sandbox\n');
  }
}
let REMOTION_VERSION = 'unknown';
try {
  const pkg = JSON.parse(await fsp.readFile(path.join(INTEGRATION_ROOT, 'package.json'), 'utf8'));
  REMOTION_VERSION = String(pkg.dependencies?.remotion ?? 'unknown');
} catch {
  // status/inspect report the unknown version instead of failing.
}

class WorkerError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}

const real = async (value) => fsp.realpath(value);
const inside = (child, parent) => {
  const relative = path.relative(parent, child);
  return relative === '' || (!relative.startsWith('..') && !path.isAbsolute(relative));
};
const requireString = (value, name) => {
  if (typeof value !== 'string' || value.trim() === '') {
    throw new WorkerError('SCHEMA', `${name} must be a non-empty string`);
  }
  return value;
};
const requireInt = (value, name, min, max) => {
  if (!Number.isInteger(value) || value < min || value > max) {
    throw new WorkerError('SCHEMA', `${name} must be an integer in ${min}..${max}`);
  }
  return value;
};
const sanitize = (message) => {
  let text = String(message || 'unknown error').replace(/\s+/g, ' ').trim();
  for (const root of [INTEGRATION_ROOT, os.homedir()]) {
    if (root && root.length > 1) text = text.split(root).join('<root>');
  }
  return text.slice(0, 500);
};

const safeDir = async (raw, root, name, {mustExist = true} = {}) => {
  const value = requireString(raw, name);
  if (!path.isAbsolute(value)) throw new WorkerError('SCHEMA', `${name} must be absolute`);
  const allowedRoot = await real(root);
  let resolved;
  if (mustExist) {
    resolved = await real(value);
  } else {
    resolved = path.resolve(value);
    const parent = path.dirname(resolved);
    if (fs.existsSync(parent)) {
      const realParent = await real(parent);
      resolved = path.join(realParent, path.basename(resolved));
    }
  }
  if (!inside(resolved, allowedRoot)) {
    throw new WorkerError('POLICY', `${name} resolves outside the allowed root`);
  }
  return resolved;
};

const checkBrowser = async (raw) => {
  const value = requireString(raw, 'browser_executable');
  if (!path.isAbsolute(value)) throw new WorkerError('SCHEMA', 'browser_executable must be absolute');
  const resolved = await real(value);
  const stat = await fsp.stat(resolved);
  if (!stat.isFile()) throw new WorkerError('NEEDS_EXTRA', 'browser executable is not a file');
  await fsp.access(resolved, fs.constants.X_OK);
  return resolved;
};

const writeAtomic = async (target, data) => {
  await fsp.mkdir(path.dirname(target), {recursive: true});
  const tmp = `${target}.${process.pid}.${randomUUID()}.tmp`;
  await fsp.writeFile(tmp, data, 'utf8');
  await fsp.rename(tmp, target);
};

const webpackOverride = (sourceRoot) => (config) => {
  const previous = config.resolve ?? {};
  const modules = Array.isArray(previous.modules) ? previous.modules : ['node_modules'];
  const allowedRoots = [
    sourceRoot,
    path.join(INTEGRATION_ROOT, 'node_modules'),
    path.join(INTEGRATION_ROOT, 'src'),
  ];
  const boundaryPlugin = {
    apply(compiler) {
      compiler.hooks.normalModuleFactory.tap('VidCraftBoundary', (factory) => {
        factory.hooks.afterResolve.tap('VidCraftBoundary', (resolveData) => {
          const resource = resolveData?.createData?.resource;
          if (typeof resource === 'string' && path.isAbsolute(resource)
              && !allowedRoots.some((root) => inside(resource, root))) {
            throw new WorkerError('POLICY', 'module import resolves outside the approved source/runtime boundary');
          }
        });
      });
    },
  };
  return {
    ...config,
    plugins: [...(config.plugins ?? []), boundaryPlugin],
    resolve: {
      ...previous,
      modules: [path.join(INTEGRATION_ROOT, 'node_modules'), ...modules],
      alias: {
        ...(previous.alias ?? {}),
        '@vidcraft/remotion-components': COMPONENTS_ENTRY,
      },
    },
  };
};

const bundleKey = (expectedHash) =>
  `${expectedHash}-${COMPONENT_RUNTIME_HASH.slice(0, 16)}`;

const markerMatches = async (bundleDir, expectedHash) => {
  try {
    const marker = JSON.parse(await fsp.readFile(path.join(bundleDir, BUNDLE_MARKER), 'utf8'));
    return (
      marker.ok === true &&
      marker.source_hash === expectedHash &&
      marker.remotion_version === REMOTION_VERSION &&
      marker.worker_version === WORKER_VERSION &&
      marker.component_runtime_hash === COMPONENT_RUNTIME_HASH &&
      fs.existsSync(path.join(bundleDir, 'index.html'))
    );
  } catch {
    return false;
  }
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const acquireDirLock = async (lockDir, timeoutMs = 180000) => {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    try {
      await fsp.mkdir(lockDir);
      await fsp.writeFile(path.join(lockDir, 'owner.json'),
        JSON.stringify({pid: process.pid, started: Date.now()}), 'utf8');
      return;
    } catch (error) {
      if (error?.code !== 'EEXIST') throw error;
      try {
        const st = await fsp.stat(lockDir);
        if (Date.now() - st.mtimeMs > timeoutMs * 2) {
          // Crashed builder left a stale lock directory.
          await fsp.rm(lockDir, {recursive: true, force: true});
          continue;
        }
      } catch {
        continue;
      }
      if (Date.now() > deadline) {
        throw new WorkerError('REMOTION_BUNDLE_FAILED', 'timed out waiting for bundle cache lock');
      }
      await sleep(100 + Math.floor(Math.random() * 100));
    }
  }
};

const gcBundleRoot = async (bundleRoot, keepDir) => {
  const now = Date.now();
  try {
    const entries = await fsp.readdir(bundleRoot, {withFileTypes: true});
    for (const entry of entries) {
      const full = path.join(bundleRoot, entry.name);
      if (full === keepDir) continue;
      if (entry.name.startsWith('.build-') || entry.name.startsWith('.stale-')) {
        try {
          const st = await fsp.stat(full);
          if (now - st.mtimeMs > 60 * 60 * 1000) {
            await fsp.rm(full, {recursive: true, force: true});
          }
        } catch {
          // Best effort.
        }
        continue;
      }
      if (entry.name.startsWith('.lock-')) continue;
      if (!entry.isDirectory()) continue;
      // Prune week-old unused bundles only; a live worker may still serve
      // a recent bundle directory.
      try {
        const marker = path.join(full, BUNDLE_MARKER);
        const st = await fsp.stat(marker);
        if (now - st.mtimeMs > 7 * 24 * 60 * 60 * 1000) {
          await fsp.rm(full, {recursive: true, force: true});
        }
      } catch {
        // No marker: leave for the age-based cleanup above next time.
      }
    }
  } catch {
    // Cleanup must never fail a render.
  }
};

const ensureBundle = async (request) => {
  const sourceRoot = await safeDir(request.source_dir, request.source_dir, 'source_dir');
  const bundleRoot = await safeDir(request.bundle_root, request.bundle_root, 'bundle_root');
  const entryRel = requireString(request.entry, 'entry');
  const expectedHash = requireString(request.source_hash, 'source_hash');
  if (!/^[0-9a-f]{64}$/.test(expectedHash)) {
    throw new WorkerError('SCHEMA', 'source_hash must be a 64-character lowercase SHA-256 hex string');
  }
  const entry = path.resolve(sourceRoot, entryRel);
  if (!inside(entry, sourceRoot)) throw new WorkerError('POLICY', 'entry resolves outside source_dir');
  const entryReal = await real(entry);
  if (!inside(entryReal, sourceRoot)) throw new WorkerError('POLICY', 'entry symlink leaves source_dir');
  const stat = await fsp.stat(entryReal);
  if (!stat.isFile()) throw new WorkerError('SCHEMA', 'entry must be a regular file');

  await fsp.mkdir(bundleRoot, {recursive: true});
  const key = bundleKey(expectedHash);
  const bundleDir = path.join(bundleRoot, key);
  if (await markerMatches(bundleDir, expectedHash)) {
    // Refresh the marker mtime so GC treats a bundle that keeps serving
    // stills as recently used instead of deleting it after seven days.
    await fsp.utimes(path.join(bundleDir, BUNDLE_MARKER), new Date(), new Date())
      .catch(() => undefined);
    return {serveUrl: bundleDir, bundleDir, reused: true};
  }

  // Bundle name includes the component/worker/package runtime hash, so a
  // runtime change builds a new directory instead of deleting a bundle
  // another worker may still be serving.
  const lockDir = path.join(bundleRoot, `.lock-${key}`);
  await acquireDirLock(lockDir);
  let tempDir = '';
  try {
    if (await markerMatches(bundleDir, expectedHash)) {
      await fsp.utimes(path.join(bundleDir, BUNDLE_MARKER), new Date(), new Date())
        .catch(() => undefined);
      return {serveUrl: bundleDir, bundleDir, reused: true};
    }
    const tempDirName = `.build-${process.pid}-${randomUUID()}`;
    tempDir = path.join(bundleRoot, tempDirName);
    const started = Date.now();
    try {
      const {bundle: remotionBundle} = await import('@remotion/bundler');
      await remotionBundle({
        entryPoint: entryReal,
        outDir: tempDir,
        rootDir: sourceRoot,
        publicDir: null,
        webpackOverride: webpackOverride(sourceRoot),
        onProgress: () => undefined,
      });
      const marker = JSON.stringify({
        ok: true,
        source_hash: expectedHash,
        remotion_version: REMOTION_VERSION,
        worker_version: WORKER_VERSION,
        component_runtime_hash: COMPONENT_RUNTIME_HASH,
        bundle_key: key,
        build_ms: Date.now() - started,
      }, null, 2) + '\n';
      await fsp.writeFile(path.join(tempDir, BUNDLE_MARKER), marker, 'utf8');
      let staleDir = '';
      try {
        await fsp.stat(bundleDir);
        staleDir = path.join(bundleRoot, `.stale-${process.pid}-${randomUUID()}`);
        await fsp.rename(bundleDir, staleDir);
      } catch {
        staleDir = '';
      }
      try {
        await fsp.rename(tempDir, bundleDir);
        tempDir = '';
      } catch (renameError) {
        if (staleDir) {
          try {
            await fsp.rename(staleDir, bundleDir);
          } catch {
            // Keep original error.
          }
        }
        throw renameError;
      }
      if (staleDir) {
        await fsp.rm(staleDir, {recursive: true, force: true});
      }
    } finally {
      if (tempDir) {
        await fsp.rm(tempDir, {recursive: true, force: true});
      }
    }
  } catch (error) {
    if (error instanceof WorkerError) throw error;
    throw new WorkerError('REMOTION_BUNDLE_FAILED', sanitize(error?.message || error));
  } finally {
    await fsp.rm(lockDir, {recursive: true, force: true}).catch(() => undefined);
  }
  await gcBundleRoot(bundleRoot, bundleDir);
  return {serveUrl: bundleDir, bundleDir, reused: false};
};

const chromiumOptionsFor = (request) => {
  const options = {
    disableWebSecurity: false,
    ignoreCertificateErrors: false,
    headless: true,
  };
  if (typeof request.gl === 'string' && request.gl) options.gl = request.gl;
  return options;
};

let SESSION_BROWSER = null;
let SESSION_BROWSER_KEY = '';
const SERVE_MODE = process.argv.includes('--serve');

const openRenderBrowser = async (request, browserExecutable) => {
  if (request.no_browser_reuse === true) return null;
  try {
    const browser = await openBrowser('chrome', {
      browserExecutable,
      chromiumOptions: chromiumOptionsFor(request),
      logLevel: 'error',
    });
    if (SERVE_MODE) {
      SESSION_BROWSER = browser;
      SESSION_BROWSER_KEY = `${browserExecutable}|${JSON.stringify(chromiumOptionsFor(request))}`;
      return {instance: browser, owns: false};
    }
    return {instance: browser, owns: true};
  } catch {
    // Fall back to Remotion's per-call browser lifecycle.
    return {instance: null, owns: false};
  }
};

const borrowSessionBrowser = async (request, browserExecutable) => {
  const key = `${browserExecutable}|${JSON.stringify(chromiumOptionsFor(request))}`;
  if (SESSION_BROWSER && SESSION_BROWSER_KEY === key) {
    return {instance: SESSION_BROWSER, owns: false};
  }
  if (SESSION_BROWSER) {
    await closeRenderBrowser(SESSION_BROWSER);
    SESSION_BROWSER = null;
    SESSION_BROWSER_KEY = '';
  }
  return openRenderBrowser(request, browserExecutable);
};

const closeRenderBrowser = async (browser) => {
  if (!browser) return;
  try {
    await browser.close({silent: true});
  } catch {
    // Process teardown still cleans up.
  }
};

const select = async (request, serveUrl, browserExecutable, puppeteerInstance) => {
  const compositionId = requireString(request.composition, 'composition');
  const inputProps = request.props && typeof request.props === 'object' ? request.props : {};
  let composition;
  try {
    composition = await selectComposition({
      serveUrl,
      id: compositionId,
      inputProps,
      browserExecutable,
      ...(puppeteerInstance ? {puppeteerInstance} : {}),
      logLevel: 'error',
      timeoutInMilliseconds: 30000,
      chromiumOptions: chromiumOptionsFor(request),
    });
  } catch (error) {
    throw new WorkerError('REMOTION_COMPOSITION_FAILED', sanitize(error?.message || error));
  }
  // Root.tsx registration must agree with composition.json; otherwise
  // timeline frame mapping and returned metadata would be false.
  if (Number.isInteger(request.expected_width)
      && (composition.width !== request.expected_width || composition.height !== request.expected_height)) {
    throw new WorkerError('REMOTION_COMPOSITION_MISMATCH',
      `composition canvas ${composition.width}x${composition.height} does not match composition.json ${request.expected_width}x${request.expected_height}`);
  }
  if (Number.isInteger(request.expected_duration_frames)
      && composition.durationInFrames !== request.expected_duration_frames) {
    throw new WorkerError('REMOTION_COMPOSITION_MISMATCH',
      `composition duration ${composition.durationInFrames} does not match composition.json ${request.expected_duration_frames}`);
  }
  if (Number.isInteger(request.expected_fps_num) && Number.isInteger(request.expected_fps_den)) {
    const expectedFps = request.expected_fps_num / Math.max(1, request.expected_fps_den);
    if (Math.abs(Number(composition.fps) - expectedFps) > 1e-4 * Math.max(1, expectedFps)) {
      throw new WorkerError('REMOTION_COMPOSITION_MISMATCH',
        `composition fps ${composition.fps} does not match composition.json ${request.expected_fps_num}/${request.expected_fps_den}`);
    }
  }
  return {composition, inputProps};
};

const runStatus = async () => {
  let nodeModules = false;
  try {
    await fsp.access(path.join(INTEGRATION_ROOT, 'node_modules', '@remotion', 'renderer'));
    nodeModules = true;
  } catch {
    nodeModules = false;
  }
  return {
    ok: true,
    action: 'status',
    worker_version: WORKER_VERSION,
    remotion_version: REMOTION_VERSION,
    node_version: process.version,
    integration_root: INTEGRATION_ROOT,
    node_modules: nodeModules,
  };
};

const runBundle = async (request) => {
  const started = Date.now();
  const built = await ensureBundle(request);
  return {
    ok: true,
    action: 'bundle',
    bundle_reused: built.reused,
    bundle_ms: Date.now() - started,
    bundle_dir_name: path.basename(built.bundleDir),
  };
};

const prepare = async (request) => {
  const browserExecutable = await checkBrowser(request.browser_executable);
  const built = await ensureBundle(request);
  const opened = SERVE_MODE
    ? await borrowSessionBrowser(request, browserExecutable)
    : await openRenderBrowser(request, browserExecutable);
  const browserInstance = opened?.instance ?? opened ?? null;
  const ownsBrowser = opened?.owns ?? Boolean(browserInstance);
  try {
    const selected = await select(request, built.serveUrl, browserExecutable, browserInstance);
    return {browserExecutable, built, browserInstance, ownsBrowser, ...selected};
  } catch (error) {
    if (ownsBrowser) await closeRenderBrowser(browserInstance);
    throw error;
  }
};

const runInspect = async (request) => {
  const started = Date.now();
  const ctx = await prepare(request);
  try {
    return {
      ok: true,
      action: 'inspect',
      composition: ctx.composition.id,
      width: ctx.composition.width,
      height: ctx.composition.height,
      fps: ctx.composition.fps,
      duration_in_frames: ctx.composition.durationInFrames,
      browser_startup_included: true,
      browser_reused: Boolean(ctx.browserInstance),
      bundle_reused: ctx.built.reused,
      elapsed_ms: Date.now() - started,
    };
  } finally {
    if (ctx.ownsBrowser) await closeRenderBrowser(ctx.browserInstance);
  }
};

const runStill = async (request) => {
  const started = Date.now();
  const ctx = await prepare(request);
  const workRoot = await safeDir(request.work_dir, request.work_dir, 'work_dir');
  const output = await safeDir(request.output, workRoot, 'output', {mustExist: false});
  const frame = requireInt(request.frame, 'frame', 0, Math.max(0, ctx.composition.durationInFrames - 1));
  await fsp.mkdir(path.dirname(output), {recursive: true});
  const selectMs = Date.now() - started;
  try {
    try {
      await renderStill({
        composition: ctx.composition,
        serveUrl: ctx.built.serveUrl,
        inputProps: ctx.inputProps,
        frame,
        imageFormat: 'png',
        output,
        browserExecutable: ctx.browserExecutable,
        ...(ctx.browserInstance ? {puppeteerInstance: ctx.browserInstance} : {}),
        overwrite: true,
        logLevel: 'error',
        timeoutInMilliseconds: 30000,
        chromiumOptions: chromiumOptionsFor(request),
      });
    } catch (error) {
      await fsp.rm(output, {force: true});
      throw new WorkerError('REMOTION_STILL_FAILED', sanitize(error?.message || error));
    }
    return {
      ok: true,
      action: 'still',
      frame,
      width: ctx.composition.width,
      height: ctx.composition.height,
      fps: ctx.composition.fps,
      duration_in_frames: ctx.composition.durationInFrames,
      browser_reused: Boolean(ctx.browserInstance),
      bundle_reused: ctx.built.reused,
      select_ms: selectMs,
      elapsed_ms: Date.now() - started,
    };
  } finally {
    if (ctx.ownsBrowser) await closeRenderBrowser(ctx.browserInstance);
  }
};

const runFrames = async (request) => {
  const started = Date.now();
  const ctx = await prepare(request);
  try {
    const workRoot = await safeDir(request.work_dir, request.work_dir, 'work_dir');
    const outputDir = await safeDir(request.output_dir, workRoot, 'output_dir', {mustExist: false});
    const startFrame = requireInt(request.start_frame ?? 0, 'start_frame', 0, ctx.composition.durationInFrames - 1);
    const endFrame = requireInt(
      request.end_frame ?? (ctx.composition.durationInFrames - 1),
      'end_frame',
      startFrame,
      ctx.composition.durationInFrames - 1,
    );
    const concurrency = requireInt(request.concurrency ?? 2, 'concurrency', 1, 8);
    await fsp.rm(outputDir, {recursive: true, force: true});
    await fsp.mkdir(outputDir, {recursive: true});
    let cleanup = () => undefined;
    try {
      const rendered = await renderFrames({
        composition: ctx.composition,
        serveUrl: ctx.built.serveUrl,
        inputProps: ctx.inputProps,
        outputDir,
        imageFormat: 'png',
        muted: true,
        frameRange: [startFrame, endFrame],
        concurrency,
        imageSequencePattern: 'render-[frame].[ext]',
        browserExecutable: ctx.browserExecutable,
        ...(ctx.browserInstance ? {puppeteerInstance: ctx.browserInstance} : {}),
        logLevel: 'error',
        timeoutInMilliseconds: 30000,
        chromiumOptions: chromiumOptionsFor(request),
        onStart: () => undefined,
      });
      cleanup = rendered.cleanup ?? cleanup;
      const files = (await fsp.readdir(outputDir))
        .filter((name) => name.endsWith('.png'))
        .sort((a, b) => {
          const na = Number(a.match(/(\d+)/)?.[1] ?? 0);
          const nb = Number(b.match(/(\d+)/)?.[1] ?? 0);
          return na - nb;
        });
      const expected = endFrame - startFrame + 1;
      if (files.length !== expected) {
        throw new WorkerError('REMOTION_FRAME_COUNT', `expected ${expected} PNG frames, got ${files.length}`);
      }
      for (let index = 0; index < files.length; index += 1) {
        const from = path.join(outputDir, files[index]);
        const to = path.join(outputDir, `frame_${String(index).padStart(6, '0')}.png`);
        if (from !== to) await fsp.rename(from, to);
      }
    } catch (error) {
      await fsp.rm(outputDir, {recursive: true, force: true});
      if (error instanceof WorkerError) throw error;
      throw new WorkerError('REMOTION_FRAMES_FAILED', sanitize(error?.message || error));
    } finally {
      try {
        cleanup();
      } catch {
        // Cleanup is best effort; the adapter owns the work directory.
      }
    }
    return {
      ok: true,
      action: 'frames',
      start_frame: startFrame,
      end_frame: endFrame,
      frame_count: endFrame - startFrame + 1,
      bundle_reused: ctx.built.reused,
      elapsed_ms: Date.now() - started,
    };
  } finally {
    if (ctx.ownsBrowser) await closeRenderBrowser(ctx.browserInstance);
  }
};

const runMedia = async (request) => {
  const started = Date.now();
  const ctx = await prepare(request);
  try {
    const workRoot = await safeDir(request.work_dir, request.work_dir, 'work_dir');
    const output = await safeDir(request.output, workRoot, 'output', {mustExist: false});
    const concurrency = requireInt(request.concurrency ?? 4, 'concurrency', 1, 8);
    const crf = request.crf === undefined ? 18 : Number(request.crf);
    if (!Number.isFinite(crf) || crf < 0 || crf > 51) {
      throw new WorkerError('SCHEMA', 'crf must be in 0..51');
    }
    let frameRange;
    if (request.start_frame !== undefined || request.end_frame !== undefined) {
      const startFrame = requireInt(request.start_frame ?? 0, 'start_frame', 0, ctx.composition.durationInFrames - 1);
      const endFrame = requireInt(
        request.end_frame ?? (ctx.composition.durationInFrames - 1),
        'end_frame', startFrame, ctx.composition.durationInFrames - 1,
      );
      frameRange = [startFrame, endFrame];
    }
    await fsp.mkdir(path.dirname(output), {recursive: true});
    try {
      await renderMedia({
        composition: ctx.composition,
        serveUrl: ctx.built.serveUrl,
        inputProps: ctx.inputProps,
        codec: 'h264',
        outputLocation: output,
        pixelFormat: 'yuv420p',
        imageFormat: 'png',
        colorSpace: 'bt709',
        crf,
        concurrency,
        ...(frameRange ? {frameRange} : {}),
        browserExecutable: ctx.browserExecutable,
        ...(ctx.browserInstance ? {puppeteerInstance: ctx.browserInstance} : {}),
        ...(request.hardware_acceleration ? {hardwareAcceleration: request.hardware_acceleration} : {}),
        overwrite: true,
        logLevel: 'error',
        timeoutInMilliseconds: 30000,
        chromiumOptions: chromiumOptionsFor(request),
        onProgress: () => undefined,
      });
    } catch (error) {
      await fsp.rm(output, {force: true});
      throw new WorkerError('REMOTION_MEDIA_FAILED', sanitize(error?.message || error));
    }
    return {
      ok: true,
      action: 'media',
      width: ctx.composition.width,
      height: ctx.composition.height,
      fps: ctx.composition.fps,
      duration_in_frames: ctx.composition.durationInFrames,
      bundle_reused: ctx.built.reused,
      elapsed_ms: Date.now() - started,
    };
  } finally {
    if (ctx.ownsBrowser) await closeRenderBrowser(ctx.browserInstance);
  }
};

const runPreview = async (request) => {
  const started = Date.now();
  const sourceRoot = await safeDir(request.source_dir, request.source_dir, 'source_dir');
  const workRoot = await safeDir(request.work_dir, request.work_dir, 'work_dir');
  const entryRel = requireString(request.component_entry, 'component_entry');
  const componentName = requireString(request.component, 'component');
  const compositionId = requireString(request.composition, 'composition');
  const entryPath = path.resolve(sourceRoot, entryRel);
  if (!inside(entryPath, sourceRoot)) throw new WorkerError('POLICY', 'component entry escapes source_dir');
  const entryReal = await real(entryPath);
  if (!inside(entryReal, sourceRoot)) throw new WorkerError('POLICY', 'component entry symlink leaves source_dir');
  const output = await safeDir(request.output, workRoot, 'output', {mustExist: false});
  const width = requireInt(request.width, 'width', 16, 3840);
  const height = requireInt(request.height, 'height', 16, 2160);
  const fps = Number(request.fps);
  if (!Number.isFinite(fps) || fps <= 0 || fps > 240) throw new WorkerError('SCHEMA', 'fps must be positive');
  const duration = requireInt(request.duration_frames, 'duration_frames', 1, 108000);
  const initialProps = request.props && typeof request.props === 'object' ? request.props : {};
  const config = {
    compositionId,
    componentName,
    width,
    height,
    fps,
    durationInFrames: duration,
    initialProps,
    propsSchema: request.props_schema ?? {},
  };
  const previewEntry = path.join(workRoot, `preview-entry-${randomUUID()}.tsx`);
  const previewBundle = path.join(workRoot, `preview-${randomUUID()}.js`);
  const entrySource = [
    "import React from 'react';",
    "import {createRoot} from 'react-dom/client';",
    `import * as Source from ${JSON.stringify(entryReal)};`,
    `import {PreviewApp} from ${JSON.stringify(PLAYER_APP_ENTRY)};`,
    `const Component = (Source as Record<string, unknown>)[${JSON.stringify(componentName)}] ?? (Source as {default?: unknown}).default;`,
    "if (!Component) { throw new Error('Preview component export is missing'); }",
    "const config = (window as unknown as {__PREVIEW_CONFIG__: unknown}).__PREVIEW_CONFIG__;",
    "createRoot(document.getElementById('root')!).render(<PreviewApp Component={Component as React.ComponentType<any>} config={config as any} />);",
  ].join('\n');
  await fsp.writeFile(previewEntry, entrySource, 'utf8');
  const previewBoundaryPlugin = {
    name: 'vidcraft-preview-boundary',
    setup(build) {
      const allowedRoots = [
        sourceRoot,
        path.join(INTEGRATION_ROOT, 'src'),
        path.join(INTEGRATION_ROOT, 'node_modules'),
      ];
      build.onLoad({filter: /\.css$/}, async (args) => {
        const resolved = await real(args.path);
        if (!allowedRoots.some((root) => inside(resolved, root))) {
          return {errors: [{text: 'CSS import resolves outside the approved source/runtime boundary'}]};
        }
        const css = await fsp.readFile(resolved, 'utf8');
        return {
          contents: `const style = document.createElement('style'); style.textContent = ${JSON.stringify(css)}; document.head.appendChild(style); export default {};`,
          loader: 'js',
        };
      });
      build.onResolve({filter: /^\.{0,2}\//}, (args) => {
        const resolved = path.resolve(args.resolveDir || sourceRoot, args.path);
        // The generated preview host entry lives next to (not inside) the
        // restored source tree; allow that one exact file, not the work dir.
        const allowed = resolved === previewEntry || allowedRoots.some((root) => inside(resolved, root));
        if (!allowed) {
          const where = resolved.startsWith(sourceRoot)
            ? `SOURCE:${path.relative(sourceRoot, resolved)}`
            : resolved.startsWith(INTEGRATION_ROOT)
              ? `RUNTIME:${path.relative(INTEGRATION_ROOT, resolved)}`
              : `OTHER:${path.basename(resolved)}`;
          return {errors: [{text: `relative import escapes the approved source_dir boundary: ${args.path} -> ${where}`}]};
        }
        return undefined;
      });
    },
  };
  try {
    const {build: esbuild} = await import('esbuild');
    await esbuild({
      entryPoints: [previewEntry],
      outfile: previewBundle,
      bundle: true,
      format: 'iife',
      platform: 'browser',
      target: ['chrome110'],
      jsx: 'automatic',
      minify: true,
      sourcemap: false,
      logLevel: 'silent',
      nodePaths: [path.join(INTEGRATION_ROOT, 'node_modules')],
      alias: {'@vidcraft/remotion-components': COMPONENTS_ENTRY},
      loader: {
        '.png': 'dataurl', '.jpg': 'dataurl', '.jpeg': 'dataurl',
        '.webp': 'dataurl', '.gif': 'dataurl', '.svg': 'dataurl',
        '.woff': 'dataurl', '.woff2': 'dataurl', '.ttf': 'dataurl',
        '.otf': 'dataurl',
      },
      plugins: [previewBoundaryPlugin],
      define: {'process.env.NODE_ENV': '"production"'},
    });
    const js = await fsp.readFile(previewBundle, 'utf8');
    const css = await fsp.readFile(PLAYER_CSS, 'utf8');
    const html = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>VIDCraft Remotion Player · ${compositionId.replace(/[<>&]/g, '')}</title>
<style>${css}</style>
</head>
<body>
<div id="root"><div style="padding:24px;color:#93a4c3;font-family:sans-serif">Loading Remotion Player…</div></div>
<script>window.__PREVIEW_CONFIG__ = ${JSON.stringify(config).replace(/</g, '\\u003c')};</script>
<script>${js}</script>
</body>
</html>
`;
    await writeAtomic(output, html);
  } catch (error) {
    await fsp.rm(output, {force: true});
    if (error instanceof WorkerError) throw error;
    throw new WorkerError('REMOTION_PREVIEW_BUILD_FAILED', sanitize(error?.message || error));
  } finally {
    await fsp.rm(previewEntry, {force: true});
    await fsp.rm(previewBundle, {force: true});
  }
  return {
    ok: true,
    action: 'preview',
    composition: compositionId,
    html_bytes: (await fsp.stat(output)).size,
    elapsed_ms: Date.now() - started,
    bundle_ms: 0,
  };
};

const handlers = {
  status: runStatus,
  bundle: runBundle,
  inspect: runInspect,
  still: runStill,
  frames: runFrames,
  media: runMedia,
  preview: runPreview,
};

const serve = async () => {
  const rl = readline.createInterface({input: process.stdin, crlfDelay: Infinity});
  let chain = Promise.resolve();
  rl.on('line', (line) => {
    chain = chain.then(async () => {
      let message;
      let responsePath = '';
      let response;
      try {
        message = JSON.parse(line);
        const request = JSON.parse(await fsp.readFile(requireString(message.request, 'request'), 'utf8'));
        responsePath = requireString(message.response, 'response');
        const action = requireString(request.action, 'action');
        const handler = handlers[action];
        if (!handler) throw new WorkerError('SCHEMA', `unknown worker action: ${action}`);
        response = {...(await handler(request)), worker_version: WORKER_VERSION, persistent: true};
      } catch (error) {
        response = {
          ok: false,
          error: {
            code: error instanceof WorkerError ? error.code : 'REMOTION_WORKER_FAILED',
            message: sanitize(error?.message || error),
          },
        };
        if (SESSION_BROWSER) {
          // A failed request may have left a dead browser cached; reset it so
          // the next still starts a fresh browser on the same worker process.
          await closeRenderBrowser(SESSION_BROWSER);
          SESSION_BROWSER = null;
          SESSION_BROWSER_KEY = '';
        }
      }
      if (responsePath) {
        await writeAtomic(responsePath, JSON.stringify(response, null, 2) + '\n');
      }
    }).catch((error) => {
      process.stderr.write(`${sanitize(error?.message || error)}\n`);
    });
  });
  await new Promise((resolve) => rl.on('close', resolve));
  await chain;
  if (SESSION_BROWSER) {
    await closeRenderBrowser(SESSION_BROWSER);
    SESSION_BROWSER = null;
  }
};

const main = async () => {
  const args = process.argv.slice(2);
  if (args.includes('--serve')) {
    process.stdout.write(JSON.stringify({ready: true, worker_version: WORKER_VERSION, persistent: true}) + '\n');
    await serve();
    return;
  }
  if (args.includes('--status')) {
    process.stdout.write(JSON.stringify(await runStatus()) + '\n');
    return;
  }
  if (args.length < 2) {
    process.stdout.write(JSON.stringify({ok: false, error: {code: 'SCHEMA', message: 'usage: worker.mjs <request.json> <response.json>'}}) + '\n');
    process.exitCode = 2;
    return;
  }
  const [requestPath, responsePath] = args;
  let response;
  try {
    const raw = await fsp.readFile(requestPath, 'utf8');
    const request = JSON.parse(raw);
    const action = requireString(request.action, 'action');
    const handler = handlers[action];
    if (!handler) throw new WorkerError('SCHEMA', `unknown worker action: ${action}`);
    response = {...(await handler(request)), worker_version: WORKER_VERSION};
  } catch (error) {
    response = {
      ok: false,
      error: {
        code: error instanceof WorkerError ? error.code : 'REMOTION_WORKER_FAILED',
        message: sanitize(error?.message || error),
      },
    };
  }
  await writeAtomic(responsePath, JSON.stringify(response, null, 2) + '\n');
};

main().catch(async (error) => {
  process.stderr.write(`${sanitize(error?.message || error)}\n`);
  process.exitCode = 1;
});
