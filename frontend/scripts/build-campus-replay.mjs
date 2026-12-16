import { readFile, writeFile } from 'node:fs/promises';
import { build } from 'vite';
import react from '@vitejs/plugin-react';

const recording = JSON.parse(await readFile('dist/campus-replay.json', 'utf-8'));
const result = await build({
  configFile: false,
  publicDir: false,
  plugins: [react()],
  define: { 'process.env.NODE_ENV': '"production"', __CAMPUS_REPLAY__: JSON.stringify(recording) },
  build: {
    write: false,
    lib: { entry: 'src/campus-replay.tsx', name: 'CampusReplay', formats: ['iife'] },
    rolldownOptions: { output: { codeSplitting: false } },
  },
});
const files = (Array.isArray(result) ? result : [result]).flatMap(entry => entry.output);
const scripts = files.filter(file => file.type === 'chunk');
const style = files.find(file => file.fileName.endsWith('.css'));
if (scripts.length !== 1 || !style) throw new Error('Expected one JS bundle and a stylesheet.');
const code = scripts[0].code.replace(/<\/script/gi, '<\\/script');
await writeFile('dist/campus.html', [
  '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">',
  '<meta name="viewport" content="width=device-width,initial-scale=1">',
  '<title>校园涌现 · 25 人日程回放</title><style>', style.source, '</style></head>',
  '<body><div id="root"></div><script>', code, '</script></body></html>',
].join(''));
console.log('Generated dist/campus.html');
