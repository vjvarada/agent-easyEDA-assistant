import antfu from '@antfu/eslint-config';

export default antfu({
	stylistic: {
		indent: 'tab',
		quotes: 'single',
		semi: true,
	},

	typescript: true,

	// This config polices the EasyEDA Pro EXTENSION only (src/, iframe/, config/).
	// Everything below is a different kind of artifact that happens to share the
	// repo -- agent tooling, design data, docs, and a self-contained Node/React
	// sub-project with its own toolchain. Linting them with the extension's rules
	// is meaningless (no-console is an extension rule; the preview server is a CLI)
	// and, for .md/.py/.svg, eslint tries to parse them as JS and hard-errors.
	ignores: [
		'build/dist/',
		'coverage/',
		'dist/',
		'node_modules/',
		'.eslintcache',
		'debug.log',
		'.claude/', // agent scripts + skills (Python)
		'boards/', // board design data (JSON/SVG/JSONL)
		'knowledge/', // knowledge base (Markdown/JSON)
		'preview/', // self-contained preview server + panel; own package.json/tsconfig
		'scripts/', // OS-level launch/CDP utilities
		'skill-observations/', // annealing log
		'outputs/',
		'.tmp/',
		'datasheets/',
		'inputs/',
		// Docs, not source. antfu's config lints fenced code blocks, and the
		// snippets here are illustrative bridge JS / shell, not compiled code.
		'**/*.md',
	],
});
