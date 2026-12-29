#!/usr/bin/env node
// Generate market/index.json for the custom DSH plugin index (format 1).
// Run after committing the plugin package. The index pins the current HEAD;
// it is intentional that the index commit comes after the pinned commit.
import { readFileSync, writeFileSync, existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { execFileSync } from 'node:child_process'
import path from 'node:path'

const root = path.resolve(fileURLToPath(new URL('..', import.meta.url)))
const pkg = JSON.parse(readFileSync(path.join(root, 'gui-operator/package.json'), 'utf8'))
const args = process.argv.slice(2)
const getArg = (name) => {
  const i = args.indexOf(name)
  return i >= 0 ? args[i + 1] : undefined
}
const skipClean = args.includes('--skip-clean-check')
const repoUrl = (pkg.repository?.url || '').replace(/\.git$/, '')
if (!repoUrl || repoUrl.includes('OWNER')) {
  console.error('Run `node scripts/configure-owner.mjs <github-owner>` first (repository.url still contains OWNER).')
  process.exit(2)
}
const commit = getArg('--commit') || execFileSync('git', ['rev-parse', 'HEAD'], { cwd: root, encoding: 'utf8' }).trim()
if (!/^[0-9a-f]{40}$/.test(commit)) {
  console.error('Expected a 40-character git commit, got:', commit)
  process.exit(2)
}
if (!skipClean) {
  const dirty = execFileSync('git', ['status', '--porcelain', '--', 'gui-operator'], { cwd: root, encoding: 'utf8' }).trim()
  if (dirty) {
    console.error('gui-operator has uncommitted changes. Commit them first, then rerun (or pass --skip-clean-check).')
    console.error(dirty)
    process.exit(2)
  }
}
const timestamp = Number(execFileSync('git', ['show', '-s', '--format=%ct', commit], { cwd: root, encoding: 'utf8' }).trim())
const locale = (lang) => JSON.parse(readFileSync(path.join(root, `gui-operator/locale/${lang}.json`), 'utf8'))
const en = locale('en').meta
const zh = locale('zh').meta
if (!existsSync(path.join(root, 'market/icon.svg'))) {
  console.error('market/icon.svg is missing')
  process.exit(2)
}
const index = {
  format: 1,
  title: { en: 'DSH GUI Operator', zh: 'DSH 图形操作插件' },
  description: {
    en: 'Screenshot-based X11 GUI automation for DeepSeek Harness.',
    zh: '为 DeepSeek Harness 提供基于截图的 X11 图形界面自动化。',
  },
  metadata: {
    categories: {
      'gui-automation': { title: { en: 'GUI automation', zh: '图形界面自动化' } },
    },
    labels: {
      community: { title: { en: 'Community', zh: '社区' } },
    },
  },
  plugins: [
    {
      name: pkg.name,
      title: { en: en.title, zh: zh.title },
      description: { en: en.description, zh: zh.description },
      icon: 'icon.svg',
      author: typeof pkg.author === 'string' ? pkg.author : pkg.author?.name,
      homepage: pkg.homepage,
      repository: { url: repoUrl, directory: 'gui-operator' },
      metadata: {
        category: 'gui-automation',
        labels: ['community'],
        keywords: pkg.keywords || [],
      },
      'dist-tags': { latest: pkg.version },
      versions: [
        {
          version: pkg.version,
          publishTimestamp: timestamp,
          source: { type: 'git', url: repoUrl, commit, path: 'gui-operator' },
          engines: { dsh: pkg.engines?.dsh },
        },
      ],
    },
  ],
}
if (!index.plugins[0].versions[0].engines.dsh) {
  console.error('gui-operator/package.json is missing engines.dsh')
  process.exit(2)
}
writeFileSync(path.join(root, 'market/index.json'), JSON.stringify(index, null, 2) + '\n')
console.log('Wrote market/index.json')
console.log(`  plugin: ${pkg.name}@${pkg.version}`)
console.log(`  commit: ${commit}`)
console.log(`  index:  ${pkg.homepage.replace('github.com', 'raw.githubusercontent.com')}/main/market/index.json`)
