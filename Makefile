.PHONY: verify sync lint format typecheck test audit data data-offline \
        site site-offline pages node-sync htmlvalidate a11y ask-optin analytics-gate node-audit \
        ask-bundle ask-serve publish publish-limits dataset determinism sast \
        secret-scan secret-scan-history secret-scan-tree gitleaks-binary \
        workflow-audit verify-ci config-audit

# The gate. Every stage CI runs is a target here, and every CI step runs one of
# these targets, so `make verify` green and CI green mean the same thing.
#
# They did not, until 2026-08-28. CI had three jobs; this target covered one of
# them. `secret-scan`, `sast`, and the twice-build determinism check existed
# only in .github/workflows/ci.yml, with no target to run them by, so a tree
# that CI would reject passed `make verify` locally -- while AGENTS.md said
# "`make verify` is the gate, byte-for-byte identical to CI" and the comment
# that used to sit here said the two MUST stay identical. Neither was true.
# `tests/test_ci_parity.py` now checks it instead of asserting it.
#
# See STANDARDS/CODE-QUALITY-STANDARD.md §2 and .github/workflows/ci.yml.
verify: verify-ci secret-scan
	@echo "make verify: every stage CI runs, plus the working-tree secret scan."

# Everything CI's `verify` job calls. `verify` is this plus `secret-scan`, so
# the local gate is a strict superset: `make verify` green implies CI green,
# never the other way round.
#
# `secret-scan-tree` is the one stage that is local-only, and the reason is
# about the tree rather than about the tool: in CI the working tree *is* the
# committed tree, so there is no uncommitted file there for that pass to find.
# It earns its keep on a developer's machine, before the commit exists, which is
# where `make verify` runs.
#
# `secret-scan-history` is not local-only, as of 2026-09-13. This comment used
# to cover both halves and gave the tool as the reason: gitleaks "is not on the
# GitHub runner image, and the honest ways to put it there are a pinned download
# this repository would then have to keep verifying or a container it would have
# to keep pinning -- both of which add supply-chain surface to a workflow whose
# whole point is to have less of it". What it did not weigh is what CI ran
# instead. `gitleaks/gitleaks-action` picks its scan range from the triggering
# event and passes `--log-opts=-1` -- one commit -- on a single-commit push,
# which is what a squash merge into `main` is; measured on the five most recent
# `ci` runs on `main`, every one logged `1 commits scanned`. Declining the
# pinned download did not avoid the surface, it bought a scan that read 1 of 138
# commits. The download is taken, and checksum-verified, in `gitleaks-binary`.
verify-ci: sync lint format typecheck test audit pages determinism sast workflow-audit \
           config-audit

sync:
	# `--locked`, not `--frozen`. `--frozen` installs from uv.lock WITHOUT
	# reading pyproject.toml, so it cannot see the two disagree and it exits 0
	# on a drifted lock. `--locked` re-resolves against pyproject.toml and
	# exits 1 when uv.lock no longer matches it, which is the gate this line
	# is here to be.
	#
	# Every stage below invokes its tool through `uv run --locked`, never a bare
	# `uv run`. A bare `uv run` performs an implicit sync: when uv.lock no longer
	# agrees with pyproject.toml it rewrites the tracked lockfile in place and
	# carries on, so the stage would pass against a resolution nobody committed
	# and nobody reviewed -- and, worse, would have repaired the drift that `sync`
	# is here to report. Until 2026-08-29 the individual targets were unguarded
	# and the property held only because `sync` happens to be listed first;
	# `make lint` on its own could rewrite uv.lock and print "All checks passed!".
	# `--locked` makes that case an error instead. Regenerating the lockfile is a
	# deliberate act (`uv lock`) whose result is a reviewable diff.
	uv sync --locked --extra ask

lint:
	uv run --locked ruff check .

format:
	uv run --locked ruff format --check .

typecheck:
	uv run --locked mypy --strict src

# `--dist loadfile`, so every test in a file lands on one worker.
#
# `tests/test_published_site.py` parses all 21,069 published pages once and
# shares the result across its checks. Under xdist's default distribution its
# checks scatter, and each worker that receives one parses the whole corpus
# again -- the sharing is per process, and there is one process per worker.
#
# Measured here on 2026-09-05, same suite, same machine:
#
#     -n auto                  5:18 wall, 2076s CPU
#     -n auto --dist loadfile  6:10 wall,  267s CPU
#
# Wall got worse and CPU got 7.8x better, which is what having more cores than
# work looks like: this machine had spare workers to waste the duplicate parses
# on. A 2-core runner does not, and there CPU is the wall -- 2076s of it across
# two cores is the ~13 minutes the first full-publish run took in CI.
test:
	uv run --locked pytest -n auto --dist loadfile --cov=src --cov-branch --cov-report=xml --cov-fail-under=95

audit:
	uv run --locked pip-audit

# Build artifacts from locally acquired files (data/raw/ is never in git or CI).
# D3 (chronic absenteeism, M3) and D5 (teacher assignment monitoring, ADR 0005)
# are both wired in. D5 stayed off here until 2026-09-05 while publishing it was
# an open question; it is decided, and an artifact that omitted a figure the
# pages carry would be two different answers to the same question.
data:
	uv run python -m homeroom.artifacts --directory data/raw/pubschls.txt --enrollment data/raw/cdenroll2526.txt --absenteeism data/raw/chronicabsenteeism25.txt --assignments data/raw/tamo2324.txt $(PRIOR) --out data/out

# Same pipeline over committed fixtures: runs anywhere, output flagged is_fixture.
data-offline:
	uv run python -m homeroom.artifacts --fixture --directory fixtures/pubschls.sample.txt --enrollment fixtures/cdenroll.sample.txt --assignments fixtures/tamo.sample.txt --absenteeism fixtures/chronicabsenteeism.sample.txt --out data/out

# One school's record, cell by cell, from the artifacts `data`/`data-offline` write.
# Not part of `make verify`: it reads an output, it does not gate one.
#   make explain CDS=01100170112345
CDS ?=
explain:
	@test -n "$(CDS)" || { echo "usage: make explain CDS=<14-digit code>" >&2; exit 2; }
	uv run --locked python -m homeroom.explain --artifacts data/out --cds $(CDS)

# What changed between two publishes, over the artifacts rather than the markup.
# Not part of `make verify`: it compares two outputs, it does not gate one.
#   make diff OLD=data/out.previous NEW=data/out
OLD ?=
NEW ?=
diff:
	@test -n "$(OLD)" -a -n "$(NEW)" || { echo "usage: make diff OLD=<dir> NEW=<dir>" >&2; exit 2; }
	uv run --locked python -m homeroom.diff --old $(OLD) --new $(NEW) $(if $(FORMAT),--format $(FORMAT),)

# The artifacts as a citable dataset release: schools.csv where every measure is a
# state and a value, a Table Schema, one JSON record per school, and a manifest of
# SHA-256 digests, plus the whole directory as a deterministic tar.gz.
#
# Not part of `make verify`: it reads an output, it does not gate one. And not a CI
# job either -- `data/raw/` is in .gitignore and never reaches a runner, so the real
# dataset can only be built on the machine that acquired the files. Uploading it to a
# release is a step the owner takes.
#
# Refuses a fixture build unless asked: `make dataset ALLOW_FIXTURE=1`.
DATASET_OUT ?= dist/dataset
ALLOW_FIXTURE ?=
dataset:
	uv run --locked python -m homeroom.export --artifacts data/out --out $(DATASET_OUT) $(if $(ALLOW_FIXTURE),--allow-fixture,)

# The school Homeroom renders from acquired data (ROADMAP M4: one real school,
# both languages). Override to render another, or drop --cds to render them all:
#   make site SCHOOL=01611190130229
# Birch Lane Elementary in Davis Joint Unified, chosen because it is an ordinary
# elementary school with nothing unusual about its data, which is the case a
# family page has to get right first.
SCHOOL ?= 57726786056246

# The ask layer (ADR 0003) is opt-in at build time too. Set ASK_ENDPOINT to the
# URL of a running ask service to add one link per school page and write the
# ask pages under build/site/ask/; leave it empty and the build is
# byte-identical to one before ADR 0003. The default is empty because a default
# endpoint would bake one build's service into every build, not for want of one
# to point at: a service has been deployed since 2026-08-22, and this comment
# claimed the opposite until 2026-08-29. `deploy/ask/README.md` has the URL.
ASK_ENDPOINT ?=

# Earlier years (#83), at most two per measure, e.g.
#   make site PRIOR="--prior-enrollment data/raw/cdenroll2425.txt"
PRIOR ?=

site:
	uv run python -m homeroom.site --directory data/raw/pubschls.txt --enrollment data/raw/cdenroll2526.txt --absenteeism data/raw/chronicabsenteeism25.txt --assignments data/raw/tamo2324.txt $(PRIOR) --cds $(SCHOOL) --out build/site $(if $(ASK_ENDPOINT),--ask-endpoint $(ASK_ENDPOINT),) --landing

# The evidence bundle the ask service reads: one small file per school, from
# the same acquired files and the same assembly code as the pages.
ask-bundle:
	uv run python -m homeroom.ask.evidence --directory data/raw/pubschls.txt --enrollment data/raw/cdenroll2526.txt --absenteeism data/raw/chronicabsenteeism25.txt --out data/out/ask

# Serve the ask service locally. Needs HOMEROOM_ASK_PROVIDER (and, for bedrock,
# HOMEROOM_ASK_MODEL and AWS_REGION) in the environment; without a provider it
# answers "unavailable" and the page stands.
ask-serve:
	HOMEROOM_ASK_BUNDLE=data/out/ask uv run --extra ask --extra ask-bedrock python -m homeroom.ask.http

# The same renderer over committed fixtures: every school, both languages, every
# rendering case (published, genuine zero, withheld, nothing published), no
# acquired file, no network. This is what the gates below read. The fixture
# build is given a placeholder ask endpoint (an .invalid name, which can never
# resolve) so the ask pages exist to be gated; tools/ask-optin.mjs proves they
# request nothing until a question is submitted.
#
# It is also given a site url, so the canonical, sitemap and social markup that
# only a hosted build carries is markup the gates actually read. The origin is a
# reserved-TLD name, not homeroom.chelseakr.com: a fixture build is not the
# published site, and must not claim the published site's addresses.
site-offline:
	uv run --locked python -m homeroom.site --fixture --directory fixtures/pubschls.sample.txt --enrollment fixtures/cdenroll.sample.txt --absenteeism fixtures/chronicabsenteeism.sample.txt --assignments fixtures/tamo.sample.txt --prior-enrollment fixtures/cdenroll.prior.sample.txt --prior-absenteeism fixtures/chronicabsenteeism.prior.sample.txt --prior-assignments fixtures/tamo.prior.sample.txt --ask-endpoint https://ask.example.invalid --site-url https://homeroom.example --out build/site-offline --landing

# The accessibility gate the README's standards table promises from the first
# school page. Builds the pages from fixtures, then checks the markup two ways:
# html-validate for HTML conformance and the markup-level accessibility rules, and
# axe-core in a headless DOM for the WCAG 2.0/2.1/2.2 A and AA rule sets, on every
# page in both languages. Structure, EN/ES parity, and color contrast are checked
# again in `test`, so `make verify` still has a floor if the node toolchain is
# unavailable. What none of this can do is look at the pages; README.md names what
# still needs a person.
pages: site-offline node-sync htmlvalidate a11y ask-optin analytics-gate node-audit

node-sync:
	npm ci

htmlvalidate:
	npx html-validate "build/site-offline/**/*.html"

# One invocation per directory, because tools/a11y.mjs reads one directory and
# does not recurse. A page type that gets its own directory and not its own line
# here is a page type this gate silently stops covering, which is the failure
# mode every check in this repository is written against.
a11y:
	node tools/a11y.mjs build/site-offline
	node tools/a11y.mjs build/site-offline/ask
	node tools/a11y.mjs build/site-offline/county
	node tools/a11y.mjs build/site-offline/district
	node tools/a11y.mjs build/site-offline/city
	node tools/a11y.mjs build/site-offline/zip

# The ask page is the one page that carries a script. This loads each one in a
# DOM with every network path stubbed and asserts zero requests on load and
# exactly one POST on submit, rendered as text only.
ask-optin:
	node tools/ask-optin.mjs build/site-offline

# Google Analytics 4 (owner decision, 2026-09-17) is added to the published pages
# after rendering, by `homeroom.analytics`, the same step `publish` runs. The gates
# above read the renderer's own output, which carries no script; this adds GA to a
# copy of that output the way a publish would, validates the markup it added, runs
# axe over every page of the copy exactly as `a11y` does over the original, and
# runs the loader in a DOM (tools/analytics.mjs): what loads, what never loads
# (GPC, Do Not Track, the opt-out, any other host), the button, axe with the
# button rendered, and negative controls proving the harness sees a missing guard.
analytics-gate:
	rm -rf build/site-offline-analytics
	cp -R build/site-offline build/site-offline-analytics
	uv run --locked python -m homeroom.analytics build/site-offline-analytics
	npx html-validate "build/site-offline-analytics/**/*.html"
	node tools/a11y.mjs build/site-offline-analytics
	node tools/a11y.mjs build/site-offline-analytics/ask
	node tools/a11y.mjs build/site-offline-analytics/county
	node tools/a11y.mjs build/site-offline-analytics/district
	node tools/a11y.mjs build/site-offline-analytics/city
	node tools/a11y.mjs build/site-offline-analytics/zip
	node tools/analytics.mjs build/site-offline-analytics

node-audit:
	npm audit --audit-level=high

# What is served at https://homeroom.chelseakr.com.
#
# The site is rendered here, on a machine that holds the acquired CDE files,
# and the rendered pages are committed. It cannot be built in CI and it is not
# meant to be: `data/raw/` is never in git, no build step anywhere fetches a
# source file, and acquisition is a documented browser step per file
# (PROVENANCE.md). The
# workflow in .github/workflows/site-publish.yml publishes this directory and builds
# nothing. So the bytes in `site/` are the bytes served, they are reviewable in
# a diff before they are published, and `tests/test_published_site.py` gates
# them in CI without needing a single acquired file.
#
# Re-publishing is this target plus a commit. ASK_ENDPOINT must be the deployed
# stack's FunctionUrl output; without it the pages carry no ask link at all,
# which is the correct output for a site whose ask service is not running.
PUBLISH_DIR ?= site
SITE_DOMAIN ?= homeroom.chelseakr.com

# Which schools the site publishes.
#
# Empty means every active school in the directory file, which is what this
# publishes as of 2026-09-05. A family whose school is missing is the failure
# this project exists to avoid, and the pages are built from public files that
# say nothing about any child. Set it to render fewer:
#   make publish SCHOOLS="57726786056246 01611190130229" ASK_ENDPOINT=...
SCHOOLS ?=

# Which of those carry the ask layer.
#
# This is a narrower decision than the pages are, and it is kept narrow on
# purpose. The ask service calls a paid model per question against an approved
# spend envelope -- a CloudWatch alarm watches daily invocations against it --
# and it is the one surface here that can be asked something nobody reviewed.
# Publishing it per school keeps that envelope a number somebody chose, rather
# than a consequence of how many schools California has.
#
# The two halves are held together by the gate: a school page carrying an ask
# link with nothing behind it fails
# `test_no_published_link_points_at_a_page_that_was_not_published`.
ASK_SCHOOLS ?= 57726786056246

# Where the second pass writes before its two useful outputs are taken.
ASK_STAGE := build/publish-ask

# Where the site itself is rendered, before anything is served from it.
#
# This target used to open with `rm -rf $(PUBLISH_DIR)` and then spend about a
# quarter of an hour rendering its replacement, which put the one irreversible
# step first: the working copy of a site that was being served was deleted
# before a single byte of what would replace it existed, and nothing between
# that `rm` and the "commit it to deploy" line weighed the result. A publish
# that could not deploy therefore destroyed `site/`, printed success, and left
# the size to a later `make verify` -- or, if nobody ran one, to GitHub refusing
# the artifact while every check here stayed green and families kept receiving
# the tree that was last accepted (issue #82).
#
# So the render lands here, `homeroom.publish_limits` weighs it against the
# ceilings the deploy is actually subject to, and `site/` is replaced only after
# that passes. The cost is one extra copy of the tree on disk for the length of
# a `mv` -- both directories are in the repository root, so the move is a rename
# rather than a copy -- and what it buys is that a refusal leaves the deployed
# tree exactly where it was.
PUBLISH_STAGE := build/publish-site

# Two passes, because the ask layer covers fewer schools than the site does.
#
# Pass 1 renders every school in SCHOOLS with no endpoint, so no page carries an
# ask link. Pass 2 renders ASK_SCHOOLS again with the endpoint, which adds one
# line to each of their school pages and writes their ask pages. Only those two
# things are taken from it: its own index, sitemap, robots and cards describe a
# site of ASK_SCHOOLS alone, and pass 1's describe the site being published.
#
# A school page from pass 2 is pass 1's page plus the ask link, and nothing
# else, which is what makes taking one and leaving the other sound.
publish:
	@test -n "$(ASK_ENDPOINT)" || { echo "ASK_ENDPOINT is required: the deployed stack's FunctionUrl output" >&2; exit 1; }
	rm -rf $(PUBLISH_STAGE) $(ASK_STAGE)
	uv run python -m homeroom.site --directory data/raw/pubschls.txt --enrollment data/raw/cdenroll2526.txt --absenteeism data/raw/chronicabsenteeism25.txt --assignments data/raw/tamo2324.txt $(PRIOR) $(foreach cds,$(SCHOOLS),--cds $(cds)) --out $(PUBLISH_STAGE) --site-url https://$(SITE_DOMAIN) --landing
	uv run python -m homeroom.site --directory data/raw/pubschls.txt --enrollment data/raw/cdenroll2526.txt --absenteeism data/raw/chronicabsenteeism25.txt --assignments data/raw/tamo2324.txt $(PRIOR) $(foreach cds,$(ASK_SCHOOLS),--cds $(cds)) --out $(ASK_STAGE) --ask-endpoint $(ASK_ENDPOINT) --site-url https://$(SITE_DOMAIN) --landing
	mkdir -p $(PUBLISH_STAGE)/ask
	cp $(ASK_STAGE)/ask/*.html $(PUBLISH_STAGE)/ask/
	for cds in $(ASK_SCHOOLS); do cp $(ASK_STAGE)/$$cds.*.html $(PUBLISH_STAGE)/; done
	rm -rf $(ASK_STAGE)
	# GitHub Pages reads the custom domain from this file in the published
	# output; without it a deploy silently unsets the domain and the site
	# answers on github.io only.
	echo $(SITE_DOMAIN) > $(PUBLISH_STAGE)/CNAME
	# Google Analytics 4 (owner decision, 2026-09-17): the loader, one script tag
	# per page, the note and the opt-out slot. Nothing, if the ID in
	# src/homeroom/analytics.py is empty. Before the weighing below, so the tree
	# weighed is the tree served.
	uv run python -m homeroom.analytics $(PUBLISH_STAGE)
	# The refusal, between rendering and serving. Non-zero here stops the
	# recipe with $(PUBLISH_DIR) untouched and $(PUBLISH_STAGE) left in place
	# to be looked at; it prints what the tree weighs either way.
	$(MAKE) publish-limits PUBLISH_TREE=$(PUBLISH_STAGE)
	rm -rf $(PUBLISH_DIR)
	mv $(PUBLISH_STAGE) $(PUBLISH_DIR)
	@echo "published into $(PUBLISH_DIR)/ for $(SITE_DOMAIN): $$(ls $(PUBLISH_DIR)/*.html | wc -l | tr -d ' ') pages, $$(ls $(PUBLISH_DIR)/ask/*.html | wc -l | tr -d ' ') of them with ask; commit it to deploy"

# Weigh a rendered tree against the limits its deploy is subject to.
#
# `publish` runs this over its staging directory before replacing the published
# one. Run it by hand over `site/` to see the same numbers for what is committed
# today:
#   make publish-limits
#
# The same ceilings and budgets are what `tests/test_published_limits.py` holds
# the committed tree to -- one module declares them, both read it -- so a tree
# this refuses is a tree `make verify` would fail on, and neither can quietly
# start using a different number from the other.
#
# Which ceiling applies follows `deploy/site/served-by`, the one committed word
# saying which origin the domain points at (owner decision 2026-09-18, #82):
# `github-pages` holds the tree to the 1 GB Pages ceiling as before, and
# `cloudfront` holds it to no total size, because S3 has none. The file is read
# here rather than passed by hand so `make publish` and the test suite cannot be
# holding the same tree to two different ceilings.
PUBLISH_TREE ?= $(PUBLISH_DIR)
SERVED_BY := $(shell tr -d '[:space:]' < deploy/site/served-by)
publish-limits:
	uv run python -m homeroom.publish_limits $(PUBLISH_TREE) --served-by $(SERVED_BY)

# ----------------------------------------------------------------------------
# The gates that used to live only in CI.
# ----------------------------------------------------------------------------

# The page build must be a function of its inputs, because `site/` is rendered
# here and committed, and a build that differs run to run makes a diff
# unreviewable.
#
# The hash comparison has a floor under it. `find | xargs shasum` over an empty
# directory writes an empty file, and diffing two empty files succeeds, so
# without the -s test this stage would report determinism having hashed nothing
# at all -- which is what it did in CI before 2026-08-28.
determinism:
	rm -rf build/determinism && mkdir -p build/determinism
	$(MAKE) site-offline
	find build/site-offline -type f | sort | xargs shasum -a 256 > build/determinism/first.txt
	@test -s build/determinism/first.txt || { echo "determinism: hashed zero files; the build produced nothing" >&2; exit 1; }
	$(MAKE) site-offline
	find build/site-offline -type f | sort | xargs shasum -a 256 > build/determinism/second.txt
	diff build/determinism/first.txt build/determinism/second.txt
	@echo "determinism: $$(wc -l < build/determinism/first.txt) files byte-identical across two builds"

# Secrets, in both places one can be.
#
# `gitleaks git` reads history and is blind to the working tree: demonstrated on
# this repo 2026-08-28, an uncommitted file holding a high-entropy GitHub token
# left history mode reporting "68 commits scanned, no leaks found", exit 0. The
# second pass reads the working tree instead, scoped to exactly the files git
# would consider -- tracked plus untracked-and-not-ignored -- which is where an
# uncommitted key actually sits, and which keeps the pass off node_modules/ and
# .venv/ (577 MB and 71 s, versus 1.3 MB and 0.3 s).
#
# Two commands, each with its own exit status, deliberately not a loop: a shell
# `for` loop exits with only its last iteration's status and would swallow a
# finding from the first. They are two targets now, for the same reason and one
# more: CI runs the history pass and only the history pass, because in CI the
# working tree *is* the committed tree and the second pass would re-scan what
# the first already read.
SECRET_SCAN_TREE ?= build/secret-scan-tree

# Where the scanner comes from.
#
# `gitleaks` on PATH on a developer machine -- pre-commit's gitleaks hook means
# there already is one. CI overrides `GITLEAKS` to a path under `build/`,
# because the runner image carries no gitleaks. That absence is the whole reason
# this stage used to be local-only and CI ran `gitleaks/gitleaks-action`
# instead, and the comment above `verify` named the two honest ways out -- "a
# pinned download this repository would then have to keep verifying or a
# container it would have to keep pinning" -- and took neither.
#
# The pinned download is taken now. It cost one target, and what it bought is
# that CI stopped running a different command from this one: the action chose
# its scan range from the triggering event and degraded to `--log-opts=-1`, a
# single commit, on a single-commit push, which is every squash merge into
# `main`.
GITLEAKS ?= gitleaks
GITLEAKS_VERSION ?= 8.30.1

# A no-op wherever gitleaks is already installed, which is every machine a
# person works on. On a runner it is not installed, so fetch the pinned release
# and check it against the SHA-256 file published alongside it before running
# it. The fetch is Linux/x64 only and uses GNU `sha256sum`: that is the only
# platform that ever reaches it, and anywhere else it fails loudly rather than
# scanning with something unverified.
gitleaks-binary:
	@if command -v $(GITLEAKS) >/dev/null 2>&1; then exit 0; fi; \
	set -eu; \
	base="https://github.com/gitleaks/gitleaks/releases/download/v$(GITLEAKS_VERSION)"; \
	archive="gitleaks_$(GITLEAKS_VERSION)_linux_x64.tar.gz"; \
	dir="$$(dirname "$(GITLEAKS)")"; \
	mkdir -p "$$dir"; \
	curl -sSfL -o "/tmp/$$archive" "$$base/$$archive"; \
	curl -sSfL -o /tmp/gitleaks_checksums.txt "$$base/gitleaks_$(GITLEAKS_VERSION)_checksums.txt"; \
	(cd /tmp && grep "  $$archive$$" gitleaks_checksums.txt | sha256sum --check --strict); \
	tar -xzf "/tmp/$$archive" -C "$$dir" gitleaks; \
	$(GITLEAKS) version

# History. No `--log-opts`, on every event -- which is the property the CI job
# did not have. Handing gitleaks a range is how a scan comes to read one commit
# and report success; there is no range here to get wrong.
#
# With no `--log-opts`, gitleaks runs `git log -p --full-history --all`, so the
# walk is every ref the checkout has, not just HEAD. Measured here 2026-09-13:
# 199 commits across all refs, 24 of them merges, and gitleaks reported exactly
# the 175 non-merge commits, reading 874.22 MB in 3m26s (10 cores, 973s of CPU).
# That is why `fetch-depth: 0` on the CI checkout is load-bearing: it is what
# puts those refs on disk for this line to reach.
secret-scan-history: gitleaks-binary
	$(GITLEAKS) git . --no-banner --redact --exit-code 1

# The working tree, which the pass above cannot see. Local-only: see above.
secret-scan-tree: gitleaks-binary
	rm -rf $(SECRET_SCAN_TREE) && mkdir -p $(SECRET_SCAN_TREE)
	git ls-files -co --exclude-standard -z | rsync -a --files-from=- --from0 . $(SECRET_SCAN_TREE)/
	@test "$$(find $(SECRET_SCAN_TREE) -type f | wc -l)" -gt 0 || { echo "secret-scan: copied zero files; nothing was scanned" >&2; exit 1; }
	$(GITLEAKS) dir $(SECRET_SCAN_TREE) --no-banner --redact --exit-code 1

secret-scan: secret-scan-history secret-scan-tree

# Static analysis. `.semgrepignore` in the repository root is load-bearing:
# semgrep's built-in ignore list drops tests/ from every scan, which on this
# repo silently reduced a stated scope of 55 tracked Python files to 30.
SEMGREP_VERSION ?= 1.168.0
sast:
	uvx --python 3.12 --from semgrep==$(SEMGREP_VERSION) semgrep scan --error --metrics off --config p/python --config p/security-audit .

# The workflows themselves. Three documents -- docs/audits/threat-model.md
# (twice) and docs/ROADMAP.md's metrics ledger -- named zizmor as the control
# holding `uses:` pins and `permissions:` blocks in place. It was not in this
# repository at all until 2026-08-28: a claimed control that ran nowhere. It
# runs here now, pinned like every other tool, so the claim is checkable.
#
# One finding is ignored, in `.github/workflows/pages.yml`, with the reasoning
# written at the line it applies to. Nothing else is suppressed.
ZIZMOR_VERSION ?= 1.16.3
workflow-audit:
	uvx zizmor@$(ZIZMOR_VERSION) --persona=regular --config .github/zizmor.yml .github/workflows/

# Which repository variables the workflows need, and whether anything explains
# them. #116 merged a daily workflow whose OIDC role ARN comes from a repository
# variable that was never set; the workflow failed loudly every night, as it was
# written to, and nothing tied that red run back to the merge that created the
# requirement. site-publish.yml is the same condition without the noise: four
# variables, none set, and an `if:` that skips rather than fails.
#
# This stage is the offline half -- workflows against the declarations in
# tools/config_audit.py, no token and no network -- so it belongs in the merge
# gate. Reconciling those declarations against the repository's ACTUAL variables
# needs to read repository settings, so it runs in
# .github/workflows/required-configuration.yml instead, with the sentinels rather
# than with the gate.
config-audit:
	uv run --locked python tools/config_audit.py

# Has CDE published a newer file than the one PROVENANCE.md records as acquired?
# Reads CDE's HTML download pages and nothing else -- no data file is fetched and
# nothing is acquired; acquiring a source is a browser step a person takes.
#
# Deliberately NOT reachable from `verify`. It reads the network, which the merge
# gate must never do, and CDE publishing a file is not a reason to block a merge.
# It runs weekly from .github/workflows/source-freshness.yml and by hand here.
# Exits 0 unchanged, 1 a newer file is listed, 4 a page could not be read.
.PHONY: sources-check
sources-check:
	python3 tools/sources_check.py
