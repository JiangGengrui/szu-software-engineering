#!/usr/bin/env node
import { existsSync, readdirSync } from 'node:fs';
import { spawnSync } from 'node:child_process';

const mode = process.argv[2];
const targets = {
  test: 'tests-node/',
  traceability: 'scripts/check-traceability.mjs',
  checks: 'scripts/run-checks.mjs'
};

if (!Object.prototype.hasOwnProperty.call(targets, mode)) {
  console.error(`未知的本地检查模式：${mode || '(缺少参数)'}`);
  process.exit(2);
}

const target = targets[mode];
if (!existsSync(target)) {
  console.error(`[${mode}] 缺少本地保留的 ${target}。`);
  console.error('公开仓库不包含 tests-node/ 与 scripts/；请在包含本地测试与工具脚本的完整工作区执行。');
  console.error('此命令不会以 0 项测试或缺失脚本冒充通过。');
  process.exit(1);
}

let result;
if (mode === 'test') {
  const files = readdirSync(target).filter(name => name.endsWith('.test.cjs')).map(name => `${target}${name}`);
  if (!files.length) {
    console.error('[test] tests-node/ 中没有 .test.cjs 测试文件，拒绝以 0 项测试通过。');
    process.exit(1);
  }
  result = spawnSync(process.execPath, ['--test', ...files], { stdio: 'inherit' });
} else if (mode === 'traceability') {
  result = spawnSync(process.execPath, [target, '.'], { stdio: 'inherit' });
} else {
  result = spawnSync(process.execPath, [target], { stdio: 'inherit' });
}

if (result.error) {
  console.error(result.error.message);
  process.exit(1);
}
process.exit(result.status ?? 1);
