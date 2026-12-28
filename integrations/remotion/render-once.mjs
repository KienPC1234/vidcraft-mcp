import fs from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
import {bundle as remotionBundle} from '@remotion/bundler';
import {renderMedia, renderStill, selectComposition} from '@remotion/renderer';

/**
 * Minimal standalone render spike for the Remotion adapter. The Python
 * adapter invokes worker.mjs; this script documents the raw renderer flow and
 * is useful for operator troubleshooting:
 *
 *   node render-once.mjs <entry-with-registerRoot.tsx> <composition-id> <out.mp4>
 */
const root = path.dirname(fileURLToPath(import.meta.url));
const [entry, compositionId, output] = process.argv.slice(2);
if (!entry || !compositionId || !output) {
  console.error('usage: node render-once.mjs <entry.tsx> <composition-id> <output.mp4>');
  process.exit(2);
}
const browserExecutable = process.env.REMOTION_BROWSER_EXECUTABLE || undefined;
if (!browserExecutable) {
  console.error('REMOTION_BROWSER_EXECUTABLE is required; the worker never downloads a browser.');
  process.exit(2);
}
const serveUrl = await remotionBundle({
  entryPoint: path.resolve(entry),
  outDir: path.join(root, `.out-bundle-${process.pid}`),
  publicDir: null,
  webpackOverride: (config) => ({
    ...config,
    resolve: {
      ...(config.resolve ?? {}),
      modules: [path.join(root, 'node_modules'), ...((config.resolve ?? {}).modules ?? ['node_modules'])],
      alias: {
        ...((config.resolve ?? {}).alias ?? {}),
        '@vidcraft/remotion-components': path.join(root, 'src/components/index.ts'),
      },
    },
  }),
});
try {
  const composition = await selectComposition({
    serveUrl,
    id: compositionId,
    inputProps: {},
    browserExecutable,
    logLevel: 'error',
  });
  await renderStill({
    composition,
    serveUrl,
    inputProps: {},
    frame: 0,
    imageFormat: 'png',
    output: output.replace(/\.mp4$/i, '.png'),
    browserExecutable,
    logLevel: 'error',
  });
  await renderMedia({
    composition,
    serveUrl,
    inputProps: {},
    codec: 'h264',
    outputLocation: path.resolve(output),
    browserExecutable,
    logLevel: 'error',
  });
  console.log(JSON.stringify({ok: true, composition: composition.id, output: path.resolve(output)}));
} finally {
  fs.rmSync(serveUrl, {recursive: true, force: true});
}
