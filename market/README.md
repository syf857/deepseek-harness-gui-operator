# Custom DSH plugin index

DSH currently has no official central index. A market is a JSON index (format 1) that
users add under **Plugins → Experimental plugins → Custom plugin indexes**. This
repository publishes one for the GUI operator plugin.

## Recommended: official DSH generator

After the repository is public, run the reference generator from a DeepSeek Harness
source checkout. It discovers the `gui-operator` bundle, reads its manifest, locale,
icon and Git commit, fetches `engines.dsh`, and validates the result with
`@deepseek-ai/dsh-plugin-market-index`.

```bash
cd /path/to/deepseek-harness
pnpm --filter @deepseek-ai/dsh-plugin-market-generator start \
  --input /path/to/repo/market/plugins.txt \
  --output /path/to/repo/market/index.json \
  --title "DSH GUI Operator" \
  --description "Screenshot-based X11 GUI automation for DeepSeek Harness."
```

`market/plugins.txt` contains the repository URL and must use the real GitHub owner.

## Minimal fallback

The repository also contains a dependency-free generator for a single-package Git
index. Run it after committing the plugin package:

```bash
node scripts/configure-owner.mjs <github-owner>
node scripts/make-market-index.mjs
git add market/index.json
git commit -m "chore: refresh plugin market index"
git push
```

This fallback pins the current HEAD commit and the `gui-operator` directory. It is
intended for a quick publish; the official generator is preferred for release tags,
multiple packages, and automatic validation.

## Add the index to DSH

Enable **Plugins → Experimental plugins → Custom plugin indexes**, then add:

```text
https://raw.githubusercontent.com/syf857/deepseek-harness-gui-operator/main/market/index.json
```

The page then shows **Discover**, where **GUI operator** can be installed. The index
pins an exact commit, so the installed source is reproducible.
