#!/usr/bin/env node
// Configure the public repository owner/repo slug in README and package metadata.
// Usage: node scripts/configure-owner.mjs <github-owner> [repo-name]
import { readFileSync, writeFileSync, existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import path from 'node:path'

const root = path.resolve(fileURLToPath(new URL('..', import.meta.url)))
const owner = process.argv[2]
const repo = process.argv[3] || 'deepseek-harness-gui-operator'
if (!owner) {
  console.error('Usage: node scripts/configure-owner.mjs <github-owner> [repo-name]')
  process.exit(2)
}
if (!/^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$/.test(owner)) {
  console.error('Invalid GitHub owner:', owner)
  process.exit(2)
}
if (!/^[A-Za-z0-9._-]+$/.test(repo)) {
  console.error('Invalid repository name:', repo)
  process.exit(2)
}
const targets = [
  'README.md',
  'README.zh-CN.md',
  'gui-operator/README.md',
  'gui-operator/docs/MARKET.md',
  'gui-operator/docs/MARKET.zh.md',
  'market/README.md',
  'market/plugins.txt',
]
for (const rel of targets) {
  const file = path.join(root, rel)
  if (!existsSync(file)) continue
  let text = readFileSync(file, 'utf8')
  text = text.replaceAll('github.com/OWNER/deepseek-harness-gui-operator', `github.com/${owner}/${repo}`)
  text = text.replaceAll('raw.githubusercontent.com/OWNER/deepseek-harness-gui-operator', `raw.githubusercontent.com/${owner}/${repo}`)
  writeFileSync(file, text)
}
const pkgFile = path.join(root, 'gui-operator/package.json')
const pkg = JSON.parse(readFileSync(pkgFile, 'utf8'))
pkg.homepage = `https://github.com/${owner}/${repo}`
pkg.repository = { type: 'git', url: `https://github.com/${owner}/${repo}.git`, directory: 'gui-operator' }
pkg.bugs = { url: `https://github.com/${owner}/${repo}/issues` }
writeFileSync(pkgFile, JSON.stringify(pkg, null, 2) + '\n')
console.log(`Configured owner=${owner} repo=${repo}`)
console.log('Next: review the diff, then run: node scripts/make-market-index.mjs')
